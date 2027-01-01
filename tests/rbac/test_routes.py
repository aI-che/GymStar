"""Route protection (Kart I; docs/04 K39 (3), (5)): every URL is marked @rbac or @public; the
role × URL matrix for argument-free URLs: anonymous → 302 to login, no grant → 403, else 200."""

from typing import Any, cast

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from apps.accounts.guards import PUBLIC, ROLES
from apps.accounts.models import RoleName
from apps.accounts.rbac import grant

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])


def _patterns(resolver: URLResolver, prefix: str = ""):
    for p in cast(list[Any], resolver.url_patterns):
        if isinstance(p, URLResolver):
            yield from _patterns(p, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern), p


def _get(client: Client, url: str) -> HttpResponse:
    return cast(HttpResponse, client.get(url))


def _all() -> list[tuple[str, URLPattern]]:
    return list(_patterns(get_resolver()))


def test_there_are_routes():
    names = {p.name for _, p in _all()}
    assert {"login", "logout", "audit_query_logs"} <= names


@pytest.mark.parametrize(("route", "pattern"), _all(), ids=lambda v: str(v))
def test_every_view_is_marked(route, pattern):
    marker = getattr(pattern.callback, "rbac", None)
    assert marker is not None, f"{route} has neither @rbac nor @public"
    assert marker == PUBLIC or (isinstance(marker, tuple) and len(marker) == 2)


def _protected():
    return [
        (p.name, p.callback.rbac)
        for _, p in _all()
        if p.callback.rbac != PUBLIC and not p.pattern.converters
    ]


def test_anonymous_is_sent_to_login():
    for name, _ in _protected():
        response = _get(Client(), reverse(name))
        assert response.status_code == 302, name
        assert response["Location"].startswith(settings.LOGIN_URL), name


@pytest.mark.parametrize("role", RoleName.values)
def test_role_url_matrix(make_user, role):
    user = make_user(role)
    client = Client()
    client.force_login(user)
    for name, (kind, target) in _protected():
        allowed = role in target if kind == ROLES else grant(user, kind, target) is not None
        status = _get(client, reverse(name)).status_code
        # An allowed POST-only URL answers GET with 405 (the guard runs first).
        assert status in ((200, 405) if allowed else (403,)), (name, role, status)


def test_owner_audit_panel_shows_templates_only(make_user):
    owner = make_user(RoleName.OWNER)
    client = Client()
    client.force_login(owner)
    response = _get(client, reverse("audit_query_logs"))
    assert response.status_code == 200
    body = response.content.decode()
    assert "param_count" in body or "Params" in body
    assert owner.email not in body  # no values or PII, only SQL templates


def test_deactivated_session_loses_access(make_user):
    """R6: a user deactivated after login is anonymous on the next request."""
    owner = make_user(RoleName.OWNER)
    client = Client()
    client.force_login(owner)
    owner.is_active = False
    owner.save()
    assert _get(client, reverse("audit_query_logs")).status_code == 302


def test_login_page_is_public():
    assert _get(Client(), reverse("login")).status_code == 200


@pytest.mark.parametrize(
    ("role", "status"),
    [
        (RoleName.OWNER, 200),
        (RoleName.MANAGER, 403),
        (RoleName.RECEPTIONIST, 403),
        (RoleName.TRAINER, 403),
        (RoleName.MEMBER, 403),
    ],  # fmt: skip
)
def test_audit_panel_is_owner_only(make_user, role, status):
    """FR-ADM-06, stated independently of the view's own @rbac marker."""
    client = Client()
    client.force_login(make_user(role))
    assert _get(client, reverse("audit_query_logs")).status_code == status
