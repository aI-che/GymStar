"""TXN-UC-01 acceptance (docs/11, row by row) and SP 1 concurrency (K30 (3), K32 (2)).

Real commits: transaction=True."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection

from apps.accounts.models import RoleName, User
from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.memberships.enrollment import enroll_or_renew_member, register_member_and_enroll
from apps.memberships.models import MemberSubscription
from apps.memberships.services import MembershipError, freeze_subscription
from tests.audit._audit import in_thread

from ._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
CALL = "CALL sp_enroll_or_renew_member(%s, %s, %s, %s)"
EMAIL = "txn.uc01@example.org"
PASSWORD = "uc01-Secret-pw"  # noqa: S105 - throwaway test password


def _logs() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql, param_count, tx_status, executed_by_user_id FROM query_logs"
            " ORDER BY query_id"
        )
        return cur.fetchall()


def _register(plan, staff_id=None, method="Transfer"):
    return register_member_and_enroll(
        email=EMAIL,
        password=PASSWORD,
        first_name="Uc",
        last_name="Zero-One",
        plan_id=plan.pk,
        payment_method=method,
        staff_id=staff_id,
    )


# --- TXN-UC-01 ----------------------------------------------------------------------------


def test_txn_uc_01_registration_inside_one_audited_scope(make_plan, make_user, today):
    plan = make_plan(duration_days=30, price="99.90", includes_pt_sessions=2)
    staff = make_user(RoleName.RECEPTIONIST)
    with audit_cli_execution(), audited_atomic():
        user_id, sub_id = _register(plan, staff.pk, "Cash")
        # Inside the outermost scope the rows are PENDING_TX (seen from another session).
        pending = in_thread(_logs)
    rows = _logs()

    call_rows = [r for r in rows if r[0] == CALL]
    assert [r[1] for r in call_rows] == [4]  # parameterised CALL, param_count = 4
    assert {r[2] for r in pending} == {"PENDING_TX"}
    assert {r[2] for r in rows} == {"COMMITTED"}  # after the outermost scope
    assert {r[3] for r in rows} == {None}  # CLI: executed_by_user_id NULL
    assert any(r[0].startswith('INSERT INTO "users"') for r in rows)
    text = " ".join(r[0] for r in rows)
    assert EMAIL not in text and PASSWORD not in text and "pbkdf2" not in text
    assert "99.90" not in text and "Cash" not in text

    sub = MemberSubscription.objects.get(pk=sub_id)
    assert (sub.member_id, sub.status) == (user_id, "Active")  # Trigger 4
    assert (sub.start_date, sub.end_date) == (today, today + 30 * D)  # end = start + duration
    assert sub.remaining_pt_sessions == 2  # R7
    with connection.cursor() as cur:
        cur.execute(
            "SELECT amount, staff_id FROM payments_and_pos WHERE subscription_id = %s", [sub_id]
        )
        assert cur.fetchall() == [(Decimal("99.90"), staff.pk)]  # receipt = plan.price


def test_txn_uc_01_anonymous_self_registration(make_plan):
    plan = make_plan()
    with audit_cli_execution():
        _, sub_id = _register(plan)
    with connection.cursor() as cur:
        cur.execute("SELECT staff_id FROM payments_and_pos WHERE subscription_id = %s", [sub_id])
        assert cur.fetchall() == [(None,)]  # p_staff_id NULL (K18)
    assert {r[3] for r in _logs()} == {None}


def test_txn_uc_01_renewal_starts_after_the_current_end(make_plan, make_sub, make_user, today):
    member = make_user()
    make_sub(today - 10 * D, today + 20 * D, member)
    plan = make_plan(duration_days=30)
    with audit_cli_execution():
        sub_id = enroll_or_renew_member(member.pk, plan.pk, "Transfer")
    sub = MemberSubscription.objects.get(pk=sub_id)
    assert (sub.start_date, sub.end_date) == (today + 21 * D, today + 51 * D)


def test_txn_uc_01_sp_error_leaves_no_business_data(make_plan):
    inactive = make_plan(is_active=False)  # set up outside the audited command
    with audit_cli_execution(), pytest.raises(MembershipError):
        _register(inactive)
    assert not User.objects.filter(email__iexact=EMAIL).exists()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT (SELECT count(*) FROM member_subscriptions),"
            " (SELECT count(*) FROM payments_and_pos)"
        )
        assert cur.fetchone() == (0, 0)
    rows = _logs()
    assert [r[2] for r in rows if r[0] == CALL] == ["ERROR"]
    assert {r[2] for r in rows if r[0] != CALL} == {"ROLLED_BACK"}


# --- concurrency --------------------------------------------------------------------------


@pytest.mark.parametrize("round_no", range(15))
def test_two_simultaneous_purchases_queue_without_deadlock(make_plan, make_user, today, round_no):
    """Both CALLs wait on the member row; released together they run one after the other:
    no deadlock, no EXCLUDE error, the second is a renewal (Kart D saw 7/15 deadlocks on the
    non-SP path)."""
    member, plan = make_user(), make_plan(duration_days=30)
    results = run_queued(
        "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE",
        [member.pk],
        [lambda: enroll_or_renew_member(member.pk, plan.pk, "Transfer")] * 2,
        waiting="%CALL sp_enroll_or_renew_member%",
    )
    assert all(isinstance(r, int) for r in results), results
    periods = sorted(
        MemberSubscription.objects.filter(member=member).values_list(
            "start_date", "end_date", "status"
        )
    )
    assert periods == [
        (today, today + 30 * D, "Active"),
        (today + 31 * D, today + 61 * D, "Active"),
    ]
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM payments_and_pos WHERE member_id = %s", [member.pk])
        assert cur.fetchone() == (2,)


def _freeze_row(make_sub, member, today):
    return make_sub(today - 5 * D, today + 25 * D, member)


def test_freeze_then_purchase(make_sub, make_user, make_plan, today):
    member, staff = make_user(), make_user(RoleName.RECEPTIONIST)
    current = _freeze_row(make_sub, member, today)
    freeze_subscription(current.pk, 10, staff.pk)
    sub_id = enroll_or_renew_member(member.pk, make_plan().pk, "Transfer")
    assert MemberSubscription.objects.get(pk=sub_id).start_date == today + 36 * D  # sees +10


def test_purchase_then_freeze_conflicts(make_sub, make_user, make_plan, today):
    """K32 (4): a member with a future period cannot freeze into it."""
    member, staff = make_user(), make_user(RoleName.RECEPTIONIST)
    current = _freeze_row(make_sub, member, today)
    enroll_or_renew_member(member.pk, make_plan().pk, "Transfer")
    with pytest.raises(MembershipError) as info:
        freeze_subscription(current.pk, 10, staff.pk)
    assert info.value.code == "period_conflict"


@pytest.mark.parametrize("round_no", range(10))
def test_freeze_and_purchase_at_once_never_deadlock(
    make_sub, make_user, make_plan, today, round_no
):
    """K33 (8): both lock the member's users row first, so they queue there."""
    member, staff, plan = make_user(), make_user(RoleName.RECEPTIONIST), make_plan()
    current = _freeze_row(make_sub, member, today)

    def freeze() -> str:
        try:
            freeze_subscription(current.pk, 10, staff.pk)
            return "ok"
        except MembershipError as exc:
            return exc.code

    freeze_result, purchase = run_queued(
        "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE",
        [member.pk],
        [freeze, lambda: enroll_or_renew_member(member.pk, plan.pk, "Transfer")],
        waiting=["%FROM users%FOR NO KEY UPDATE%", "%CALL sp_enroll_or_renew_member%"],
    )
    assert isinstance(purchase, int), purchase
    start = MemberSubscription.objects.get(pk=purchase).start_date
    # Either order is valid, and each leaves a consistent result.
    assert (freeze_result, start) in {("ok", today + 36 * D), ("period_conflict", today + 26 * D)}
