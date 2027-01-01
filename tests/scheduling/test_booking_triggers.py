"""Trigger 1 trg_check_class_booking_eligibility and Trigger 2 trg_sync_class_enrolled_count
(docs/02 §3, docs/04 K14, K35 (3)–(4), R1, R2, R6). Raw SQL on purpose: the triggers are the
rule. D2 invariant after every scenario: current_enrolled = non-cancelled bookings."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta

import pytest
from django.db import DatabaseError, connection

from apps.accounts.models import RoleName
from apps.core.errors import business_error_code
from tests._clock import local_clock
from tests.accounts._db import savepoint

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
W = timedelta(weeks=1)


@contextmanager
def refused(code: str) -> Iterator[None]:
    with pytest.raises(DatabaseError) as info, savepoint():
        yield
    assert business_error_code(info.value) == code
    assert info.value.__cause__.diag.message_detail is None  # type: ignore[union-attr]


def run(sql: str, params: list) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params)


def value(sql: str, params: list):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


def enrolled(sid: int) -> int:
    return value("SELECT current_enrolled FROM class_schedules WHERE schedule_id = %s", [sid])


def set_status(bid: int, status: str) -> None:
    run("UPDATE class_bookings SET booking_status = %s WHERE booking_id = %s", [status, bid])


def at_local(day: date, hour: int, minute: int = 0) -> str:
    local = datetime(day.year, day.month, day.day, hour, minute)
    return (local - timedelta(hours=3)).replace(tzinfo=UTC).isoformat()


@pytest.fixture(autouse=True)
def d2_invariant():
    """docs/03 D2, K14: checked after every test in this module, on every class."""
    yield
    assert (
        value(
            """SELECT count(*) FROM class_schedules c
               WHERE c.current_enrolled <> (SELECT count(*) FROM class_bookings b
                   WHERE b.schedule_id = c.schedule_id AND b.booking_status <> 'Cancelled')""",
            [],
        )
        == 0
    )


@pytest.fixture
def cls(make_class):
    return make_class(max_participants=2)  # a week from today, 10:00–11:00


@pytest.fixture
def member(make_member):
    return make_member()


def monday_after(day: date) -> date:
    return day + timedelta(days=(7 - day.weekday()) % 7 or 7)


# --- eligibility (K35 (3) c) ----------------------------------------------------------


def test_booking_counts_and_stamps(cls, member, make_booking):
    bid = make_booking(cls, member.pk)
    assert enrolled(cls) == 1
    assert value(
        "SELECT booking_status = 'Booked' AND booked_at IS NOT NULL AND checked_in_at IS NULL"
        " FROM class_bookings WHERE booking_id = %s",
        [bid],
    )


def test_unknown_class(cls, member, make_booking):
    with refused("class_not_found"):
        make_booking(cls + 10_000, member.pk)


@pytest.mark.parametrize("status", ["Cancelled", "Completed"])
def test_class_must_be_scheduled(cls, member, make_booking, status):
    run("UPDATE class_schedules SET status = %s WHERE schedule_id = %s", [status, cls])
    with refused("class_not_scheduled"):
        make_booking(cls, member.pk)


def test_started_class(cls, member, make_booking, today):
    with local_clock(at_local(today + 7 * D, 10)), refused("class_already_started"):
        make_booking(cls, member.pk)
    with local_clock(at_local(today + 7 * D, 9, 59)):
        make_booking(cls, member.pk)


def test_unknown_member(cls, member, make_booking):
    with refused("member_not_found"):
        make_booking(cls, member.pk + 10_000)


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.RECEPTIONIST])
def test_member_role_required(cls, make_user, make_sub, make_booking, today, role):
    user = make_user(role)
    make_sub(today - 5 * D, today + 60 * D, user)
    with refused("member_not_eligible"):
        make_booking(cls, user.pk)


def test_inactive_member(cls, member, make_booking):
    """R6."""
    member.is_active = False
    member.save()
    with refused("member_not_eligible"):
        make_booking(cls, member.pk)


@pytest.mark.parametrize(
    ("sub", "ok"),
    [
        ({"end_offset": 7}, True),  # ends on the class day (inclusive, K16)
        ({"end_offset": 6}, False),  # ends the day before
        ({"start_offset": 8, "end_offset": 40}, False),  # starts after
        ({"status": "Pending"}, False),
        ({"status": "Cancelled"}, False),
    ],
)
def test_active_subscription_on_the_class_day(cls, make_user, make_sub, make_booking, today,
                                              sub, ok):  # fmt: skip
    member = make_user()
    start = today + sub.pop("start_offset", -5) * D
    make_sub(start, today + sub.pop("end_offset", 60) * D, member, **sub)
    if ok:
        make_booking(cls, member.pk)
    else:
        with refused("no_active_subscription"):
            make_booking(cls, member.pk)


def test_frozen_on_the_class_day_is_refused(cls, make_user, make_sub, make_booking, today):
    """K12: a freeze covering the class day (TXN-UC-02 'dondurma sürerken')."""
    member = make_user()
    make_sub(
        today - 5 * D,
        today + 60 * D,
        member,
        status="Frozen",
        freeze_start_date=today,
        freeze_planned_end_date=today + 10 * D,
        freeze_end_date=today + 10 * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    with refused("no_active_subscription"):
        make_booking(cls, member.pk)


def test_due_freeze_is_lazily_lifted_first(cls, make_user, make_sub, make_booking, today):
    """K11: fn_lazy_unfreeze runs before the subscription check."""
    member = make_user()
    sub = make_sub(
        today - 20 * D,
        today + 60 * D,
        member,
        status="Frozen",
        freeze_start_date=today - 10 * D,
        freeze_planned_end_date=today - D,
        freeze_end_date=today - D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    make_booking(cls, member.pk)
    assert value("SELECT status FROM member_subscriptions WHERE subscription_id = %s",
                 [sub.pk]) == "Active"  # fmt: skip


def test_class_full(cls, make_member, make_booking):
    make_booking(cls, make_member().pk)
    make_booking(cls, make_member().pk)
    with refused("class_full"):
        make_booking(cls, make_member().pk)
    assert enrolled(cls) == 2


def test_closed_room_does_not_block_the_counter(make_class, make_room, member, make_booking):
    """Trigger 2's UPDATE of current_enrolled does not fire Trigger 5 (K34 (8))."""
    room = make_room()
    sid = make_class(room_id=room)
    run("UPDATE rooms_facilities SET status = 'Closed' WHERE room_id = %s", [room])
    bid = make_booking(sid, member.pk)
    set_status(bid, "Cancelled")
    assert enrolled(sid) == 0


