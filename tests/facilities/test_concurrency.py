"""Check-in under concurrency (docs/04 K33 (8)): one lock order for every per-member writer,
users → member_subscriptions → payments_and_pos, so check-in, purchase, freeze and early
unfreeze of the same member queue instead of deadlocking. Bulk daily commands lock only
subscription rows. At most two extra sessions per test (connection limit)."""

import threading
from collections.abc import Callable
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connections

from apps.accounts.models import RoleName
from apps.facilities.services import check_in
from apps.memberships.enrollment import enroll_or_renew_member
from apps.memberships.models import MemberSubscription
from apps.memberships.services import (
    MembershipError,
    freeze_subscription,
    unfreeze_subscription_early,
)
from tests.memberships._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
ROUNDS = range(10)
USERS_LOCK = "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE"
SUB_LOCK = "SELECT 1 FROM member_subscriptions WHERE subscription_id = %s FOR UPDATE"
CHECKIN = "%INSERT INTO attendance_checkins%"
SP1 = "%CALL sp_enroll_or_renew_member%"
USERS_WAIT = "%FROM users%FOR NO KEY UPDATE%"


def _scan(member_id: int) -> Callable[[], str]:
    return lambda: check_in(member_id, "QR_Pass").status


def _outcome(fn: Callable[[], object]) -> Callable[[], object]:
    def run() -> object:
        try:
            fn()
            return "ok"
        except MembershipError as exc:
            return exc.code

    return run


def _status(sub) -> str:
    return MemberSubscription.objects.get(pk=sub.pk).status


def _periods(member) -> list[tuple]:
    return sorted(
        MemberSubscription.objects.filter(member=member).values_list(
            "start_date", "end_date", "status"
        )
    )


def run_together(calls: list[Callable[[], object]]) -> list[object]:
    """Start the calls at one barrier (no lock held): they race instead of queueing."""
    results: list[object] = [None] * len(calls)
    barrier = threading.Barrier(len(calls))

    def target(i: int) -> None:
        try:
            barrier.wait(timeout=10)
            results[i] = calls[i]()
        except BaseException as exc:
            results[i] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=target, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


# --- the trigger takes the member lock -------------------------------------------------


def test_check_in_waits_for_the_member_lock(make_user):
    member = make_user()
    [status] = run_queued(USERS_LOCK, [member.pk], [_scan(member.pk)], waiting=CHECKIN)
    assert status == "Rejected_No_Sub"


# --- two writers of the same member ----------------------------------------------------


@pytest.mark.parametrize("round_no", ROUNDS)
def test_two_check_ins_of_an_expired_member(make_sub, today, round_no):
    sub = make_sub(today - 30 * D, today - D)
    results = run_queued(USERS_LOCK, [sub.member_id], [_scan(sub.member_id)] * 2, waiting=CHECKIN)
    assert results == ["Rejected_Expired", "Rejected_Expired"]
    assert _status(sub) == "Expired"


def _stale_member(make_sub, today):
    """An Active row that ended yesterday (not yet lazily expired)."""
    return make_sub(today - 30 * D, today - D)


def _assert_check_in_and_purchase(sub, results, today) -> None:
    """Check-in first: it expires the old row and rejects, SP 1 then starts today. SP 1
    first: it starts today (max(end + 1, today)), the check-in expires the old row and is
    approved by the new one. Either way the same two periods remain."""
    status, purchase = results
    assert isinstance(purchase, int), purchase
    assert status in {"Rejected_Expired", "Approved"}, status
    assert _periods(sub.member) == [
        (today - 30 * D, today - D, "Expired"),
        (today, today + 30 * D, "Active"),
    ]
    assert check_in(sub.member_id, "QR_Pass").status == "Approved"


@pytest.mark.parametrize("round_no", ROUNDS)
def test_check_in_and_purchase_queue(make_sub, make_plan, today, round_no):
    sub, plan = _stale_member(make_sub, today), make_plan(duration_days=30)
    results = run_queued(
        USERS_LOCK,
        [sub.member_id],
        [_scan(sub.member_id), lambda: enroll_or_renew_member(sub.member_id, plan.pk, "Transfer")],
        waiting=[CHECKIN, SP1],
    )
    _assert_check_in_and_purchase(sub, results, today)


