"""SP 1 sp_enroll_or_renew_member + enroll_or_renew_member() (docs/02 §3; K16, K18, K30, K32).

Atomic: the subscription and its receipt are written together or not at all."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import DatabaseError, IntegrityError, connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.core.errors import BUSINESS_SQLSTATE, business_error_code
from apps.memberships import enrollment
from apps.memberships.enrollment import enroll_or_renew_member
from apps.memberships.models import MemberSubscription
from apps.memberships.services import MembershipError
from tests.accounts._db import rejected, savepoint

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
INT8_MAX = 2**63 - 1


@pytest.fixture
def member(make_user):
    return make_user()


@pytest.fixture
def staff(make_user):
    return make_user(RoleName.RECEPTIONIST)


@pytest.fixture
def plan(make_plan):
    return make_plan(duration_days=30, price="120.50", includes_pt_sessions=3)


def _counts() -> tuple[int, int]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT (SELECT count(*) FROM member_subscriptions),"
            " (SELECT count(*) FROM payments_and_pos)"
        )
        return cur.fetchone()


def _receipts(subscription_id: int) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT member_id, staff_id, transaction_type, item_description, amount,
                      payment_method
               FROM payments_and_pos WHERE subscription_id = %s""",
            [subscription_id],
        )
        return cur.fetchall()


# --- catalog ----------------------------------------------------------------------------


def test_procedure_signature():
    with connection.cursor() as cur:
        cur.execute(
            """SELECT prokind, prosecdef, pg_get_function_arguments(oid) FROM pg_proc
               WHERE proname = 'sp_enroll_or_renew_member'"""
        )
        assert cur.fetchall() == [
            (
                "p",
                False,  # SECURITY INVOKER
                "IN p_member_id bigint, IN p_plan_id bigint, IN p_payment_method character varying,"
                " IN p_staff_id bigint, INOUT p_subscription_id bigint DEFAULT NULL::bigint",
            )
        ]


# --- new enrolment and renewal ----------------------------------------------------------


def test_new_member_enrolment(member, plan, staff, today):
    sub_id = enroll_or_renew_member(member.pk, plan.pk, "Cash", staff.pk)
    sub = MemberSubscription.objects.get(pk=sub_id)
    assert (sub.member_id, sub.plan_id, sub.status) == (member.pk, plan.pk, "Active")
    assert (sub.start_date, sub.end_date) == (today, today + 30 * D)  # end = start + duration
    assert (sub.remaining_pt_sessions, sub.auto_renew) == (3, False)  # R7
    assert _receipts(sub_id) == [
        (member.pk, staff.pk, "Membership", plan.plan_name, Decimal("120.50"), "Cash")
    ]


@pytest.mark.parametrize("method", ["Credit_Card", "Transfer"])
def test_online_purchase_without_staff(member, plan, method):
    sub_id = enroll_or_renew_member(member.pk, plan.pk, method)
    assert _receipts(sub_id)[0][1] is None  # staff_id NULL (K18)


def test_renewal_starts_the_day_after_the_current_end(member, plan, make_sub, today):
    make_sub(today - 20 * D, today + 10 * D, member)
    sub = MemberSubscription.objects.get(pk=enroll_or_renew_member(member.pk, plan.pk, "Transfer"))
    assert (sub.start_date, sub.end_date, sub.status) == (
        today + 11 * D,
        today + 41 * D,
        "Active",  # a future period; K17 ignores it at check-in until it starts
    )


def test_renewal_after_a_frozen_subscription(member, plan, make_sub, staff, today):
    make_sub(
        today - 5 * D,
        today + 35 * D,
        member,
        status="Frozen",
        freeze_start_date=today,
        freeze_planned_end_date=today + 10 * D,
        freeze_end_date=today + 10 * D,
        frozen_by=staff,
    )
    sub_id = enroll_or_renew_member(member.pk, plan.pk, "Transfer")
    assert MemberSubscription.objects.get(pk=sub_id).start_date == today + 36 * D


def test_stale_active_subscription_renews_from_today(member, plan, make_sub, today):
    """K32: SP 1 does no lazy expiry; max(end + 1, today) is already right."""
    make_sub(today - 40 * D, today - 5 * D, member)  # still Active, never expired
    sub_id = enroll_or_renew_member(member.pk, plan.pk, "Transfer")
    assert MemberSubscription.objects.get(pk=sub_id).start_date == today


