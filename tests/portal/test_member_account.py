"""L1a member portal (docs/04 K40): self-registration with enrolment (K18, TXN-UC-01), the
membership page (freeze, early unfreeze, renewal) and the FR-MEM-04 profile."""

import re
from datetime import timedelta

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse

from apps.accounts.models import RoleName, User
from apps.memberships.models import MemberSubscription
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)
GOOD_PASSWORD = "Strong-pass-2026!"  # noqa: S105 - test value


def _nonce(client: Client, page: str = "register") -> str:
    body = get(client, reverse(page)).content.decode()
    match = re.search(r'name="form_nonce" value="([^"]+)"', body)
    assert match, "the registration form carries a one-time nonce"
    return match.group(1)


def _registration(plan, **changes) -> dict:
    return {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.test",
            "password1": GOOD_PASSWORD, "password2": GOOD_PASSWORD, "plan": plan.pk,
            "payment_method": "Credit_Card"} | changes  # fmt: skip


@pytest.fixture
def plan(make_plan):
    return make_plan(plan_name="Gold", duration_days=30, price="499.00",
                     includes_pt_sessions=2)  # fmt: skip


# --- registration -------------------------------------------------------------------------


def test_registration_page_lists_active_plans_only(make_plan, plan):
    make_plan(plan_name="Retired", is_active=False)
    body = get(Client(), reverse("register")).content.decode()
    assert "Gold" in body and "Retired" not in body
    assert "Cash" not in body  # online purchase: Credit_Card or Transfer (K18)


def test_register_enrols_and_signs_in(plan):
    client = Client()
    data = _registration(plan, form_nonce=_nonce(client))
    response = post(client, reverse("register"), data)
    assert (response.status_code, response["Location"]) == (302, reverse("member_home"))
    user = User.objects.get(email="ada@example.test")
    assert user.role.role_name == RoleName.MEMBER
    sub = MemberSubscription.objects.get(member=user)
    assert (sub.status, sub.remaining_pt_sessions) == ("Active", 2)
    assert "Gold" in get(client, reverse("member_home")).content.decode()


def test_double_submit_creates_one_account(plan):
    """L note (C-SP): a double click must not buy two periods."""
    client = Client()
    data = _registration(plan, form_nonce=_nonce(client))
    post(client, reverse("register"), data)
    second = post(client, reverse("register"), data)
    assert second.status_code == 302
    assert MemberSubscription.objects.count() == 1


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"password1": "short", "password2": "short"}, "too short"),
        ({"password2": "Other-pass-2026!"}, "do not match"),
        ({"password1": "   ", "password2": "   "}, "required"),
        ({"email": "not-an-email"}, "valid email"),
        ({"first_name": ""}, "required"),
        ({"payment_method": "Cash"}, "valid choice"),
    ],
)
def test_registration_form_rules(plan, changes, fragment):
    client = Client()
    data = _registration(plan, form_nonce=_nonce(client)) | changes
    response = post(client, reverse("register"), data)
    assert response.status_code == 200
    assert fragment in response.content.decode().lower()
    assert not User.objects.filter(email=data["email"]).exists()


def test_taken_email_is_reported(plan, make_user):
    taken = make_user(RoleName.MEMBER)
    client = Client()
    data = _registration(plan, email=taken.email.upper(), form_nonce=_nonce(client))
    response = post(client, reverse("register"), data)
    assert response.status_code == 200
    assert "already registered" in response.content.decode()


def test_signed_in_user_is_sent_home(client_for, plan):
    client, _ = client_for(RoleName.MEMBER)
    assert get(client, reverse("register"))["Location"] == "/"


# --- membership page ----------------------------------------------------------------------


@pytest.fixture
def member_with_sub(client_for, make_sub, plan, today):
    client, member = client_for(RoleName.MEMBER)
    sub = make_sub(today - 5 * D, today + 25 * D, member, plan=plan, remaining_pt_sessions=3)
    return client, member, sub


def test_membership_page(member_with_sub):
    client, _, sub = member_with_sub
    body = get(client, reverse("member_membership")).content.decode()
    assert "Gold" in body and "Active" in body
    assert "3" in body  # PT sessions left
    assert reverse("member_freeze", args=[sub.pk]) in body