@pytest.mark.parametrize("round_no", ROUNDS)
def test_check_in_and_purchase_race(make_sub, make_plan, today, round_no):
    sub, plan = _stale_member(make_sub, today), make_plan(duration_days=30)
    results = run_together(
        [_scan(sub.member_id), lambda: enroll_or_renew_member(sub.member_id, plan.pk, "Transfer")]
    )
    _assert_check_in_and_purchase(sub, results, today)


@pytest.mark.parametrize("round_no", ROUNDS)
def test_check_in_and_freeze(make_sub, make_user, today, round_no):
    sub, staff = make_sub(today - 5 * D, today + 25 * D), make_user(RoleName.RECEPTIONIST)
    status, frozen = run_queued(
        USERS_LOCK,
        [sub.member_id],
        [_scan(sub.member_id), _outcome(lambda: freeze_subscription(sub.pk, 10, staff.pk))],
        waiting=[CHECKIN, USERS_WAIT],
    )
    assert frozen == "ok"
    assert status in {"Approved", "Rejected_Frozen"}, status
    assert _status(sub) == "Frozen"


@pytest.mark.parametrize("round_no", ROUNDS)
def test_check_in_and_early_unfreeze(make_sub, make_user, today, round_no):
    sub = make_sub(
        today - 10 * D,
        today + 25 * D,
        status="Frozen",
        freeze_start_date=today - 2 * D,
        freeze_planned_end_date=today + 5 * D,
        freeze_end_date=today + 5 * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    status, unfrozen = run_queued(
        USERS_LOCK,
        [sub.member_id],
        [_scan(sub.member_id), _outcome(lambda: unfreeze_subscription_early(sub.pk))],
        waiting=[CHECKIN, USERS_WAIT],
    )
    assert unfrozen == "ok"
    assert status in {"Rejected_Frozen", "Approved"}, status
    sub.refresh_from_db()
    assert (sub.status, sub.end_date, sub.freeze_end_date) == ("Active", today + 20 * D, today)


# --- bulk commands lock only subscription rows -------------------------------------------


def _command(name: str) -> Callable[[], str]:
    def run() -> str:
        out = StringIO()
        call_command(name, stdout=out)
        return out.getvalue().strip()

    return run


@pytest.mark.parametrize("round_no", ROUNDS)
def test_bulk_expire_and_purchase(make_sub, make_plan, today, round_no):
    sub, plan = _stale_member(make_sub, today), make_plan(duration_days=30)
    expired, purchase = run_queued(
        SUB_LOCK,
        [sub.pk],
        [
            _command("subscriptions_expire"),
            lambda: enroll_or_renew_member(sub.member_id, plan.pk, "Transfer"),
        ],
        waiting=["%fn_lazy_expire%", SP1],
    )
    assert expired == "1 subscription(s) expired.", expired
    assert isinstance(purchase, int), purchase
    assert _periods(sub.member) == [
        (today - 30 * D, today - D, "Expired"),
        (today, today + 30 * D, "Active"),  # renews from today either way
    ]


@pytest.mark.parametrize("round_no", ROUNDS)
def test_bulk_unfreeze_and_check_in(make_sub, make_user, today, round_no):
    sub = make_sub(
        today - 20 * D,
        today + 20 * D,
        status="Frozen",
        freeze_start_date=today - 7 * D,
        freeze_planned_end_date=today,
        freeze_end_date=today,  # due today
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    unfrozen, status = run_queued(
        SUB_LOCK,
        [sub.pk],
        [_command("subscriptions_unfreeze"), _scan(sub.member_id)],
        waiting=["%fn_lazy_unfreeze%", CHECKIN],
    )
    assert status == "Approved"
    # Check-in first: it unfroze the row and the command finds nothing left.
    assert unfrozen in {"1 subscription(s) unfrozen.", "0 subscription(s) unfrozen."}, unfrozen
    assert _status(sub) == "Active"