@pytest.mark.parametrize("status", ["Expired", "Cancelled", "Pending"])
def test_other_states_are_not_the_current_subscription(member, plan, make_sub, today, status):
    make_sub(today - 5 * D, today + 25 * D, member, status=status)
    sub_id = enroll_or_renew_member(member.pk, plan.pk, "Transfer")
    assert MemberSubscription.objects.get(pk=sub_id).start_date == today


def test_stacked_purchases_are_contiguous(member, plan, today):
    """K32 (4): no limit on future periods; each starts the day after the previous one."""
    ids = [enroll_or_renew_member(member.pk, plan.pk, "Transfer") for _ in range(3)]
    periods = [
        MemberSubscription.objects.values_list("start_date", "end_date").get(pk=i) for i in ids
    ]
    assert periods == [
        (today, today + 30 * D),
        (today + 31 * D, today + 61 * D),
        (today + 62 * D, today + 92 * D),
    ]
    assert _counts() == (3, 3)


def test_raw_call_returns_the_new_id_and_ignores_an_input_id(member, plan):
    with connection.cursor() as cur:
        cur.execute(
            "CALL sp_enroll_or_renew_member(%s, %s, %s, %s, %s)",
            [member.pk, plan.pk, "Transfer", None, 987654],
        )
        [(sub_id,)] = cur.fetchall()
    assert sub_id != 987654
    assert MemberSubscription.objects.filter(pk=sub_id, member=member).exists()


def test_subscription_is_opened_pending_and_activated_by_trigger_4(member, plan):
    """T1: SP 1 opens the row Pending (PDF, docs/11); only the receipt's Trigger 4 makes it
    Active. With the trigger disabled (inside this test's transaction) it stays Pending."""
    with connection.cursor() as cur:
        cur.execute("ALTER TABLE payments_and_pos DISABLE TRIGGER trg_activate_sub_on_payment")
        cur.execute(
            "CALL sp_enroll_or_renew_member(%s, %s, %s, %s)",
            [member.pk, plan.pk, "Transfer", None],
        )
        [(sub_id,)] = cur.fetchall()
    assert MemberSubscription.objects.get(pk=sub_id).status == "Pending"
    assert len(_receipts(sub_id)) == 1


# --- refusals: nothing is written ---------------------------------------------------------


def _assert_refused(code: str, *args) -> None:
    before = _counts()
    with pytest.raises(MembershipError) as info:
        enroll_or_renew_member(*args)
    assert info.value.code == code
    assert _counts() == before


def test_unknown_member(plan):
    _assert_refused("member_not_found", 987654321, plan.pk, "Transfer")


def test_member_must_be_an_active_member(make_user, plan, staff):
    inactive = make_user()
    inactive.is_active = False
    inactive.save()
    _assert_refused("member_not_eligible", inactive.pk, plan.pk, "Transfer")
    _assert_refused("member_not_eligible", staff.pk, plan.pk, "Transfer")  # not a Member


def test_plan_must_exist_and_be_active(member, make_plan):
    _assert_refused("plan_not_found", member.pk, 987654321, "Transfer")
    _assert_refused("plan_inactive", member.pk, make_plan(is_active=False).pk, "Transfer")


@pytest.mark.parametrize("role", [RoleName.MEMBER, RoleName.TRAINER])
def test_staff_must_be_front_desk_or_management(member, plan, make_user, role):
    _assert_refused("staff_not_allowed", member.pk, plan.pk, "Cash", make_user(role).pk)


def test_inactive_or_unknown_staff(member, plan, make_user):
    clerk = make_user(RoleName.RECEPTIONIST)
    clerk.is_active = False
    clerk.save()
    _assert_refused("staff_not_allowed", member.pk, plan.pk, "Cash", clerk.pk)
    _assert_refused("staff_not_allowed", member.pk, plan.pk, "Cash", 987654321)


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST])
def test_allowed_staff_roles(member, plan, make_user, role):
    enroll_or_renew_member(member.pk, plan.pk, "Cash", make_user(role).pk)


def test_online_cash_refused(member, plan):
    _assert_refused("online_cash_not_allowed", member.pk, plan.pk, "Cash")


