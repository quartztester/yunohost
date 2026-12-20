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
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from moulinette.authentication import BaseAuthenticator

from ..utils.error import YunohostAuthenticationError
from ..utils.file_utils import read_json
from ..utils.ldap import _get_ldap_interface

logger = logging.getLogger("yunohostportal.authenticators.ldap_ynhuser")

# Cache on-disk settings to RAM for faster access
DOMAIN_USER_ACL_DICT: dict[str, dict[str, Any]] = {}
PORTAL_SETTINGS_DIR = "/etc/yunohost/portal"


# Should a user have *minimal* access to a domain?
# - if the user has permission for an application with a URI on the domain, yes
# - if the user is an admin, yes
# - if the user has an email on the domain, yes
# - otherwise, no
def user_is_allowed_on_domain(user: str, domain: str) -> bool:
    assert "/" not in domain

    portal_settings_path = Path(PORTAL_SETTINGS_DIR) / f"{domain}.json"

    if not portal_settings_path.exists():
        if "." not in domain:
            return False
        parent_domain = domain.split(".", 1)[-1]
        return user_is_allowed_on_domain(user, parent_domain)

    # Check that the domain permissions haven't changed on-disk since we read them
    # by comparing file mtime. If we haven't read the file yet, read it for the first time.
    # We compare mtime by equality not superiority because maybe the system clock has changed.
    mtime = portal_settings_path.stat().st_mtime
    if (
        domain not in DOMAIN_USER_ACL_DICT
        or DOMAIN_USER_ACL_DICT[domain]["mtime"] != mtime
    ):
        users: set[str] = set()
        portal_settings: dict[str, Any] = read_json(str(portal_settings_path))  # type: ignore
        for infos in portal_settings["apps"].values():
            users = users.union(infos["users"])
        DOMAIN_USER_ACL_DICT[domain] = {}
        DOMAIN_USER_ACL_DICT[domain]["mtime"] = mtime
        DOMAIN_USER_ACL_DICT[domain]["users"] = users

    if user in DOMAIN_USER_ACL_DICT[domain]["users"]:
        # A user with explicit permission to an application is certainly welcome
        return True

    ADMIN_GROUP = "cn=admins,ou=groups"
    try:
        admins = (
            _get_ldap_interface()
            .search(ADMIN_GROUP, attrs=["memberUid"])[0]
            .get("memberUid", [])
        )
    except Exception as e:
        logger.error(f"Failed to list admin users: {e}")
        return False
    if user in admins:
        # Admins can access everything
        return True

    try:
        user_result = _get_ldap_interface().search("ou=users", f"uid={user}", ["mail"])
        if len(user_result) != 1:
            logger.error(
                f"User not found or many users found for {user}. How is this possible after so much validation?"
            )
            return False

        # Check all the user's email aliases: if one matches the domain, they can access it.
        user_mail_list = user_result[0]["mail"]
        for user_mail in user_mail_list:
            if "@" not in user_mail:
                logger.error(f"Invalid email address for {user}: {user_mail}")
                continue
            if user_mail.split("@")[1] == domain:
                # A user from that domain is welcome
                return True

        # Users from other domains don't belong here
        return False
    except Exception as e:
        logger.error(f"Failed to get email info for {user}: {e}")
        return False


class Authenticator(BaseAuthenticator):  # type: ignore
    name = "ldap_ynhuser"

    def _authenticate_credentials(
        self, credentials: str | None = None
    ) -> dict[str, str]:
        raise YunohostAuthenticationError("unable_authenticate")

    def set_session_cookie(self, infos: dict[str, Any]) -> None:
        pass

    def get_session_cookie(self) -> Mapping[str, Any]:
        from bottle import request

        username = request.get_header("Ynh-User")
        host = request.get_header("host")

        if not username:
            raise YunohostAuthenticationError("unable_authenticate")

        if not user_is_allowed_on_domain(username, host):
            raise YunohostAuthenticationError("unable_authenticate")

        return {"user": username, "host": host}

    def delete_session_cookie(self) -> None:
        pass

    def purge_expired_session_files(self) -> None:
        pass

    @staticmethod
    def invalidate_all_sessions_for_user(user: str) -> None:
        pass
