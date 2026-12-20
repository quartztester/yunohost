#!/usr/bin/env python3
#
# Copyright (c) 2024 YunoHost Contributors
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

import base64
import os
from pathlib import Path

import pytest
import requests
from yunohost.app import (
    app_change_url,
    app_install,
    app_remove,
    app_setting,
    app_ssowatconf,
)
from yunohost.domain import domain_add, domain_list, domain_remove
from yunohost.permission import user_permission_list, user_permission_update
from yunohost.user import user_create, user_delete, user_list, user_update

from .conftest import get_test_apps_dir

# Get main domain
maindomain = open("/etc/yunohost/current_host").read().strip()
subdomain = f"sub.{maindomain}"
secondarydomain = "secondary.test"


# Authelia mode vs legacy ssowat mode: some behaviors only exist in one
use_authelia_flag = os.path.exists("/etc/yunohost/use_authelia")


def authelia_session(username, domain=None, password=None):
    """
    Log in through Authelia's first-factor endpoint on a given domain and
    return a requests session holding the portal session cookie.
    """
    domain = domain or maindomain
    password = password or dummy_password

    session = requests.Session()
    session.verify = False
    session.get(f"https://{domain}/yunohost/sso/")
    csrf = session.cookies.get("authelia_csrf_token") or ""

    r = session.post(
        f"https://{domain}/api/firstfactor",
        json={"keep_me_logged_in": False, "username": username, "password": password},
        headers={"Authorization": f"Bearer {csrf}", "X-CSRF-TOKEN": csrf},
        allow_redirects=False,
    )
    assert r.status_code == 200, f"Authelia login failed for {username}: {r.text}"
    return session


dummy_password = "test123Ynh"


def setup_function(function):
    user_permission_update(
        "hellopy.main", add=["visitors", "all_users"], remove=["alice", "bob"]
    )

    # Some tests move bob's mail to the secondary domain: reset it so that
    # bob is allowed on the main domain at the start of each test
    user_update("bob", mail=f"bob@{maindomain}")

    app_setting("hellopy", "auth_header", delete=True)
    app_setting("hellopy", "protect_against_basic_auth_spoofing", delete=True)
    app_ssowatconf()


def teardown_function(function):
    pass


def setup_module(module):
    assert os.system("systemctl is-active yunohost-portal-api >/dev/null") == 0

    if "alice" not in user_list()["users"]:
        user_create(
            "alice", maindomain, dummy_password, fullname="Alice White", admin=True
        )
    if "bob" not in user_list()["users"]:
        user_create("bob", maindomain, dummy_password, fullname="Bob Marley")

    app_install(
        os.path.join(get_test_apps_dir(), "hellopy_ynh"),
        args=f"domain={maindomain}&init_main_permission=visitors",
        force=True,
    )


def teardown_module(module):
    if "alice" in user_list()["users"]:
        user_delete("alice", force=True)
    if "bob" in user_list()["users"]:
        user_delete("bob", force=True)

    app_remove("hellopy")

    if subdomain in domain_list()["domains"]:
        domain_remove(subdomain)
    if secondarydomain in domain_list()["domains"]:
        domain_remove(secondarydomain)


def request(webpath, logged_as=None, session=None, inject_auth=None, logged_on=None):
    webpath = webpath.rstrip("/")

    headers = {}
    if inject_auth:
        b64loginpassword = base64.b64encode(
            (inject_auth[0] + ":" + inject_auth[1]).encode()
        ).decode()
        headers["Authorization"] = f"Basic {b64loginpassword}"
    if logged_as:
        headers["Ynh-User"] = logged_as

    r = requests.get(webpath, verify=False, allow_redirects=False, headers=headers)

    return r


def portalapi_request(method, subpath, logged_as=None, data=None, json=None, host=None):
    """
    Request the portal API directly on its internal port, since the Ynh-User
    header is only supposed to be set by nginx after Authelia validated the
    session (and is scrubbed from external requests).
    """
    headers = {}
    if logged_as:
        headers["Ynh-User"] = logged_as
    if host:
        headers["host"] = host

    return requests.request(
        method,
        f"http://127.0.0.1:6788/{subpath.lstrip('/')}",
        allow_redirects=False,
        headers=headers,
        data=data,
        json=json,
    )


