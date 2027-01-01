"""Scheduling services (docs/04 K34 (3), (4), (6), (10)): single class, weekly series,
cancelling a class or a series, completing finished classes."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.core.errors import BusinessError
from apps.scheduling.services import (
    SchedulingError,
    cancel_class,
    cancel_series,
    complete_finished_classes,
    create_class,
    create_weekly_series,
)
from tests._clock import local_clock

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
W = timedelta(weeks=1)


def at_local(day: date, hour: int, minute: int = 0, second: int = 0) -> str:
    """The UTC instant of `day hour:minute:second` in Europe/Istanbul (UTC+3, no DST)."""
    local = datetime(day.year, day.month, day.day, hour, minute, second)
    return (local - timedelta(hours=3)).replace(tzinfo=UTC).isoformat()


@pytest.fixture
def room(make_room):
    return make_room(capacity=20)


@pytest.fixture
def day(today):
    return today + 7 * D


@pytest.fixture
def args(trainer, room, day):
    """create_class() arguments for a valid class a week from today, 10:00–11:00."""
    return {
        "trainer_id": trainer.pk,
        "room_id": room,
        "class_title": "Spin",
        "category": "Cardio",
        "schedule_date": day,
        "start_time": time(10),
        "end_time": time(11),
        "max_participants": 12,
    }


def _rows(where: str = "TRUE", params=()) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT schedule_date, recurrence_rule, parent_schedule_id, status"  # noqa: S608
            f" FROM class_schedules WHERE {where} ORDER BY schedule_date, schedule_id",
            params,
        )
        return cur.fetchall()


def _status(sid: int) -> str:
    with connection.cursor() as cur:
        cur.execute("SELECT status FROM class_schedules WHERE schedule_id = %s", [sid])
        return cur.fetchone()[0]


def _code(fn, *a, **kw) -> str:
    with pytest.raises(SchedulingError) as info:
        fn(*a, **kw)
    return info.value.code


def test_error_type():
    assert issubclass(SchedulingError, BusinessError)
    err = SchedulingError("room_conflict", "Taken.", conflict_date=date(2026, 12, 1))
    assert (err.code, err.conflict_date, str(err)) == ("room_conflict", date(2026, 12, 1), "Taken.")
    assert SchedulingError("x", "y").conflict_date is None


# --- create_class --------------------------------------------------------------------


def test_create_class(args, day):
    sid = create_class(**args)
    with connection.cursor() as cur:
        cur.execute(
            "SELECT trainer_id, room_id, class_title, category, schedule_date, start_time,"
            " end_time, max_participants, current_enrolled, recurrence_rule,"
            " parent_schedule_id, status FROM class_schedules WHERE schedule_id = %s",
            [sid],
        )
        assert cur.fetchone() == (
            args["trainer_id"],
            args["room_id"],
            "Spin",
            "Cardio",
            day,
            time(10),
            time(11),
            12,
            0,
            "NONE",
            None,
            "Scheduled",
        )


@pytest.mark.parametrize("role", [RoleName.MEMBER, RoleName.RECEPTIONIST, RoleName.MANAGER])
def test_trainer_must_have_the_trainer_role(args, make_user, role):
    args["trainer_id"] = make_user(role).pk
    assert _code(create_class, **args) == "trainer_not_allowed"
    assert _rows() == []


def test_inactive_or_unknown_trainer(args, trainer):
    trainer.is_active = False
    trainer.save()
    assert _code(create_class, **args) == "trainer_not_allowed"
    args["trainer_id"] = trainer.pk + 10_000
    assert _code(create_class, **args) == "trainer_not_allowed"
    assert _rows() == []


def test_class_in_the_past_is_refused(args, day):
    """K34 (10): start <= fn_local_now() (service rule only; seed inserts past classes)."""
    with local_clock(at_local(day, 10)):
        assert _code(create_class, **args) == "in_the_past"  # starts right now
        args["start_time"], args["end_time"] = time(10, 0, 1), time(11)
        create_class(**args)


@pytest.mark.parametrize(
    ("room_values", "max_participants", "code"),
    [
        ({"capacity": 10}, 11, "room_capacity_exceeded"),
        ({"status": "Closed"}, 5, "room_not_open"),
        ({"status": "Maintenance"}, 5, "room_not_open"),
    ],
)
def test_trigger_5_refusals_become_scheduling_errors(
    args, make_room, room_values, max_participants, code
):
    args.update(room_id=make_room(**room_values), max_participants=max_participants)
    assert _code(create_class, **args) == code
    assert _rows() == []


def test_unknown_room(args):
    args["room_id"] += 10_000
    assert _code(create_class, **args) == "room_not_found"


def test_room_conflict_carries_the_date(args, make_user, day):
    create_class(**args)
    args["trainer_id"] = make_user(RoleName.TRAINER).pk
    with pytest.raises(SchedulingError) as info:
        create_class(**args)
    assert (info.value.code, info.value.conflict_date) == ("room_conflict", day)


def test_trainer_conflict(args, make_room, day):
    create_class(**args)
    args.update(room_id=make_room(), start_time=time(10, 30), end_time=time(11, 30))
    with pytest.raises(SchedulingError) as info:
        create_class(**args)
    assert (info.value.code, info.value.conflict_date) == ("trainer_conflict", day)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"class_title": ""}, "invalid_title"),
        ({"class_title": "   "}, "invalid_title"),
        ({"class_title": "x" * 101}, "invalid_title"),
        ({"category": ""}, "invalid_category"),
        ({"category": "x" * 31}, "invalid_category"),
        ({"start_time": time(11), "end_time": time(11)}, "invalid_time_range"),
        ({"start_time": time(12), "end_time": time(11)}, "invalid_time_range"),
        ({"max_participants": 0}, "invalid_max_participants"),
        ({"max_participants": -5}, "invalid_max_participants"),
        ({"max_participants": 2**15}, "room_capacity_exceeded"),  # beyond any SMALLINT room
        ({"trainer_id": 2**63}, "trainer_not_allowed"),
        ({"room_id": -(2**63) - 1}, "room_not_found"),
    ],
)
def test_out_of_domain_input_is_refused_without_a_query(args, changes, code):
    args.update(changes)
    with CaptureQueriesContext(connection) as queries, pytest.raises(SchedulingError) as info:
        create_class(**args)
    assert info.value.code == code
    assert queries.captured_queries == []


@pytest.mark.parametrize(
    "changes",
    [
        {"trainer_id": True},
        {"trainer_id": "1"},
        {"room_id": 1.0},
        {"class_title": None},
        {"category": 3},
        {"schedule_date": "2026-12-01"},
        {"schedule_date": datetime(2026, 12, 1, 10)},  # a datetime is not a date here
        {"start_time": "10:00"},
        {"end_time": time(11, tzinfo=UTC)},  # wall-clock times only (K15)
        {"start_time": time(10, tzinfo=UTC)},
        {"start_time": time(10, tzinfo=UTC), "end_time": time(11, tzinfo=UTC)},
        {"max_participants": 12.0},
        {"max_participants": False},
    ],
)
def test_wrong_types_raise_type_error_without_a_query(args, changes):
    args.update(changes)
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        create_class(**args)
    assert queries.captured_queries == []


# --- create_weekly_series (R3, U3) ------------------------------------------------------


def test_series_defaults_to_twelve_weeks(args, day):
    ids = create_weekly_series(**args)
    rows = _rows()
    assert len(ids) == 12 and len(rows) == 12
    assert [r[0] for r in rows] == [day + w * W for w in range(12)]
    first = ids[0]
    assert rows[0][1:] == ("WEEKLY", None, "Scheduled")
    assert {r[1:] for r in rows[1:]} == {("WEEKLY", first, "Scheduled")}
    with connection.cursor() as cur:  # ids come back in date order
        cur.execute("SELECT array_agg(schedule_id ORDER BY schedule_date) FROM class_schedules")
        assert cur.fetchone()[0] == ids


@pytest.mark.parametrize("weeks", [1, 26])
def test_series_length_bounds(args, weeks):
    assert len(create_weekly_series(**args, weeks=weeks)) == weeks


@pytest.mark.parametrize("weeks", [0, 27, -1])
def test_series_length_out_of_range(args, weeks):
    with CaptureQueriesContext(connection) as queries, pytest.raises(SchedulingError) as info:
        create_weekly_series(**args, weeks=weeks)
    assert info.value.code == "invalid_weeks"
    assert queries.captured_queries == []


@pytest.mark.parametrize("weeks", [True, 12.0, "12", None])
def test_series_weeks_must_be_an_int(args, weeks):
    with pytest.raises(TypeError):
        create_weekly_series(**args, weeks=weeks)


def test_series_past_the_last_date_is_refused(args):
    args["schedule_date"] = date(9999, 12, 1)
    assert _code(create_weekly_series, **args, weeks=26) == "invalid_date"


@pytest.mark.parametrize("kind", ["room_conflict", "trainer_conflict"])
def test_one_conflicting_week_rejects_the_whole_series(args, make_user, make_room, day, kind):
    blocked = day + 4 * W
    other = dict(args, schedule_date=blocked)
    if kind == "room_conflict":
        other["trainer_id"] = make_user(RoleName.TRAINER).pk
    else:
        other["room_id"] = make_room()
    create_class(**other)
    with pytest.raises(SchedulingError) as info:
        create_weekly_series(**args, weeks=8)
    assert (info.value.code, info.value.conflict_date) == (kind, blocked)
    assert len(_rows()) == 1  # only the blocking class: no partial series


def test_series_in_the_past_is_refused(args, day):
    with local_clock(at_local(day, 10, 30)):
        assert _code(create_weekly_series, **args) == "in_the_past"
    assert _rows() == []


# --- cancel_class ----------------------------------------------------------------------


def test_cancel_class(args):
    sid = create_class(**args)
    cancel_class(sid)
    assert _status(sid) == "Cancelled"


@pytest.mark.parametrize("status", ["Cancelled", "Completed"])
def test_only_a_scheduled_class_can_be_cancelled(args, status):
    sid = create_class(**args)
    with connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET status = %s WHERE schedule_id = %s", [status, sid])
    assert _code(cancel_class, sid) == "not_scheduled"


def test_started_class_cannot_be_cancelled(args, day):
    sid = create_class(**args)
    with local_clock(at_local(day, 10)):
        assert _code(cancel_class, sid) == "already_started"
    assert _status(sid) == "Scheduled"


def test_cancel_unknown_class(args):
    sid = create_class(**args)
    assert _code(cancel_class, sid + 10_000) == "not_found"
    for bad in (2**63, -(2**63) - 1):
        with CaptureQueriesContext(connection) as queries:
            assert _code(cancel_class, bad) == "not_found"
        assert queries.captured_queries == []
    with pytest.raises(TypeError):
        cancel_class(True)  # type: ignore[arg-type]


def test_cancelling_one_week_leaves_the_rest_of_the_series(args):
    ids = create_weekly_series(**args, weeks=3)
    cancel_class(ids[0])  # the parent
    cancel_class(ids[2])
    assert [_status(i) for i in ids] == ["Cancelled", "Scheduled", "Cancelled"]


# --- cancel_series (R3) ----------------------------------------------------------------


@pytest.mark.parametrize("via", [0, 3])  # from the parent, from a child
def test_cancel_series(args, via):
    ids = create_weekly_series(**args, weeks=5)
    assert cancel_series(ids[via]) == 5
    assert {_status(i) for i in ids} == {"Cancelled"}
    assert len(_rows()) == 5  # nothing deleted


def test_cancel_series_only_touches_future_scheduled_rows(args, day):
    ids = create_weekly_series(**args, weeks=6)
    cancel_class(ids[4])  # already cancelled: not counted again
    with local_clock(at_local(day + 2 * W, 10)):  # week 2 starts right now
        assert cancel_series(ids[1]) == 2  # weeks 3 and 5
    assert [_status(i) for i in ids] == [
        "Scheduled",
        "Scheduled",
        "Scheduled",
        "Cancelled",
        "Cancelled",
        "Cancelled",
    ]


def test_cancel_series_of_a_single_class(args):
    sid = create_class(**args)
    assert _code(cancel_series, sid) == "not_a_series"
    assert _status(sid) == "Scheduled"


def test_cancel_unknown_series(args):
    ids = create_weekly_series(**args, weeks=2)
    assert _code(cancel_series, ids[-1] + 10_000) == "not_found"
    with CaptureQueriesContext(connection) as queries:
        assert _code(cancel_series, 2**63) == "not_found"
    assert queries.captured_queries == []


def test_cancel_series_twice_counts_zero(args):
    ids = create_weekly_series(**args, weeks=3)
    assert cancel_series(ids[0]) == 3
    assert cancel_series(ids[0]) == 0


# --- complete_finished_classes (U4) -------------------------------------------------------


def test_finished_scheduled_classes_become_completed(args, make_room, day):
    ended = create_class(**args)  # 10:00–11:00
    later = create_class(**{**args, "start_time": time(11), "end_time": time(12)})
    cancelled = create_class(
        **{**args, "room_id": make_room(), "start_time": time(8), "end_time": time(9)}
    )
    cancel_class(cancelled)
    with local_clock(at_local(day, 11)):  # the first ends exactly now
        assert complete_finished_classes() == 1
        assert complete_finished_classes() == 0  # idempotent
    assert [_status(s) for s in (ended, later, cancelled)] == [
        "Completed",
        "Scheduled",
        "Cancelled",
    ]


def test_class_ending_a_second_later_stays_scheduled(args, day):
    sid = create_class(**args)
    with local_clock(at_local(day, 10, 59, 59)):
        assert complete_finished_classes() == 0
    assert _status(sid) == "Scheduled"