def test_refusal_is_gm001_with_a_bare_code(member):
    with pytest.raises(MembershipError) as info:
        enroll_or_renew_member(member.pk, 987654321, "Transfer")
    cause = info.value.__cause__
    assert isinstance(cause, DatabaseError)
    assert business_error_code(cause) == "plan_not_found"
    assert getattr(cause.__cause__, "sqlstate", None) == BUSINESS_SQLSTATE


# --- input contract (K32 (3)): no query for bad input --------------------------------------


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (("M", "P", "Bitcoin", None), "invalid_payment_method"),
        (("M", "P", "", None), "invalid_payment_method"),
        (("M", "P", "Credit_Card_XXL", None), "invalid_payment_method"),  # > VARCHAR(12)
        (("M", "P", "Ca\x00sh", None), "invalid_payment_method"),
        ((INT8_MAX + 1, "P", "Transfer", None), "member_not_found"),
        ((-INT8_MAX - 2, "P", "Transfer", None), "member_not_found"),
        (("M", INT8_MAX + 1, "Transfer", None), "plan_not_found"),
        (("M", "P", "Cash", INT8_MAX + 1), "staff_not_allowed"),
    ],
)
def test_out_of_domain_input_is_refused_without_a_query(member, plan, args, code):
    real = [member.pk if a == "M" else plan.pk if a == "P" else a for a in args]
    with CaptureQueriesContext(connection) as queries, pytest.raises(MembershipError) as info:
        enroll_or_renew_member(*real)
    assert info.value.code == code
    assert len(queries) == 0


@pytest.mark.parametrize(
    "args",
    [
        ("1", "P", "Transfer", None),
        (True, "P", "Transfer", None),
        (1.0, "P", "Transfer", None),
        (None, "P", "Transfer", None),
        ("M", "2", "Transfer", None),
        ("M", False, "Transfer", None),
        ("M", "P", None, None),
        ("M", "P", 1, None),
        ("M", "P", "Cash", "3"),
        ("M", "P", "Cash", True),
    ],
)
def test_wrong_types_raise_type_error_without_a_query(member, plan, args):
    real = [member.pk if a == "M" else plan.pk if a == "P" else a for a in args]
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        enroll_or_renew_member(*real)
    assert len(queries) == 0


# --- the database stays the last guard ----------------------------------------------------


def test_raw_call_with_a_bad_method_writes_nothing(member, plan):
    """K30: the payments CHECK rejects it and the subscription INSERT goes with it."""
    before = _counts()
    with rejected("payments_method_valid"), connection.cursor() as cur:
        cur.execute(
            "CALL sp_enroll_or_renew_member(%s, %s, %s, %s)",
            [member.pk, plan.pk, "Bitcoin", None],
        )
    assert _counts() == before


def test_service_maps_the_method_check_too(member, plan, monkeypatch):
    monkeypatch.setattr(enrollment, "PAYMENT_METHODS", frozenset({"Bitcoin"}))
    _assert_refused("invalid_payment_method", member.pk, plan.pk, "Bitcoin")


def test_unknown_gm001_code_is_not_swallowed(member, make_plan, monkeypatch):
    monkeypatch.setattr(enrollment, "SP1_CODES", frozenset())
    with pytest.raises(DatabaseError) as info:
        enroll_or_renew_member(member.pk, make_plan(is_active=False).pk, "Transfer")
    assert not isinstance(info.value, MembershipError)
    assert business_error_code(info.value) == "plan_inactive"


def test_business_error_code_helper():
    with pytest.raises(DatabaseError) as gm, savepoint(), connection.cursor() as cur:
        cur.execute(
            "DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'some_code'; END $$"
        )
    assert business_error_code(gm.value) == "some_code"
    with pytest.raises(DatabaseError) as plain, savepoint(), connection.cursor() as cur:
        cur.execute("DO $$ BEGIN RAISE EXCEPTION 'some_code'; END $$")  # P0001
    assert business_error_code(plain.value) is None
    with pytest.raises(IntegrityError) as other, savepoint(), connection.cursor() as cur:
        cur.execute("INSERT INTO membership_plans (plan_name) VALUES (NULL)")
    assert business_error_code(other.value) is None
