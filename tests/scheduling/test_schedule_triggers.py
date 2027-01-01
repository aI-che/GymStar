"""Trigger 5 trg_check_schedule_room_capacity and Trigger 6 trg_check_room_capacity_reduction
(docs/02 §3, docs/04 K34 (1), (2), (8)). Raw SQL on purpose: the triggers are the rule."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import time, timedelta

import pytest
from django.db import DatabaseError, connection

from apps.core.errors import business_error_code
from tests._clock import local_clock
from tests.accounts._db import savepoint

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


@contextmanager
def refused(code: str) -> Iterator[None]:
    """Expect a GM001 refusal with exactly `code` as its message (no values, K32)."""
    with pytest.raises(DatabaseError) as info, savepoint():
        yield
    assert business_error_code(info.value) == code
    assert str(info.value.__cause__.diag.message_primary) == code  # type: ignore[union-attr]
    assert info.value.__cause__.diag.message_detail is None  # type: ignore[union-attr]


def run(sql: str, params: list) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params)


def _update(sid: int, **values) -> None:
    sets = ", ".join(f"{col} = %s" for col in values)
    run(
        f"UPDATE class_schedules SET {sets} WHERE schedule_id = %s",  # noqa: S608
        [*values.values(), sid],
    )


def _room(room_id: int, **values) -> None:
    sets = ", ".join(f"{col} = %s" for col in values)
    run(
        f"UPDATE rooms_facilities SET {sets} WHERE room_id = %s",  # noqa: S608
        [*values.values(), room_id],
    )


def _value(sql: str, params: list):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


# --- Trigger 5: capacity -------------------------------------------------------------


def test_class_up_to_the_room_capacity_is_accepted(make_class, make_room):
    make_class(room_id=make_room(capacity=12), max_participants=12)


def test_class_over_the_room_capacity_is_rejected(make_class, make_room):
    with refused("room_capacity_exceeded"):
        make_class(room_id=make_room(capacity=12), max_participants=13)


def test_raising_max_participants_over_capacity_is_rejected(make_class, make_room):
    sid = make_class(room_id=make_room(capacity=12), max_participants=12)
    with refused("room_capacity_exceeded"):
        _update(sid, max_participants=13)


def test_moving_to_a_smaller_room_is_rejected(make_class, make_room):
    sid = make_class(room_id=make_room(capacity=20), max_participants=15)
    with refused("room_capacity_exceeded"):
        _update(sid, room_id=make_room(capacity=10))


def test_unknown_room_is_room_not_found(make_class, make_room):
    with refused("room_not_found"):
        make_class(room_id=make_room() + 10_000)


# --- Trigger 5: room status (U2) -----------------------------------------------------


@pytest.mark.parametrize("status", ["Maintenance", "Closed"])
def test_no_new_class_in_a_closed_room(make_class, make_room, status):
    with refused("room_not_open"):
        make_class(room_id=make_room(status=status))


@pytest.fixture
def class_in_closed_room(make_class, make_room):
    """A Scheduled class whose room was closed afterwards (U2: allowed, the class stays)."""
    room = make_room()
    sid = make_class(room_id=room)
    _room(room, status="Closed")
    return sid


@pytest.mark.parametrize("status", ["Cancelled", "Completed"])
def test_closing_a_room_leaves_its_classes_and_they_can_end(class_in_closed_room, status):
    _update(class_in_closed_room, status=status)


def test_enrolment_counter_ignores_the_room_status(class_in_closed_room):
    """current_enrolled is not in UPDATE OF: Trigger 2 (card G) never meets Trigger 5."""
    _update(class_in_closed_room, current_enrolled=3)


def test_max_participants_change_checks_capacity_not_status(class_in_closed_room):
    _update(class_in_closed_room, max_participants=5)
    with refused("room_capacity_exceeded"):
        _update(class_in_closed_room, max_participants=21)


@pytest.mark.parametrize("column", ["schedule_date", "start_time", "end_time"])
def test_rescheduling_in_a_closed_room_is_rejected(class_in_closed_room, today, column):
    new = {"schedule_date": today + 9 * D, "start_time": time(9), "end_time": time(11, 30)}
    with refused("room_not_open"):
        _update(class_in_closed_room, **{column: new[column]})


def test_moving_into_a_closed_room_is_rejected(make_class, make_room):
    sid = make_class()
    with refused("room_not_open"):
        _update(sid, room_id=make_room(status="Maintenance"))


def test_reopening_a_cancelled_class_in_a_closed_room_is_rejected(class_in_closed_room):
    _update(class_in_closed_room, status="Cancelled")
    with refused("room_not_open"):
        _update(class_in_closed_room, status="Scheduled")


def test_untracked_columns_do_not_fire_trigger_5(class_in_closed_room):
    _update(class_in_closed_room, class_title="Spin Pro", category="HIIT")


# --- Trigger 6: capacity reduction (U1) ---------------------------------------------


def test_reduction_below_a_future_class_is_rejected(make_class, make_room):
    room = make_room(capacity=20)
    make_class(room_id=room, max_participants=15)
    with refused("room_capacity_below_classes"):
        _room(room, max_capacity=14)
    assert _value("SELECT max_capacity FROM rooms_facilities WHERE room_id = %s", [room]) == 20


def test_reduction_to_the_largest_class_is_accepted(make_class, make_room):
    room = make_room(capacity=20)
    make_class(room_id=room, max_participants=15)
    _room(room, max_capacity=15)


@pytest.mark.parametrize("status", ["Cancelled", "Completed"])
def test_ended_classes_do_not_block_a_reduction(make_class, make_room, status):
    room = make_room(capacity=20)
    sid = make_class(room_id=room, max_participants=15)
    _update(sid, status=status)
    _room(room, max_capacity=5)


def test_past_classes_do_not_block_a_reduction(make_class, make_room, today):
    room = make_room(capacity=20)
    make_class(today - 3 * D, room_id=room, max_participants=15)  # the DB has no date rule
    _room(room, max_capacity=5)


def test_increase_and_other_columns_are_free(make_class, make_room):
    room = make_room(capacity=20)
    make_class(room_id=room, max_participants=20)
    _room(room, max_capacity=30)
    _room(room, status="Maintenance", floor_zone="2F")


def test_other_rooms_classes_do_not_count(make_class, make_room):
    room = make_room(capacity=20)
    make_class(room_id=make_room(capacity=20), max_participants=20)
    _room(room, max_capacity=5)


def test_class_ending_now_no_longer_blocks(make_class, make_room, today):
    """Boundary: `schedule_date + end_time > fn_local_now()` (K34 (1)), local time (K15)."""
    room = make_room(capacity=20)
    day = today + 7 * D
    make_class(day, time(10), time(11), room_id=room, max_participants=15)
    at_end = f"{day.isoformat()} 08:00:00+00"  # 11:00 Europe/Istanbul
    just_before = f"{day.isoformat()} 07:59:59+00"
    with local_clock(just_before), refused("room_capacity_below_classes"):
        _room(room, max_capacity=10)
    with local_clock(at_end):
        _room(room, max_capacity=10)
