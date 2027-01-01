"""L0 smoke: sign in per portal, see the layout, sign out (real browser)."""

import pytest
from playwright.sync_api import expect

from apps.accounts.models import RoleName

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


@pytest.mark.parametrize(
    ("role", "path", "heading"),
    [
        (RoleName.MEMBER, "/member/", "Member portal"),
        (RoleName.TRAINER, "/trainer/", "Trainer portal"),
        (RoleName.OWNER, "/staff/", "Overview"),
    ],  # fmt: skip
)
def test_sign_in_and_out(page, live_server, login, shot, make_user, role, path, heading):
    page.goto(f"{live_server.url}/")
    expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
    shot("l0-login")
    login(make_user(role))
    expect(page).to_have_url(f"{live_server.url}{path}")
    expect(page.get_by_role("heading", name=heading)).to_be_visible()
    shot(f"l0-{role.lower()}-home")
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