# --- weekly quota (R1, G-1) -----------------------------------------------------------


@pytest.fixture
def week(make_class, today):
    """Four classes: Monday, Sunday of the same ISO week, next Monday, a cancelled one."""
    monday = monday_after(today + 7 * D)
    return {
        "mon": make_class(monday),
        "sun": make_class(monday + 6 * D),
        "next": make_class(monday + 7 * D),
        "wed": make_class(monday + 2 * D),
    }


def test_quota_counts_the_iso_week(week, make_member, make_booking):
    member = make_member(quota=1)
    make_booking(week["mon"], member.pk)
    with refused("weekly_quota_reached"):
        make_booking(week["sun"], member.pk)
    make_booking(week["next"], member.pk)  # the next ISO week starts on Monday


def test_cancelled_booking_and_cancelled_class_do_not_count(week, make_member, make_booking):
    """G-1: a booking of a cancelled class stays but is not counted."""
    member = make_member(quota=1)
    first = make_booking(week["mon"], member.pk)
    set_status(first, "Cancelled")
    other = make_booking(week["wed"], member.pk)
    run("UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s", [week["wed"]])
    make_booking(week["sun"], member.pk)
    assert value("SELECT booking_status FROM class_bookings WHERE booking_id = %s",
                 [other]) == "Booked"  # fmt: skip


def test_attended_counts_toward_the_quota(week, make_member, make_booking):
    member = make_member(quota=1)
    first = make_booking(week["mon"], member.pk)
    set_status(first, "Attended")
    with refused("weekly_quota_reached"):
        make_booking(week["sun"], member.pk)


@pytest.mark.parametrize(("quota", "allowed"), [(None, 2), (0, 0), (2, 2)])
def test_quota_limits(week, make_member, make_booking, quota, allowed):
    member = make_member(quota=quota)
    for n, sid in enumerate((week["mon"], week["sun"])):
        if n < allowed:
            make_booking(sid, member.pk)
        else:
            with refused("weekly_quota_reached"):
                make_booking(sid, member.pk)


# --- transitions (K14, K35 (3) a, b, d) ----------------------------------------------------


@pytest.fixture
def booking(cls, member, make_booking):
    return make_booking(cls, member.pk)


def test_cancel_and_rebook(cls, booking):
    set_status(booking, "Cancelled")
    assert enrolled(cls) == 0
    set_status(booking, "Booked")
    assert enrolled(cls) == 1


def test_rebook_runs_the_eligibility_checks(cls, booking, make_member, make_booking):
    set_status(booking, "Cancelled")
    make_booking(cls, make_member().pk)
    make_booking(cls, make_member().pk)
    with refused("class_full"):
        set_status(booking, "Booked")


