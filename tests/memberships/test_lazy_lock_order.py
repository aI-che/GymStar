"""fn_lazy_unfreeze / fn_lazy_expire lock subscription rows in subscription_id order
(docs/04 K33 (10), job E-LK), so a bulk run and a per-member run never deadlock, whatever
plan each one gets.

Setup: one member, two due rows `low` < `high` (ids). A HOT update of `low` moves its live
tuple behind `high` in the heap, while the EXCLUDE gist index still lists `low` first. So a
seq scan (bulk) meets `high` first and an index scan (per member) meets `low` first. A
third session holds `high`; the bulk call queues on it, then the per-member call locks
`low` and queues too; on release the bulk call wants `low`: unordered locking deadlocks."""

import threading
import time
from collections.abc import Callable
from datetime import timedelta

import pytest
from django.db import connection, connections

from apps.accounts.models import RoleName
from apps.memberships.models import MemberSubscription
from apps.memberships.services import lazy_expire, lazy_unfreeze, unfreeze_subscription_early
from tests.audit._audit import in_thread, plain_atomic

from ._concurrency import _waiters

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
SEQ_SCAN = ["SET enable_indexscan = off", "SET enable_bitmapscan = off"]
INDEX_SCAN = ["SET enable_seqscan = off", "SET enable_bitmapscan = off"]


def _call(function: str, member_id: int | None, plan: list[str], tag: str) -> Callable[[], int]:
    def run() -> int:
        with connection.cursor() as cur:
            for setting in plan:
                cur.execute(setting)
            cur.execute(f"/* {tag} */ SELECT {function}(%s)", [member_id])  # noqa: S608
            return cur.fetchone()[0]

    return run


def _queue_in_order(lock_id: int, calls: list[tuple[str, Callable[[], object]]]) -> list[object]:
    """Hold the row `lock_id`; start each call only after the previous one waits on a lock
    while running a query LIKE its pattern (or has already finished without waiting)."""
    results: list[object] = [None] * len(calls)

    def target(i: int) -> None:
        try:
            results[i] = calls[i][1]()
        except BaseException as exc:
            results[i] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=target, args=(i,)) for i in range(len(calls))]
    with plain_atomic(), connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM member_subscriptions WHERE subscription_id = %s FOR UPDATE", [lock_id]
        )
        patterns: list[str] = []
        for i, (thread, (pattern, _)) in enumerate(zip(threads, calls, strict=True)):
            patterns.append(pattern)
            thread.start()
            deadline = time.monotonic() + 15
            while thread.is_alive() and _waiters(patterns) < i + 1:
                assert time.monotonic() < deadline, f"{pattern} never queued"
                time.sleep(0.02)
    for thread in threads:
        thread.join(timeout=60)
    return results


def _move_behind(sub) -> None:
    """HOT update (no indexed column changes): the live tuple goes to a later heap slot."""
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE member_subscriptions SET auto_renew = NOT auto_renew"
            " WHERE subscription_id = %s",
            [sub.pk],
        )


def _statuses(*subs) -> list[str]:
    return [MemberSubscription.objects.get(pk=s.pk).status for s in subs]


@pytest.mark.parametrize("round_no", range(5))
def test_bulk_and_member_expiry_do_not_deadlock(make_sub, make_user, today, round_no):
    member = make_user()
    low = make_sub(today - 30 * D, today - D, member)
    high = make_sub(today - 60 * D, today - 31 * D, member)
    _move_behind(low)
    results = _queue_in_order(
        high.pk,
        [
            ("%/* bulk */%", _call("fn_lazy_expire", None, SEQ_SCAN, "bulk")),
            ("%/* member */%", _call("fn_lazy_expire", member.pk, INDEX_SCAN, "member")),
        ],
    )
    assert all(isinstance(r, int) for r in results), results
    assert sum(results) == 2  # type: ignore[arg-type]  # each row expired exactly once
    assert _statuses(low, high) == ["Expired", "Expired"]


