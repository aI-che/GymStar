"""Decimal input steps, member error messages and subscription updates on the home page."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.memberships.models import MemberSubscription
from apps.memberships.services import MembershipError
from apps.portal.messages import CODE_MESSAGES
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)
RAW = "RAW-SERVICE-TEXT"


def _input(body: str, name: str) -> str:
    match = re.search(rf'<input[^>]*name="{re.escape(name)}"[^>]*>', body)
    assert match, f"no input named {name}"
    return match.group(0)


# step


@pytest.mark.parametrize(
    ("role", "url_name", "args", "name", "step"),
    [
        (RoleName.MEMBER, "member_workouts", [], "weight_kg", "0.01"),
        (RoleName.MEMBER, "member_workouts", [], "rpe", "0.1"),
        (RoleName.OWNER, "staff_plan_new", [], "price", "0.01"),
        (RoleName.TRAINER, "trainer_program_new", [], "slots-0-target_rpe", "0.1"),
    ],
)
def test_decimal_inputs_carry_their_step(client_for, role, url_name, args, name, step):
    client, _ = client_for(role)
    tag = _input(get(client, reverse(url_name, args=args)).content.decode(), name)
    assert 'type="number"' in tag and f'step="{step}"' in tag


def test_pt_amount_input_carries_its_step(client_for, make_user):
    client, _ = client_for(RoleName.RECEPTIONIST)
    member = make_user(RoleName.MEMBER)
    tag = _input(get(client, reverse("staff_member", args=[member.pk])).content.decode(),
                 "amount")  # fmt: skip
    assert 'step="0.01"' in tag


def test_integer_inputs_keep_whole_steps(client_for):
    client, _ = client_for(RoleName.MEMBER)
    tag = _input(get(client, reverse("member_workouts")).content.decode(), "sets_completed")
    assert "step=" not in tag or 'step="1"' in tag


# explain()


@pytest.fixture
def member_with_sub(client_for, make_sub, today):
    client, member = client_for(RoleName.MEMBER)
    return client, member, make_sub(today - 5 * D, today + 25 * D, member)


def _refuse(monkeypatch, name: str, code: str) -> None:
    def refuse(*args, **kwargs):
        raise MembershipError(code, RAW)

    monkeypatch.setattr(f"apps.portal.member.{name}", refuse)


def _nonce(client, page: str) -> str:
    body = get(client, reverse(page)).content.decode()
    return re.search(r'name="form_nonce" value="([^"]+)"', body).group(1)  # type: ignore[union-attr]


def _shown(response, code: str) -> None:
    body = response.content.decode()
    assert CODE_MESSAGES[code].replace("'", "&#x27;") in body
    assert RAW not in body


def test_freeze_refusal_is_explained(member_with_sub, monkeypatch):
    client, _, sub = member_with_sub
    _refuse(monkeypatch, "freeze_subscription", "not_current")
    _shown(post(client, reverse("member_freeze", args=[sub.pk]), {"days": 7}, follow=True),
           "not_current")  # fmt: skip


def test_unfreeze_refusal_is_explained(member_with_sub, monkeypatch):
    client, _, sub = member_with_sub
    _refuse(monkeypatch, "unfreeze_subscription_early", "not_frozen")
    _shown(post(client, reverse("member_unfreeze", args=[sub.pk]), follow=True), "not_frozen")


def test_renew_refusal_is_explained(member_with_sub, make_plan, monkeypatch):
    client, _, _ = member_with_sub
    plan = make_plan()
    _refuse(monkeypatch, "enroll_or_renew_member", "plan_inactive")
    data = {"plan": plan.pk, "payment_method": "Credit_Card",
            "form_nonce": _nonce(client, "member_membership")}  # fmt: skip
    _shown(post(client, reverse("member_renew"), data, follow=True), "plan_inactive")


def test_registration_refusal_is_explained(make_plan, monkeypatch):
    from django.test import Client

    client = Client()
    plan = make_plan()
    _refuse(monkeypatch, "register_member_and_enroll", "plan_inactive")
    password = "Strong-pass-2026!"  # noqa: S105 - test value
    data = {"first_name": "Ada", "last_name": "L", "email": "ada.m2@example.test",
            "password1": password, "password2": password, "plan": plan.pk,
            "payment_method": "Credit_Card", "form_nonce": _nonce(client, "register")}  # fmt: skip
    response = post(client, reverse("register"), data)
    assert response.status_code == 200
    _shown(response, "plan_inactive")


def test_taken_email_still_lands_on_the_email_field(make_plan, make_user):
    from django.test import Client

    client = Client()
    taken = make_user(RoleName.MEMBER)
    password = "Strong-pass-2026!"  # noqa: S105 - test value
    data = {"first_name": "Ada", "last_name": "L", "email": taken.email,
            "password1": password, "password2": password, "plan": make_plan().pk,
            "payment_method": "Credit_Card", "form_nonce": _nonce(client, "register")}  # fmt: skip
    body = post(client, reverse("register"), data).content.decode()
    assert "already registered" in body


# lazy paths on the member home


def test_home_shows_a_due_freeze_as_active(client_for, make_sub, make_user, today):
    client, member = client_for(RoleName.MEMBER)
    sub = make_sub(today - 20 * D, today + 10 * D, member, status="Frozen",
                   freeze_start_date=today - 20 * D, freeze_planned_end_date=today - 13 * D,
                   freeze_end_date=today - 13 * D,
                   frozen_by=make_user(RoleName.RECEPTIONIST))  # fmt: skip
    body = get(client, reverse("member_home")).content.decode()
    sub.refresh_from_db()
    assert sub.status == "Active"
    assert ">Active<" in body and ">Frozen<" not in body


def test_home_expires_a_finished_period(client_for, make_sub, today):
    client, member = client_for(RoleName.MEMBER)
    sub = make_sub(today - 30 * D, today - D, member)  # stored Active, ended yesterday
    get(client, reverse("member_home"))
    sub.refresh_from_db()
    assert sub.status == "Expired"
    assert MemberSubscription.objects.filter(member=member, status="Active").count() == 0