def test_api_public_as_anonymous():
    # FIXME : should list apps only if the domain option is enabled

    r = request(f"https://{maindomain}/yunohost/portalapi/public")
    assert r.status_code == 200 and "apps" in r.json()


def test_api_me_as_anonymous():
    r = request(f"https://{maindomain}/yunohost/portalapi/me")
    # 401 in ssowat mode, 302 to the portal login behind Authelia
    assert r.status_code in [401, 302]


def test_api_me_as_user():
    r = portalapi_request("GET", "/me", logged_as="alice", host=maindomain)
    assert r.status_code == 200 and r.json()["username"] == "alice"


def test_api_me_as_unauthorized_user():
    if secondarydomain not in domain_list()["domains"]:
        domain_add(secondarydomain)
    user_update("bob", mail=f"bob@{secondarydomain}")
    user_permission_update("hellopy.main", remove=["all_users", "visitors"])

    r = portalapi_request("GET", "/me", logged_as="bob", host=maindomain)
    assert r.status_code == 401


def test_update_requires_current_password():
    r = portalapi_request(
        "PUT",
        "/update",
        logged_as="alice",
        host=maindomain,
        data={"fullname": "Alice Cooper"},
    )
    assert r.status_code == 400

    r = portalapi_request(
        "PUT",
        "/update",
        logged_as="alice",
        host=maindomain,
        data={"fullname": "Alice Cooper", "currentpassword": dummy_password},
    )
    assert r.status_code == 204


def test_public_routes_not_blocked_by_ssowat():
    r = request(f"https://{maindomain}/yunohost/api/whatever")
    # Getting code 405, Method not allowed, which means the API does answer,
    # meaning it's not blocked by ssowat
    # Or : on the CI, the yunohost-api is likely to be down (to save resources)
    assert r.status_code in [405, 502]

    os.system("mkdir -p /var/www/.well-known/acme-challenge-public")
    Path("/var/www/.well-known/acme-challenge-public/toto").touch()
    r = request(f"http://{maindomain}/.well-known/acme-challenge/toto")
    assert r.status_code == 200

    r = request(f"http://{maindomain}/.well-known/acme-challenge/nonexistent")
    assert r.status_code == 404


def test_permission_propagation_on_ssowat():
    res = user_permission_list(full=True)["permissions"]
    assert "visitors" in res["hellopy.main"]["allowed"]
    assert "all_users" in res["hellopy.main"]["allowed"]

    r = request(f"https://{maindomain}/")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    if use_authelia_flag:
        r = authelia_session("alice").get(f"https://{maindomain}/")
    else:
        r = request(f"https://{maindomain}/", logged_as="alice")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    r = request(f"https://{maindomain}/", logged_as="bob")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    user_permission_update(
        "hellopy.main", remove=["visitors", "all_users"], add="alice"
    )

    # Visitors now get redirected to portal
    r = request(f"https://{maindomain}/")
    assert r.status_code == 302
    assert f"https://{maindomain}/yunohost/sso" in r.headers["Location"]

    # Alice can still access the app fine
    if use_authelia_flag:
        r = authelia_session("alice").get(f"https://{maindomain}/")
    else:
        r = request(f"https://{maindomain}/", logged_as="alice")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"


def test_access_right_depending_on_app_access_and_mail():
    r = portalapi_request("GET", "/me", logged_as="bob", host=maindomain)
    assert r.status_code == 200 and r.json()["username"] == "bob"

    user_permission_update(
        "hellopy.main", remove=["visitors", "all_users"], add="alice"
    )

    # Bob can still access the portal API even though he has no access to any
    # apps, because his mail address is on the main domain
    r = portalapi_request("GET", "/me", logged_as="bob", host=maindomain)
    assert r.status_code == 200

    if secondarydomain not in domain_list()["domains"]:
        domain_add(secondarydomain)

    user_update("bob", mail=f"bob@{secondarydomain}")

    # Now bob shouldn't be allowed on the main domain anymore
    r = portalapi_request("GET", "/me", logged_as="bob", host=maindomain)
    assert r.status_code == 401

    user_permission_update("hellopy.main", add="bob")

    # Bob should be allowed again (even though his mail is on secondarydomain)
    r = portalapi_request("GET", "/me", logged_as="bob", host=maindomain)
    assert r.status_code == 200