@pytest.mark.parametrize("round_no", range(5))
def test_bulk_and_member_unfreeze_do_not_deadlock(make_sub, make_user, today, round_no):
    member, staff = make_user(), make_user(RoleName.RECEPTIONIST)

    def due(start: int, end: int) -> MemberSubscription:
        return make_sub(
            today + start * D,
            today + end * D,
            member,
            status="Frozen",
            freeze_start_date=today + start * D,
            freeze_planned_end_date=today + (start + 7) * D,
            freeze_end_date=today + (start + 7) * D,  # due: in the past
            frozen_by=staff,
        )

    low = due(-20, 10)
    high = due(-40, -21)
    _move_behind(low)
    results = _queue_in_order(
        high.pk,
        [
            ("%/* bulk */%", _call("fn_lazy_unfreeze", None, SEQ_SCAN, "bulk")),
            ("%/* member */%", _call("fn_lazy_unfreeze", member.pk, INDEX_SCAN, "member")),
        ],
    )
    assert all(isinstance(r, int) for r in results), results
    assert sum(results) == 2  # type: ignore[arg-type]
    assert _statuses(low, high) == ["Active", "Active"]


@pytest.mark.parametrize("round_no", range(5))
def test_bulk_unfreeze_and_early_unfreeze_of_a_due_freeze(make_sub, make_user, today, round_no):
    """A service holding one subscription row must not then call a lazy function
    (it would lock a lower id after a higher one). Early unfreeze of an already due freeze
    updates only its own, already locked row."""
    member, staff = make_user(), make_user(RoleName.RECEPTIONIST)

    def due(start: int, end: int) -> MemberSubscription:
        return make_sub(
            today + start * D,
            today + end * D,
            member,
            status="Frozen",
            freeze_start_date=today + start * D,
            freeze_planned_end_date=today + (start + 7) * D,
            freeze_end_date=today + (start + 7) * D,
            frozen_by=staff,
        )

    low, high = due(-40, -21), due(-20, 10)

    def early() -> str:
        unfreeze_subscription_early(high.pk)
        return "ok"

    results = _queue_in_order(
        low.pk,
        [
            ("%/* bulk */%", _call("fn_lazy_unfreeze", None, [], "bulk")),
            ("%fn_lazy_unfreeze%", early),  # the old code waited inside the lazy call
        ],
    )
    assert not any(isinstance(r, BaseException) for r in results), results
    assert _statuses(low, high) == ["Active", "Active"]


def test_setup_really_crosses_the_scan_orders(make_sub, make_user, today):
    """Guard for the setup above: heap order and gist index order differ."""
    member = make_user()
    low = make_sub(today - 30 * D, today - D, member)
    high = make_sub(today - 60 * D, today - 31 * D, member)
    _move_behind(low)
    with connection.cursor() as cur:
        cur.execute(
            "SELECT array_agg(subscription_id ORDER BY ctid) FROM member_subscriptions"
            " WHERE member_id = %s",
            [member.pk],
        )
        assert cur.fetchone() == ([high.pk, low.pk],)


@pytest.mark.parametrize("function", ["fn_lazy_expire", "fn_lazy_unfreeze"])
def test_functions_lock_in_subscription_id_order(function):
    with connection.cursor() as cur:
        cur.execute("SELECT prosrc FROM pg_proc WHERE proname = %s", [function])
        (source,) = cur.fetchone()
    assert "ORDER BY subscription_id" in source and "FOR NO KEY UPDATE" in source


@pytest.mark.parametrize(("function", "frozen"), [(lazy_expire, False), (lazy_unfreeze, True)])
def test_lazy_lock_does_not_wait_for_a_key_share_holder(
    make_sub, make_user, today, function, frozen
):
    """FOR NO KEY UPDATE, like the plain UPDATE before; an FK check holding
    FOR KEY SHARE on the row (e.g. a receipt being inserted) is not waited for."""
    if frozen:  # freeze due yesterday
        sub = make_sub(
            today - 30 * D,
            today + 5 * D,
            status="Frozen",
            freeze_start_date=today - 8 * D,
            freeze_planned_end_date=today - D,
            freeze_end_date=today - D,
            frozen_by=make_user(RoleName.RECEPTIONIST),
        )
    else:  # Active, ended yesterday
        sub = make_sub(today - 30 * D, today - D)
    with plain_atomic(), connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM member_subscriptions WHERE subscription_id = %s FOR KEY SHARE",
            [sub.pk],
        )
        assert in_thread(function) == 1  # bulk call; would block under FOR UPDATE
