#!/usr/bin/env python3
#
# Copyright (c) 2025 YunoHost Contributors
#
# This file is part of YunoHost (see https://yunohost.org)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.
#

import logging
import os
from typing import Any

import yaml
from jinja2 import Template

from .utils.error import YunohostError
from .utils.file_utils import read_file, read_json, write_to_file
from .utils.misc import random_ascii

logger = logging.getLogger("yunohost.authelia")

AUTHELIA_ENABLED_FLAG = "/etc/yunohost/use_authelia"
AUTHELIA_CONFIG_PATH = "/etc/authelia/configuration.yml"
AUTHELIA_SECRETS_PATH = "/etc/authelia/secrets.yml"
AUTHELIA_LDAP_USER = "ynh-authelia"
AUTHELIA_LDAP_BIND_DN = f"uid={AUTHELIA_LDAP_USER},ou=users,dc=yunohost,dc=org"
AUTHELIA_LDAP_PASSWORD_PATH = "/etc/authelia/secrets/ldap_password.txt"
SSOWAT_CONF_PATH = "/etc/ssowat/conf.json"
TEMPLATE_PATH = "/usr/share/yunohost/conf/authelia/configuration.yml.j2"


def authelia_is_enabled() -> bool:
    return os.path.exists(AUTHELIA_ENABLED_FLAG)


def _wait_until_ready() -> None:
    import time
    import urllib.request

    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:9091/health", timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.5)

    logger.warning("Authelia does not appear to be ready on 127.0.0.1:9091")


def _load_or_create_secrets() -> dict[str, str]:
    if os.path.exists(AUTHELIA_SECRETS_PATH):
        return yaml.safe_load(read_file(AUTHELIA_SECRETS_PATH))

    secrets = {
        "jwt_secret": random_ascii(64),
        "session_secret": random_ascii(64),
        "encryption_key": random_ascii(32),
        "storage_secret": random_ascii(32),
    }
    write_to_file(AUTHELIA_SECRETS_PATH, yaml.safe_dump(secrets, sort_keys=True))
    os.chmod(AUTHELIA_SECRETS_PATH, 0o600)
    return secrets


def _uri_to_domain_and_path(uri: str) -> tuple[str, str]:
    domain, _, path = uri.partition("/")
    return domain, "/" + path


def _path_to_authelia_resource_regex(path: str) -> str:
    if path == "/":
        return "^/.*$"
    escaped = path.replace(".", "\\.")
    return f"^{escaped}(/.*)?$"


def _build_access_control_rules(ssowat_conf: dict[str, Any]) -> str:
    rules: list[dict[str, Any]] = []

    permissions: dict[str, Any] = ssowat_conf.get("permissions", {})
    for perm_name, perm_info in permissions.items():
        for uri in perm_info.get("uris", []):
            if perm_name == "core_skipped" and uri.endswith("/yunohost/portalapi"):
                domain = uri.split("/")[0]
                rules.append(
                    {
                        "domain": domain,
                        "policy": "bypass",
                        "resources": ["^/yunohost/portalapi/public(/.*)?$"],
                    }
                )
                rules.append(
                    {
                        "domain": domain,
                        "policy": "one_factor",
                        "resources": ["^/yunohost/portalapi(/.*)?$"],
                    }
                )
                continue

            if uri.startswith("re:"):
                rules.append(
                    {
                        "domain_regex": "^[^.]+([.].+)?$",
                        "policy": "bypass" if perm_info.get("public") else "one_factor",
                        "resources": [uri[3:]],
                    }
                )
                continue

            domain, path = _uri_to_domain_and_path(uri)
            rule: dict[str, Any] = {
                "domain": domain,
                "resources": [_path_to_authelia_resource_regex(path)],
            }
            if perm_info.get("public"):
                rule["policy"] = "bypass"
            else:
                rule["policy"] = "one_factor"
                users = sorted(set(perm_info.get("users", [])))
                if users:
                    rule["subject"] = [[f"user:{user}" for user in users]]
            rules.append(rule)

    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for rule in rules:
        key = yaml.safe_dump(rule, sort_keys=True)
        if key not in seen:
            seen.add(key)
            deduped.append(rule)

    # Authelia applies the first matching rule, while ssowat applies the
    # longest/most-specific match: sort rules by specificity (length of the
    # longest literal prefix of their resources), most specific first
    def _specificity(rule: dict[str, Any]) -> int:
        def literal_prefix(regex: str) -> int:
            prefix = ""
            for char in regex.lstrip("^"):
                if not char.isalnum() and char not in "/._-":
                    break
                prefix += char
            return len(prefix)

        resources = rule.get("resources", [])
        return min((literal_prefix(r) for r in resources), default=0)

    deduped.sort(key=_specificity, reverse=True)

    dumped = yaml.safe_dump(deduped, sort_keys=False).rstrip().splitlines()
    return "\n".join(["    " + line for line in dumped])