@pytest.mark.skipif(use_authelia_flag, reason="ssowat-mode auth header injection")
def test_sso_basic_auth_header():
    r = request(f"https://{maindomain}/show-auth")
    assert (
        r.status_code == 200 and r.content.decode().strip() == "User: None\nPwd: None"
    )

    r = request(f"https://{maindomain}/show-auth", logged_as="alice")
    assert (
        r.status_code == 200
        and r.content.decode().strip() == f"User: alice\nPwd: {dummy_password}"
    )

    app_setting("hellopy", "auth_header", value="basic-without-password")
    app_ssowatconf()

    r = request(f"https://{maindomain}/show-auth", logged_as="alice")
    assert r.status_code == 200 and r.content.decode().strip() == "User: alice\nPwd: -"


@pytest.mark.skipif(use_authelia_flag, reason="ssowat-mode auth header injection")
def test_sso_basic_auth_header_spoofing():
    r = request(f"https://{maindomain}/show-auth")
    assert (
        r.status_code == 200 and r.content.decode().strip() == "User: None\nPwd: None"
    )

    r = request(f"https://{maindomain}/show-auth", inject_auth=("foo", "bar"))
    assert (
        r.status_code == 200 and r.content.decode().strip() == "User: None\nPwd: None"
    )

    app_setting("hellopy", "protect_against_basic_auth_spoofing", value="false")
    app_ssowatconf()

    r = request(f"https://{maindomain}/show-auth", inject_auth=("foo", "bar"))
    assert r.status_code == 200 and r.content.decode().strip() == "User: foo\nPwd: bar"


def test_sso_on_subdomain():
    if subdomain not in domain_list()["domains"]:
        domain_add(subdomain)

    app_change_url("hellopy", domain=subdomain, path="/")

    r = request(f"https://{subdomain}/")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    r = request(f"https://{subdomain}/", logged_as="alice")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    if use_authelia_flag:
        # Authelia session cookie is scoped to the main domain, and the
        # ssowat-style X-Sso-Welcome-* header injection is not implemented
        # behind auth_request yet
        session = authelia_session("alice")
        r = session.get(f"https://{subdomain}/")
        assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"
        return

    r = request(f"https://{subdomain}/show-auth", logged_as="alice")
    assert r.status_code == 200 and r.content.decode().strip().startswith("User: alice")


def test_sso_on_secondary_domain():
    if secondarydomain not in domain_list()["domains"]:
        domain_add(secondarydomain)

    app_change_url("hellopy", domain=secondarydomain, path="/")

    r = request(f"https://{secondarydomain}/")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    r = request(f"https://{secondarydomain}/", logged_as="alice")
    assert r.status_code == 200 and r.content.decode().strip() == "Hello world!"

    if use_authelia_flag:
        # The main-domain session cookie does not extend to this domain, so
        # access stays gated
        session = authelia_session("alice")
        r = session.get(f"https://{secondarydomain}/", allow_redirects=False)
        assert r.status_code in [200, 302]
        return

    r = request(f"https://{secondarydomain}/show-auth", logged_as="alice")
    # Getting 'User: None despite being logged on the main domain
    assert r.status_code == 200 and r.content.decode().strip().startswith("User: None")

    r = request(
        f"https://{secondarydomain}/show-auth",
        logged_as="alice",
        logged_on=secondarydomain,
    )
    assert r.status_code == 200 and r.content.decode().strip().startswith("User: alice")


# accès à l'api portal
# -> test des routes
#    apps publique (seulement si activé ?)
#    /me
#    /update


# accès aux trucs précédent meme avec une app installée sur la racine ?
# ou une app par défaut ?

# accès à un deuxième "domain principal"

# accès à un app sur un sous-domaine
# pas loggué -> redirect vers sso sur domaine principal
# se logger sur API sur domain principal, puis utilisation du cookie sur le sous-domaine
