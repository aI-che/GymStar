"""PostgreSQL rejects inconsistent classes (docs/02 §1, K34 (5), (7)). Raw SQL on purpose."""

from datetime import time, timedelta

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from tests.accounts._db import rejected

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
ROOM_X = "class_schedules_room_no_overlap"
TRAINER_X = "class_schedules_trainer_no_overlap"


def _status(schedule_id: int, status: str) -> None:
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE class_schedules SET status = %s WHERE schedule_id = %s", [status, schedule_id]
        )


def test_defaults(make_class):
    sid = make_class()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT recurrence_rule, current_enrolled, status, parent_schedule_id"
            " FROM class_schedules WHERE schedule_id = %s",
            [sid],
        )
        assert cur.fetchone() == ("NONE", 0, "Scheduled", None)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"start": time(11), "end": time(11)}, "class_schedules_end_after_start"),
        ({"start": time(11), "end": time(10)}, "class_schedules_end_after_start"),
        ({"recurrence_rule": "DAILY"}, "class_schedules_recurrence_valid"),
        ({"max_participants": 0}, "class_schedules_max_participants_positive"),
        ({"current_enrolled": -1}, "class_schedules_enrolled_in_range"),
        ({"current_enrolled": 11}, "class_schedules_enrolled_in_range"),  # max 10
        ({"status": "Postponed"}, "class_schedules_status_valid"),
    ],
)
def test_checks(make_class, values, constraint):
    start, end = values.pop("start", time(10)), values.pop("end", time(11))
    with rejected(constraint):
        make_class(start=start, end=end, **values)


def test_max_participants_cannot_drop_below_enrolled(make_class):
    sid = make_class(current_enrolled=5)
    with rejected("class_schedules_enrolled_in_range"), connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET max_participants = 4 WHERE schedule_id = %s", [sid])


def test_parent_needs_weekly(make_class):
    parent = make_class(recurrence_rule="WEEKLY")
    make_class(parent_schedule_id=parent, recurrence_rule="WEEKLY", start=time(12), end=time(13))
    with rejected("class_schedules_parent_needs_weekly"):
        make_class(parent_schedule_id=parent, start=time(14), end=time(15))  # NONE


def test_parent_not_self(make_class):
    sid = make_class(recurrence_rule="WEEKLY")
    with rejected("class_schedules_parent_not_self"), connection.cursor() as cur:
        cur.execute(
            "UPDATE class_schedules SET parent_schedule_id = schedule_id WHERE schedule_id = %s",
            [sid],
        )


def test_deleting_the_parent_cascades_to_the_series(make_class, today):
    parent = make_class(recurrence_rule="WEEKLY")
    children = [
        make_class(today + (7 + 7 * w) * D, parent_schedule_id=parent, recurrence_rule="WEEKLY")
        for w in (1, 2)
    ]
    with connection.cursor() as cur:
        cur.execute("DELETE FROM class_schedules WHERE schedule_id = %s", [parent])
        cur.execute("SELECT count(*) FROM class_schedules WHERE schedule_id = ANY(%s)", [children])
        assert cur.fetchone() == (0,)


def test_trainer_and_room_cannot_be_deleted(make_class, trainer, make_room):
    room = make_room()
    make_class(room_id=room)
    with rejected("class_schedules_trainer_id"), connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", [trainer.pk])
    with rejected("class_schedules_room_id"), connection.cursor() as cur:
        cur.execute("DELETE FROM rooms_facilities WHERE room_id = %s", [room])


# --- EXCLUDE ×2 (K34 (7)) ----------------------------------------------------------------


@pytest.fixture
def room(make_room):
    return make_room()


def test_same_room_overlapping_is_rejected(make_class, make_user, room):
    make_class(room_id=room)
    with rejected(ROOM_X):
        make_class(
            start=time(10, 30),
            end=time(11, 30),
            room_id=room,
            trainer_id=make_user(RoleName.TRAINER).pk,
        )


def test_back_to_back_classes_do_not_overlap(make_class, make_user, room):
    make_class(room_id=room)
    make_class(start=time(11), end=time(12), room_id=room)  # same trainer too
    make_class(start=time(9), end=time(10), room_id=room)


def test_same_time_other_day_is_fine(make_class, room, today):
    make_class(room_id=room)
    make_class(today + 8 * D, room_id=room)


def test_cancelled_class_holds_no_slot(make_class, room):
    first = make_class(room_id=room)
    _status(first, "Cancelled")
    make_class(room_id=room)  # the slot is free again


def test_completed_class_still_holds_its_slot(make_class, room):
    first = make_class(room_id=room)
    _status(first, "Completed")
    with rejected(ROOM_X):
        make_class(room_id=room)


def test_same_trainer_in_another_room_is_rejected(make_class, make_room):
    make_class()
    with rejected(TRAINER_X):
        make_class(start=time(10, 59), end=time(12), room_id=make_room())


def test_other_trainer_other_room_is_fine(make_class, make_user, make_room):
    make_class()
    make_class(trainer_id=make_user(RoleName.TRAINER).pk, room_id=make_room())


def test_reactivating_a_cancelled_class_into_a_taken_slot_is_rejected(make_class, room):
    first = make_class(room_id=room)
    _status(first, "Cancelled")
    make_class(room_id=room)
    with rejected(ROOM_X):
        _status(first, "Scheduled")