def test_cancel_after_start_is_refused(cls, booking, today):
    """R2."""
    with local_clock(at_local(today + 7 * D, 10)), refused("cancel_after_start"):
        set_status(booking, "Cancelled")
    assert enrolled(cls) == 1


@pytest.mark.parametrize("final", ["Attended", "No_Show"])
def test_attendance_keeps_the_counter_and_is_final(cls, booking, final):
    set_status(booking, final)
    assert enrolled(cls) == 1
    for back in ("Booked", "Cancelled"):
        with refused("attendance_final"):
            set_status(booking, back)
    set_status(booking, "No_Show" if final == "Attended" else "Attended")  # free (K35 (3) b)
    assert enrolled(cls) == 1


@pytest.mark.parametrize("final", ["Attended", "No_Show"])
def test_cancelled_cannot_become_attendance(booking, final):
    set_status(booking, "Cancelled")
    with refused("invalid_transition"):
        set_status(booking, final)


@pytest.mark.parametrize("column", ["schedule_id", "member_id"])
def test_booking_key_is_immutable(booking, make_class, make_member, column):
    new = make_class(start=time(14), end=time(15)) if column == "schedule_id" else make_member().pk
    with refused("booking_key_immutable"):
        run(f"UPDATE class_bookings SET {column} = %s WHERE booking_id = %s", [new, booking])  # noqa: S608


def test_other_columns_are_free(cls, booking):
    run("UPDATE class_bookings SET checked_in_at = now() WHERE booking_id = %s", [booking])
    assert enrolled(cls) == 1


def test_seed_rows_skip_eligibility_but_count(make_class, make_user, make_booking, today):
    """K35 (3) e: a non-Booked INSERT (seed history) is not checked; it is live (K14)."""
    past = make_class(today - 3 * D)
    nobody = make_user()  # no subscription
    make_booking(past, nobody.pk, "Attended")
    make_booking(past, make_user().pk, "Cancelled")
    assert enrolled(past) == 1


# --- deletes (Trigger 2, K14) ---------------------------------------------------------


def test_delete_of_a_live_booking_decrements(cls, booking, make_member, make_booking):
    cancelled = make_booking(cls, make_member().pk)
    set_status(cancelled, "Cancelled")
    run("DELETE FROM class_bookings WHERE booking_id = ANY(%s)", [[booking, cancelled]])
    assert enrolled(cls) == 0


def test_counter_never_goes_below_zero(cls, booking):
    run("UPDATE class_schedules SET current_enrolled = 0 WHERE schedule_id = %s", [cls])
    run("DELETE FROM class_bookings WHERE booking_id = %s", [booking])  # GREATEST(0, -1)
    assert enrolled(cls) == 0


def test_deleting_a_class_cascades_to_its_bookings(cls, booking):
    run("DELETE FROM class_schedules WHERE schedule_id = %s", [cls])
    assert value("SELECT count(*) FROM class_bookings WHERE booking_id = %s", [booking]) == 0


# --- independent audit 2026-11-15: gaps found by mutation (R1 filters, K16 start day) -------


def test_no_show_does_not_count_toward_the_quota(week, make_member, make_booking):
    """R1 counts Booked and Attended only: a No_Show leaves the weekly place free."""
    member = make_member(quota=1)
    first = make_booking(week["mon"], member.pk)
    set_status(first, "No_Show")
    make_booking(week["sun"], member.pk)


def test_quota_counts_only_the_members_own_bookings(week, make_member, make_booking):
    """R1 is per member: other members' bookings in the same week do not use the quota."""
    member = make_member(quota=1)
    for _ in range(2):
        make_booking(week["mon"], make_member(quota=1).pk)
    make_booking(week["sun"], member.pk)


def test_quota_is_checked_before_capacity(make_class, today, make_member, make_booking):
    """K35 (3c) order: weekly_quota_reached before class_full when both apply."""
    monday = monday_after(today + 7 * D)
    first, full = make_class(monday), make_class(monday + D, max_participants=1)
    member = make_member(quota=1)
    make_booking(first, member.pk)
    make_booking(full, make_member().pk)
    with refused("weekly_quota_reached"):
        make_booking(full, member.pk)


def test_subscription_starting_on_the_class_day(cls, make_user, make_sub, make_booking, today):
    """K16: start_date is inclusive; a subscription that starts on the class day covers it."""
    member = make_user()
    make_sub(today + 7 * D, today + 40 * D, member)
    make_booking(cls, member.pk)
    assert enrolled(cls) == 1
