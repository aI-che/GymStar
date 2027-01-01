"""Bookings under concurrency (docs/04 K35 (3), (7); TXN-UC-02 CON-BR-01). Lock order
class_schedules → users → member_subscriptions; each call on its own thread (≤ 6 extra
connections). D2 (current_enrolled = non-cancelled bookings) holds after every round."""

from collections.abc import Callable
from datetime import timedelta

import pytest
from django.db import DatabaseError, connection

from apps.accounts.models import RoleName
from apps.core.errors import BusinessError, business_error_code
from apps.facilities.services import check_in
from apps.memberships.services import freeze_subscription
from apps.scheduling.bookings import book_class, mark_attendance
from apps.scheduling.services import cancel_class
from tests.audit._audit import in_thread, plain_atomic
from tests.memberships._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
ROUNDS = range(10)
CLASS_LOCK = "SELECT 1 FROM class_schedules WHERE schedule_id = %s FOR UPDATE"
USERS_LOCK = "SELECT 1 FROM users WHERE user_id = %s FOR UPDATE"
BOOK = "%INSERT INTO class_bookings%"


def _outcome(fn: Callable[[], object]) -> Callable[[], object]:
    def run() -> object:
        try:
            result = fn()
            return "ok" if result is None or isinstance(result, tuple) else result
        except BusinessError as exc:
            return exc.code
        except DatabaseError as exc:
            return business_error_code(exc) or exc

    return run


def _value(sql: str, params=()) -> object:
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


def _d2_holds() -> bool:
    return (
        _value(
            """SELECT count(*) FROM class_schedules c
               WHERE c.current_enrolled <> (SELECT count(*) FROM class_bookings b
                   WHERE b.schedule_id = c.schedule_id AND b.booking_status <> 'Cancelled')"""
        )
        == 0
    )


@pytest.mark.parametrize("round_no", ROUNDS)
def test_last_place(make_class, make_member, round_no):
    sid = make_class(max_participants=1)
    a, b = make_member(), make_member()
    results = run_queued(
        CLASS_LOCK, [sid], [_outcome(lambda m=m: book_class(m.pk, sid)) for m in (a, b)], BOOK
    )
    assert sorted(map(str, results)) == ["class_full", "ok"]
    assert _value("SELECT current_enrolled FROM class_schedules WHERE schedule_id = %s", [sid]) == 1
    assert _d2_holds()


@pytest.mark.parametrize("round_no", ROUNDS)
def test_double_click(make_class, make_member, round_no):
    sid, member = make_class(max_participants=5), make_member()
    calls = [_outcome(lambda: book_class(member.pk, sid)) for _ in range(2)]
    results = run_queued(CLASS_LOCK, [sid], calls, BOOK)
    assert sorted(map(str, results)) == ["already_booked", "ok"]
    assert _value("SELECT count(*) FROM class_bookings") == 1
    assert _d2_holds()


@pytest.mark.parametrize("round_no", ROUNDS)
def test_weekly_quota_race(make_class, make_member, today, round_no):
    """R1 under a race: the users row lock makes the second count see the first booking."""
    monday = today + timedelta(days=7 + (7 - today.weekday()) % 7)
    classes = [make_class(monday), make_class(monday + 2 * D)]
    member = make_member(quota=1)
    results = run_queued(
        USERS_LOCK,
        [member.pk],
        [_outcome(lambda s=s: book_class(member.pk, s)) for s in classes],
        BOOK,
    )
    assert sorted(map(str, results)) == ["ok", "weekly_quota_reached"]
    assert _d2_holds()


@pytest.mark.parametrize("round_no", ROUNDS)
def test_booking_and_class_cancellation(make_class, make_member, round_no):
    """G-1: either the class is cancelled first (booking refused) or the booking stays."""
    sid, member = make_class(), make_member()
    results = run_queued(
        CLASS_LOCK,
        [sid],
        [_outcome(lambda: book_class(member.pk, sid)), _outcome(lambda: cancel_class(sid))],
        [BOOK, "%FROM class_schedules%FOR NO KEY UPDATE%"],
    )
    assert results in (["ok", "ok"], ["class_not_scheduled", "ok"]), results
    if results[0] == "ok":
        assert _value("SELECT booking_status FROM class_bookings") == "Booked"
    assert _d2_holds()


@pytest.mark.parametrize("round_no", ROUNDS)
def test_booking_and_freeze_of_the_same_member(make_class, make_user, make_sub, make_plan,
                                               today, round_no):  # fmt: skip
    """class → users → subscriptions (booking) vs users → subscriptions (freeze): no
    deadlock; a freeze that wins first leaves no Active subscription for the class day."""
    sid, member, staff = make_class(), make_user(), make_user(RoleName.RECEPTIONIST)
    sub = make_sub(today - 5 * D, today + 60 * D, member, plan=make_plan())
    results = run_queued(
        USERS_LOCK,
        [member.pk],
        [
            _outcome(lambda: book_class(member.pk, sid)),
            _outcome(lambda: freeze_subscription(sub.pk, 10, staff.pk)),
        ],
        [BOOK, "%FROM users%"],
    )
    assert results in (["ok", "ok"], ["no_active_subscription", "ok"]), results
    assert _d2_holds()


@pytest.mark.parametrize("round_no", ROUNDS)
def test_booking_and_check_in_of_the_same_member(make_class, make_member, round_no):
    sid, member = make_class(), make_member()
    results = run_queued(
        USERS_LOCK,
        [member.pk],
        [
            _outcome(lambda: book_class(member.pk, sid)),
            _outcome(lambda: check_in(member.pk, "QR_Pass").status),
        ],
        [BOOK, "%INSERT INTO attendance_checkins%"],
    )
    assert results == ["ok", "Approved"], results
    assert _d2_holds()


def test_marking_attendance_takes_no_class_lock(make_class, make_member, make_booking, trainer,
                                                today):  # fmt: skip
    """K35 (4), (6): attendance (delta 0) leaves the class row alone, so the trainer's
    screen never waits for bookings of the same class."""
    past = make_class(today - D)
    member = make_member()
    make_booking(past, member.pk, "No_Show")  # seed history: no eligibility check

    def mark() -> str:
        with connection.cursor() as cur:
            cur.execute("SET statement_timeout = '3s'")
        mark_attendance(past, member.pk, True, trainer.pk)
        return "ok"

    with plain_atomic(), connection.cursor() as cur:
        cur.execute(CLASS_LOCK, [past])
        assert in_thread(mark) == "ok"
    assert _value("SELECT booking_status FROM class_bookings") == "Attended"
    assert _d2_holds()
