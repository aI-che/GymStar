"""L0 (docs/04 K40): base layout, login, role routing, announcement feed, static assets."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Role, RoleName
from apps.announcements.services import create_announcement
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

STATIC = Path(settings.BASE_DIR) / "static"
PORTAL = {
    RoleName.OWNER: "/staff/",
    RoleName.MANAGER: "/staff/",
    RoleName.RECEPTIONIST: "/staff/",
    RoleName.TRAINER: "/trainer/",
    RoleName.MEMBER: "/member/",
}


def test_root_sends_anonymous_to_login():
    response = get(Client(), "/")
    assert response.status_code == 302
    assert response["Location"].startswith(settings.LOGIN_URL)


@pytest.mark.parametrize(("role", "url"), PORTAL.items())
def test_root_sends_each_role_to_its_portal(client_for, role, url):
    client, _ = client_for(role)
    response = get(client, "/")
    assert (response.status_code, response["Location"]) == (302, url)


@pytest.mark.parametrize(("role", "url"), PORTAL.items())
def test_portal_page_uses_the_base_layout(client_for, role, url):
    client, user = client_for(role)
    body = get(client, url).content.decode()
    assert "/static/css/app.css" in body
    assert "/static/vendor/htmx-2.0.11.min.js" in body
    assert "X-CSRFToken" in body  # hx-headers on <body>
    assert user.first_name in body
    assert reverse("logout") in body


def test_login_with_email_and_password(make_user):
    user = make_user(RoleName.MEMBER)
    client = Client()
    response = post(client, reverse("login"),
                    {"username": user.email, "password": "pw-12345"})  # fmt: skip
    assert (response.status_code, response["Location"]) == (302, "/")
    assert get(client, "/")["Location"] == "/member/"


def test_wrong_password_stays_on_login(make_user):
    user = make_user(RoleName.MEMBER)
    response = post(Client(), reverse("login"), {"username": user.email, "password": "nope"})
    assert response.status_code == 200
    assert "Sign in" in response.content.decode()


def test_inactive_user_cannot_log_in(make_user):
    user = make_user(RoleName.MEMBER)
    user.is_active = False
    user.save()
    response = post(Client(), reverse("login"),
                    {"username": user.email, "password": "pw-12345"})  # fmt: skip
    assert response.status_code == 200  # R6


def test_logout_is_post_only(client_for):
    client, _ = client_for(RoleName.MEMBER)
    assert get(client, reverse("logout")).status_code == 405
    assert post(client, reverse("logout")).status_code == 302
    assert get(client, "/member/").status_code == 302


def test_wrong_portal_is_forbidden_with_the_403_page(client_for):
    client, _ = client_for(RoleName.MEMBER)
    response = get(client, "/staff/")
    assert response.status_code == 403
    assert "not allowed" in response.content.decode().lower()


def test_announcement_feed_follows_the_role(client_for, make_user):
    manager = make_user(RoleName.MANAGER)
    member_role = Role.objects.get(role_name=RoleName.MEMBER).pk
    trainer_role = Role.objects.get(role_name=RoleName.TRAINER).pk
    create_announcement(author_id=manager.pk, title="Pool reopens", body_text="Monday")
    create_announcement(author_id=manager.pk, title="Members only", body_text="x",
                        target_role_id=member_role)  # fmt: skip
    create_announcement(author_id=manager.pk, title="Coaches meeting", body_text="y",
                        target_role_id=trainer_role,
                        expires_at=datetime.now(UTC) + timedelta(days=1))  # fmt: skip
    member_page = get(client_for(RoleName.MEMBER)[0], "/member/").content.decode()
    trainer_page = get(client_for(RoleName.TRAINER)[0], "/trainer/").content.decode()
    assert "Pool reopens" in member_page and "Members only" in member_page
    assert "Coaches meeting" not in member_page
    assert "Coaches meeting" in trainer_page and "Members only" not in trainer_page


def test_staff_menu_follows_grants(client_for):
    """K40 (3): one admin portal; menu items filtered by grant()."""
    owner = get(client_for(RoleName.OWNER)[0], "/staff/").content.decode()
    desk = get(client_for(RoleName.RECEPTIONIST)[0], "/staff/").content.decode()
    assert reverse("audit_query_logs") in owner
    assert reverse("audit_query_logs") not in desk


def test_overview_quick_links_follow_the_menu(client_for):
    """2026-11-17 layout: staff/trainer overviews link the pages their menu allows (grant())."""
    owner = get(client_for(RoleName.OWNER)[0], "/staff/").content.decode()
    desk = get(client_for(RoleName.RECEPTIONIST)[0], "/staff/").content.decode()
    coach = get(client_for(RoleName.TRAINER)[0], "/trainer/").content.decode()
    # 2026-12-21 (docs/15 §6): Owner/Manager get the analytics overview instead; the sidebar
    # still links every page their grants allow.
    assert "staff-overview" in owner and reverse("staff_revenue") in owner
    assert reverse("audit_query_logs") in owner
    assert "Quick links" in desk
    assert "Monthly revenue by type and method" not in desk  # no revenue grant
    assert "Recent SQL templates and their status" not in desk
    # U6: the trainer home is a timeline; "My members" links the trainer's own list.
    assert reverse("trainer_members") in coach and reverse("staff_members") not in coach


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.TRAINER, RoleName.MEMBER])
def test_no_template_comment_reaches_the_page(client_for, role):
    """A multi-line {# #} is printed by Django; base.html uses {% comment %}."""
    client, _ = client_for(role)
    body = get(client, reverse("home"), follow=True).content.decode()
    assert "{#" not in body and "#}" not in body


def test_vendor_files_match_their_checksums():
    sums = (STATIC / "vendor" / "SHA256SUMS").read_text().splitlines()
    assert len(sums) == 1  # htmx; Chart.js was removed in U5 (docs/15)
    for line in sums:
        digest, name = line.split()
        assert hashlib.sha256((STATIC / "vendor" / name).read_bytes()).hexdigest() == digest


def test_compiled_css_is_present():
    css = (STATIC / "css" / "app.css").read_text()
    assert "tailwindcss v4.3.3" in css
    assert ".bg-" in css or "--color-" in css
