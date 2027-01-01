"""register_member_and_enroll(): users INSERT + SP 1 in one audited scope (TXN-UC-01, K18, K32)."""

import inspect
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.memberships.enrollment import register_member_and_enroll
from apps.memberships.models import MemberSubscription
from apps.memberships.services import MembershipError

pytestmark = pytest.mark.django_db

PROFILE: dict[str, Any] = {
    "email": "New.Member@Example.org",
    "password": "s3cret-pass",
    "first_name": "New",
    "last_name": "Member",
}


def _count(table: str) -> int:
    with connection.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
        return cur.fetchone()[0]


def test_registers_a_member_and_enrols(make_plan):
    plan = make_plan()
    user_id, sub_id = register_member_and_enroll(
        **PROFILE, phone="+90 555 000 0000", plan_id=plan.pk, payment_method="Transfer"
    )
    user = User.objects.get(pk=user_id)
    assert user.role.role_name == "Member" and user.is_active
    assert user.check_password("s3cret-pass")
    assert user.phone == "+90 555 000 0000"
    sub = MemberSubscription.objects.get(pk=sub_id)
    assert (sub.member_id, sub.status) == (user_id, "Active")


def test_signature_is_keyword_only_with_explicit_fields():
    """No **kwargs: role, is_active and other columns cannot be smuggled in (K18, K32)."""
    params = inspect.signature(register_member_and_enroll).parameters.values()
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in params)
    assert {p.name for p in params} == {
        "email",
        "password",
        "first_name",
        "last_name",
        "phone",
        "gender",
        "birth_date",
        "emergency_contact_name",
        "emergency_contact_phone",
        "preferred_payment_method",
        "plan_id",
        "payment_method",
        "staff_id",
    }


@pytest.mark.parametrize("extra", [{"role": "Owner"}, {"is_active": False}, {"role_id": 1}])
def test_extra_fields_are_rejected(make_plan, extra):
    with pytest.raises(TypeError):
        register_member_and_enroll(
            **PROFILE, plan_id=make_plan().pk, payment_method="Transfer", **extra
        )
    assert not User.objects.filter(email__iexact=PROFILE["email"]).exists()


def test_email_taken_case_insensitive(make_user, make_plan):
    existing = make_user()
    users = _count("users")
    with pytest.raises(MembershipError) as info:
        register_member_and_enroll(
            **{**PROFILE, "email": existing.email.upper()},
            plan_id=make_plan().pk,
            payment_method="Transfer",
        )
    assert info.value.code == "email_taken"
    assert (_count("users"), _count("member_subscriptions")) == (users, 0)


def test_failed_enrolment_leaves_no_user(make_plan):
    users = _count("users")
    with pytest.raises(MembershipError) as info:
        register_member_and_enroll(
            **PROFILE, plan_id=make_plan(is_active=False).pk, payment_method="Transfer"
        )
    assert info.value.code == "plan_inactive"
    assert _count("users") == users
    assert (_count("member_subscriptions"), _count("payments_and_pos")) == (0, 0)


def test_bad_method_refused_before_any_write(make_plan):
    users = _count("users")
    with pytest.raises(MembershipError) as info:
        register_member_and_enroll(**PROFILE, plan_id=make_plan().pk, payment_method="Bitcoin")
    assert info.value.code == "invalid_payment_method"
    assert _count("users") == users


def _register_with(make_plan, **overrides):
    plan_id = overrides.pop("plan_id", None) or make_plan().pk
    fields = {**PROFILE, "plan_id": plan_id, "payment_method": "Transfer", **overrides}
    with CaptureQueriesContext(connection) as queries:
        try:
            register_member_and_enroll(**fields)
        finally:
            assert len(queries) == 0  # refused before any query: no user row either


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"password": ""}, "password_required"),
        ({"email": ""}, "email_required"),
        ({"payment_method": "Bitcoin"}, "invalid_payment_method"),
    ],
)
def test_minimum_input_rules_without_a_query(make_plan, overrides, code):
    """R2/T2: no usable empty-password account; checks run before the users INSERT."""
    users = _count("users")
    with pytest.raises(MembershipError) as info:
        _register_with(make_plan, **overrides)
    assert info.value.code == code
    assert _count("users") == users


@pytest.mark.parametrize(
    "overrides",
    [{"password": None}, {"password": 123}, {"email": None}, {"plan_id": "1"}],
)
def test_wrong_types_without_a_query(make_plan, overrides):
    with pytest.raises(TypeError):
        _register_with(make_plan, **overrides)