def _ensure_ldap_bind_account() -> None:
    from .utils.ldap import _get_ldap_interface
    from .utils.password import _hash_user_password

    ldap_dir = os.path.dirname(AUTHELIA_LDAP_PASSWORD_PATH)
    if not os.path.exists(ldap_dir):
        os.makedirs(ldap_dir, mode=0o700)

    if not os.path.exists(AUTHELIA_LDAP_PASSWORD_PATH):
        password = random_ascii(32)
        write_to_file(AUTHELIA_LDAP_PASSWORD_PATH, password)
        os.chmod(AUTHELIA_LDAP_PASSWORD_PATH, 0o600)
    else:
        password = read_file(AUTHELIA_LDAP_PASSWORD_PATH).strip()

    ldap_interface = _get_ldap_interface()
    if ldap_interface.search("ou=users", f"uid={AUTHELIA_LDAP_USER}", ["dn"]):
        return

    ldap_interface.add(
        f"uid={AUTHELIA_LDAP_USER},ou=users",
        {
            "objectClass": ["inetOrgPerson", "person"],
            "cn": ["Authelia service account"],
            "sn": ["Authelia"],
            "uid": [AUTHELIA_LDAP_USER],
            "userPassword": [_hash_user_password(password)],
        },
    )


def regenerate_authelia_config() -> None:
    if not authelia_is_enabled():
        return

    if not os.path.exists("/etc/authelia"):
        raise YunohostError("authelia_not_installed")

    ssowat_conf: dict[str, Any] = read_json(SSOWAT_CONF_PATH)  # type: ignore
    secrets = _load_or_create_secrets()
    _ensure_ldap_bind_account()
    main_domain = read_file("/etc/yunohost/current_host").strip()

    domain_portal_urls: dict[str, str] = ssowat_conf.get("domain_portal_urls", {})
    session_cookies = []
    for url in sorted(set(domain_portal_urls.values())):
        portal_domain = url.split("/")[0]
        if "." not in portal_domain:
            continue
        session_cookies.append(
            {
                "domain": portal_domain,
                "authelia_url": f"https://{url}",
            }
        )

    template_variables = {
        "main_domain": main_domain,
        "session_cookies": session_cookies,
        "jwt_secret": secrets["jwt_secret"],
        "session_secret": secrets["session_secret"],
        "encryption_key": secrets["encryption_key"],
        "access_control_rules": _build_access_control_rules(ssowat_conf),
        "ldap_bind_dn": AUTHELIA_LDAP_BIND_DN,
        "ldap_password_file": AUTHELIA_LDAP_PASSWORD_PATH,
    }

    with open(TEMPLATE_PATH) as template_file:
        rendered = Template(template_file.read(), autoescape=False).render(
            **template_variables
        )
    previous = (
        read_file(AUTHELIA_CONFIG_PATH)
        if os.path.exists(AUTHELIA_CONFIG_PATH)
        else None
    )
    write_to_file(AUTHELIA_CONFIG_PATH, rendered)
    os.chmod(AUTHELIA_CONFIG_PATH, 0o600)

    if previous == rendered:
        return

    try:
        # Authelia is not managed as a yunohost service (yet), talk to
        # systemd directly, and only restart if the unit actually exists
        os.system(
            "test $(systemctl list-unit-files authelia.service --no-legend | wc -l) -gt 0 && systemctl try-restart authelia.service >/dev/null 2>&1 || true"
        )
    except Exception as e:
        logger.warning(f"Failed to restart the authelia service: {e}")

    # Wait until Authelia answers again, since nginx responds with a 500 on
    # its auth_request subrequests while Authelia is not listening yet
    _wait_until_ready()
