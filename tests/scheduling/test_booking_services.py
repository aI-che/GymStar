"""Booking services (docs/04 K35 (6); TXN-UC-02; R2): book, cancel, mark attendance."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.core.errors import BusinessError
from apps.scheduling.bookings import BookingError, book_class, cancel_booking, mark_attendance
from tests._clock import local_clock

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
BIG = 2**63


def at_local(day: date, hour: int, minute: int = 0) -> str:
    local = datetime(day.year, day.month, day.day, hour, minute)
    return (local - timedelta(hours=3)).replace(tzinfo=UTC).isoformat()


def _code(fn, *a, **kw) -> str:
    with pytest.raises(BookingError) as info:
        fn(*a, **kw)
    return info.value.code


def _no_query_code(fn, *a, **kw) -> str:
    with CaptureQueriesContext(connection) as queries:
        code = _code(fn, *a, **kw)
    assert queries.captured_queries == []
    return code


def _booking(sid: int, member_id: int) -> tuple | None:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT booking_id, booking_status, checked_in_at FROM class_bookings"
            " WHERE schedule_id = %s AND member_id = %s",
            [sid, member_id],
        )
        return cur.fetchone()


def _enrolled(sid: int) -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT current_enrolled FROM class_schedules WHERE schedule_id = %s", [sid])
        return cur.fetchone()[0]


@pytest.fixture
def cls(make_class):
    return make_class(max_participants=2)


@pytest.fixture
def member(make_member):
    return make_member()


def test_error_type():
    assert issubclass(BookingError, BusinessError)


# --- book_class -------------------------------------------------------------------------


def test_book(cls, member):
    booking_id, rebooked = book_class(member.pk, cls)
    assert rebooked is False
    assert _booking(cls, member.pk) == (booking_id, "Booked", None)
    assert _enrolled(cls) == 1


def test_rebook_a_cancelled_place(cls, member):
    """CON-BR-04: the same row comes back, no second row."""
    first, _ = book_class(member.pk, cls)
    cancel_booking(member.pk, cls)
    assert book_class(member.pk, cls) == (first, True)
    assert _enrolled(cls) == 1


@pytest.mark.parametrize("status", ["Booked", "Attended", "No_Show"])
def test_already_booked(cls, member, status):
    bid, _ = book_class(member.pk, cls)
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE class_bookings SET booking_status = %s WHERE booking_id = %s", [status, bid]
        )
    assert _code(book_class, member.pk, cls) == "already_booked"


def test_trigger_refusals_become_booking_errors(cls, make_member, make_user):
    book_class(make_member().pk, cls)
    book_class(make_member().pk, cls)
    assert _code(book_class, make_member().pk, cls) == "class_full"
    assert _code(book_class, make_user().pk, cls) == "no_active_subscription"
    assert _code(book_class, make_user().pk + 10_000, cls) == "member_not_found"
    assert _code(book_class, make_user().pk, cls + 10_000) == "class_not_found"


@pytest.mark.parametrize(("args", "code"), [((BIG, 1), "member_not_found"),
                                            ((1, -BIG - 1), "class_not_found")])  # fmt: skip
def test_book_ids_outside_bigint(args, code):
    assert _no_query_code(book_class, *args) == code


@pytest.mark.parametrize("args", [(True, 1), (1, "1"), (1.0, 1)])
def test_book_type_errors(args):
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        book_class(*args)
    assert queries.captured_queries == []


# --- cancel_booking (R2) ------------------------------------------------------------------


def test_cancel(cls, member):
    book_class(member.pk, cls)
    cancel_booking(member.pk, cls)
    assert _booking(cls, member.pk)[1] == "Cancelled"  # type: ignore[index]
    assert _enrolled(cls) == 0


@pytest.mark.parametrize("status", [None, "Cancelled", "Attended", "No_Show"])
def test_cancel_needs_a_booked_place(cls, member, status):
    if status is not None:
        bid, _ = book_class(member.pk, cls)
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE class_bookings SET booking_status = %s WHERE booking_id = %s",
                [status, bid],
            )
    assert _code(cancel_booking, member.pk, cls) == "not_booked"


def test_cancel_after_start(cls, member, today):
    book_class(member.pk, cls)
    with local_clock(at_local(today + 7 * D, 10)):
        assert _code(cancel_booking, member.pk, cls) == "cancel_after_start"
    assert _enrolled(cls) == 1


def test_cancel_input_contract():
    assert _no_query_code(cancel_booking, BIG, 1) == "not_booked"
    with pytest.raises(TypeError):
        cancel_booking(1, False)  # type: ignore[arg-type]


# --- mark_attendance ----------------------------------------------------------------------


@pytest.fixture
def started(cls, member, today):
    """cls has a booking and has started (local 10:30 on its day)."""
    book_class(member.pk, cls)
    with local_clock(at_local(today + 7 * D, 10, 30)):
        yield cls


def test_trainer_marks_attended_then_no_show(started, member, trainer):
    mark_attendance(started, member.pk, True, trainer.pk)
    _, status, stamp = _booking(started, member.pk)  # type: ignore[misc]
    assert status == "Attended" and stamp is not None
    mark_attendance(started, member.pk, True, trainer.pk)  # COALESCE keeps the first stamp
    assert _booking(started, member.pk)[2] == stamp  # type: ignore[index]
    mark_attendance(started, member.pk, False, trainer.pk)
    assert _booking(started, member.pk)[1:] == ("No_Show", None)  # type: ignore[index]
    assert _enrolled(started) == 1  # attendance never moves the counter


def test_second_mark_keeps_the_first_check_in_time(cls, member, trainer, today):
    book_class(member.pk, cls)
    day = today + 7 * D
    with local_clock(at_local(day, 10, 5)):
        mark_attendance(cls, member.pk, True, trainer.pk)
        first = _booking(cls, member.pk)[2]  # type: ignore[index]
    with local_clock(at_local(day, 10, 50)):
        mark_attendance(cls, member.pk, True, trainer.pk)
    assert _booking(cls, member.pk)[2] == first  # type: ignore[index]


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER])
def test_owner_and_manager_may_mark(started, member, make_user, role):
    mark_attendance(started, member.pk, True, make_user(role).pk)


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.RECEPTIONIST, RoleName.MEMBER])
def test_others_may_not_mark(started, member, make_user, role):
    assert _code(mark_attendance, started, member.pk, True, make_user(role).pk) == (
        "marker_not_allowed"
    )


def test_inactive_marker(started, member, trainer, make_user):
    for user in (trainer, make_user(RoleName.MANAGER)):
        user.is_active = False
        user.save()
        assert _code(mark_attendance, started, member.pk, True, user.pk) == "marker_not_allowed"


def test_class_not_started(cls, member, trainer):
    book_class(member.pk, cls)
    assert _code(mark_attendance, cls, member.pk, True, trainer.pk) == "class_not_started"


def test_cancelled_class(started, member, trainer):
    with connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s",
                    [started])  # fmt: skip
    assert _code(mark_attendance, started, member.pk, True, trainer.pk) == "class_not_scheduled"


def test_completed_class_can_be_marked(started, member, trainer):
    with connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET status = 'Completed' WHERE schedule_id = %s",
                    [started])  # fmt: skip
    mark_attendance(started, member.pk, False, trainer.pk)


def test_no_live_booking(cls, member, make_member, trainer, today):
    book_class(member.pk, cls)
    cancel_booking(member.pk, cls)  # before the start (R2)
    with local_clock(at_local(today + 7 * D, 10, 30)):
        assert _code(mark_attendance, cls, member.pk, True, trainer.pk) == "not_booked"
        assert _code(mark_attendance, cls, make_member().pk, True, trainer.pk) == "not_booked"


def test_unknown_class(trainer, member):
    assert _code(mark_attendance, 10**12, member.pk, True, trainer.pk) == "class_not_found"


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ((BIG, 1, True, 1), "class_not_found"),
        ((1, BIG, True, 1), "not_booked"),
        ((1, 1, True, -BIG - 1), "marker_not_allowed"),
    ],
)
def test_mark_ids_outside_bigint(args, code):
    assert _no_query_code(mark_attendance, *args) == code


@pytest.mark.parametrize("args", [(1, 1, 1, 1), (1, 1, None, 1), (1, True, True, 1),
                                  (1, 1, True, "1")])  # fmt: skip
def test_mark_type_errors(args):
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        mark_attendance(*args)
    assert queries.captured_queries == []