def test_freeze_and_unfreeze_early(member_with_sub, today):
    client, _, sub = member_with_sub
    response = post(client, reverse("member_freeze", args=[sub.pk]), {"days": 10})
    assert response.status_code == 302
    sub.refresh_from_db()
    assert (sub.status, sub.end_date) == ("Frozen", today + 35 * D)
    body = get(client, reverse("member_membership")).content.decode()
    assert "Frozen" in body
    post(client, reverse("member_unfreeze", args=[sub.pk]))
    sub.refresh_from_db()
    assert sub.status == "Active"


@pytest.mark.parametrize("days", ["6", "31", "x", ""])
def test_freeze_length_is_validated(member_with_sub, days):
    client, _, sub = member_with_sub
    response = post(client, reverse("member_freeze", args=[sub.pk]), {"days": days},
                    follow=True)  # fmt: skip
    assert "between 7 and 30" in response.content.decode()
    sub.refresh_from_db()
    assert sub.status == "Active"


def test_service_refusal_is_shown(member_with_sub):
    client, _, sub = member_with_sub
    post(client, reverse("member_freeze", args=[sub.pk]), {"days": 7})
    post(client, reverse("member_unfreeze", args=[sub.pk]))
    response = post(client, reverse("member_freeze", args=[sub.pk]), {"days": 7}, follow=True)
    assert "frozen before" in response.content.decode()  # K11: once per subscription


def test_cannot_freeze_someone_elses_subscription(member_with_sub, make_sub, make_user, today):
    client, _, _ = member_with_sub
    other = make_sub(today - D, today + 20 * D, make_user(RoleName.MEMBER))
    assert post(client, reverse("member_freeze", args=[other.pk]), {"days": 7}).status_code == 403
    other.refresh_from_db()
    assert other.status == "Active"


def test_renew_online(member_with_sub, plan, today):
    client, member, sub = member_with_sub
    data = {"plan": plan.pk, "payment_method": "Transfer",
            "form_nonce": _nonce(client, "member_membership")}  # fmt: skip
    response = post(client, reverse("member_renew"), data)
    assert response.status_code == 302
    post(client, reverse("member_renew"), data)  # double click: refused by the nonce
    subs = list(MemberSubscription.objects.filter(member=member).order_by("start_date"))
    assert len(subs) == 2 and subs[1].start_date == sub.end_date + D


def test_renew_rejects_cash(member_with_sub, plan):
    client, member, _ = member_with_sub
    post(
        client,
        reverse("member_renew"),
        {
            "plan": plan.pk,
            "payment_method": "Cash",
            "form_nonce": _nonce(client, "member_membership"),
        },
    )
    assert MemberSubscription.objects.filter(member=member).count() == 1


# --- profile (FR-MEM-04) ------------------------------------------------------------------


def test_profile_update(client_for):
    client, member = client_for(RoleName.MEMBER)
    response = post(client, reverse("member_profile"), {
        "phone": "+90 555 000 11 22", "emergency_contact_name": "Grace",
        "emergency_contact_phone": "+90 555 111 22 33", "preferred_payment_method": "Transfer",
    })  # fmt: skip
    assert response.status_code == 302
    member.refresh_from_db()
    assert (member.emergency_contact_name, member.preferred_payment_method) == (
        "Grace", "Transfer",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        ({"emergency_contact_name": "Grace"}, "both"),
        ({"emergency_contact_name": "Grace", "emergency_contact_phone": "abc"}, "phone"),
        ({"emergency_contact_name": "   ", "emergency_contact_phone": "+90 555 111 22 33"}, "both"),
    ],  # fmt: skip
)
def test_profile_rules(client_for, data, fragment):
    client, member = client_for(RoleName.MEMBER)
    response = post(client, reverse("member_profile"), data)
    assert response.status_code == 200
    assert fragment in response.content.decode().lower()
    member.refresh_from_db()
    assert member.emergency_contact_name is None


def test_profile_cannot_change_role_or_email(client_for):
    client, member = client_for(RoleName.MEMBER)
    email = member.email
    post(client, reverse("member_profile"), {"email": "x@example.test", "role": 1,
                                              "is_active": False})  # fmt: skip
    member.refresh_from_db()
    assert (member.email, member.role.role_name, member.is_active) == (email, "Member", True)


def test_nul_character_is_refused(client_for):
    """H1 note: NUL in text input is refused by the form, not a raw psycopg error."""
    client, _ = client_for(RoleName.MEMBER)
    response = post(client, reverse("member_profile"), {"phone": "+90\x00555"})
    assert response.status_code == 200
    with connection.cursor() as cur:
        cur.execute("SELECT 1")
