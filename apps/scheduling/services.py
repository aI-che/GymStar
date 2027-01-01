"""Class scheduling services (docs/04 K34 (3), (4), (6), (9), (10)).

Each service is one audited_atomic(). PostgreSQL enforces the rules that protect data:
Trigger 5 (room exists, capacity, room Open), the two EXCLUDE constraints (no overlapping
class per room / per trainer) and the CHECKs. Only here, by design: a class may not start
in the past (`in_the_past`; the seed loads past classes) and the trainer must be an active
user with the Trainer role (`trainer_not_allowed`; a documented limit, K34 (10)).

Input contract: ids and max_participants plain ints (bool excluded), class_title/category
str, schedule_date a date (not a datetime), start/end naive times (local wall clock, K15),
weeks an int; else TypeError before any query. Out-of-domain values are refused, still
without a query, with the code the database would give (or a not-found code for ids outside
BIGINT). status, current_enrolled, parent_schedule_id and recurrence_rule are never inputs.

Lock order (K34 (9), (13)): creating takes the room row, then the trainer's users row (both
FOR NO KEY UPDATE), then inserts; one call writes for one room and one trainer. Updating an
existing class takes its row → its room row (FOR SHARE, in Trigger 5). Services that
update several class rows lock them first in schedule_id order (K33 (10)); a service that
holds one class row lock never locks another class row afterwards.
"""

from datetime import date, datetime, time, timedelta
from typing import Any

from django.db import DatabaseError, IntegrityError, connection

from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError, business_error_code


class SchedulingError(BusinessError):
    """A class could not be scheduled or cancelled; `conflict_date` names the taken week."""

    def __init__(self, code: str, message: str, conflict_date: date | None = None) -> None:
        super().__init__(code, message)
        self.conflict_date = conflict_date


SERIES_WEEKS = range(1, 27)  # 1–26 weeks (K34 (10))
DEFAULT_WEEKS = 12
_BIGINT = range(-(2**63), 2**63)
_SMALLINT_MAX = 2**15 - 1
_TITLE_MAX, _CATEGORY_MAX = 100, 30

# K34 (13): queue concurrent creators on the room, then on the trainer, before inserting.
# Conflicting inserts would otherwise wait for each other inside the EXCLUDE check and
# deadlock; this way the second creator is checked after the first one's COMMIT.
_LOCK_ROOM = "SELECT 1 FROM rooms_facilities WHERE room_id = %s FOR NO KEY UPDATE"
_LOCK_TRAINER = (
    "SELECT u.is_active AND r.role_name = 'Trainer', %s::date + %s::time <= fn_local_now()"
    " FROM users u JOIN roles r ON r.role_id = u.role_id WHERE u.user_id = %s"
    " FOR NO KEY UPDATE OF u"
)
_INSERT = (
    "INSERT INTO class_schedules (trainer_id, room_id, class_title, category, schedule_date,"
    " start_time, end_time, max_participants) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
    " RETURNING schedule_id"
)
_INSERT_WEEKLY = (
    "INSERT INTO class_schedules (trainer_id, room_id, parent_schedule_id, class_title,"
    " category, schedule_date, start_time, end_time, max_participants, recurrence_rule)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'WEEKLY') RETURNING schedule_id"
)
_LOCK_CLASS = (
    "SELECT status, schedule_date + start_time <= fn_local_now() FROM class_schedules"
    " WHERE schedule_id = %s FOR NO KEY UPDATE"
)
_CANCEL = "UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s"
_SERIES_OF = (
    "SELECT COALESCE(parent_schedule_id, schedule_id), recurrence_rule FROM class_schedules"
    " WHERE schedule_id = %s"
)
# The row lock is taken in schedule_id order inside the CTE; FOR NO KEY UPDATE re-checks the
# WHERE clause on the latest row version, so a row cancelled meanwhile is skipped.
_CANCEL_SERIES = (
    "WITH due AS MATERIALIZED (SELECT schedule_id FROM class_schedules"
    " WHERE (schedule_id = %s OR parent_schedule_id = %s) AND status = 'Scheduled'"
    " AND schedule_date + start_time > fn_local_now()"
    " ORDER BY schedule_id FOR NO KEY UPDATE)"
    " UPDATE class_schedules c SET status = 'Cancelled' FROM due"
    " WHERE c.schedule_id = due.schedule_id"
)
_COMPLETE = (
    "WITH due AS MATERIALIZED (SELECT schedule_id FROM class_schedules"
    " WHERE status = 'Scheduled' AND schedule_date + end_time <= fn_local_now()"
    " ORDER BY schedule_id FOR NO KEY UPDATE)"
    " UPDATE class_schedules c SET status = 'Completed' FROM due"
    " WHERE c.schedule_id = due.schedule_id"
)
_EXCLUSION_VIOLATION = "23P01"
_DEADLOCK_DETECTED = "40P01"
_CONFLICTS = {
    "class_schedules_room_no_overlap": ("room_conflict", "The room is taken at that time."),
    "class_schedules_trainer_no_overlap": (
        "trainer_conflict",
        "The trainer teaches another class at that time.",
    ),
}
_MESSAGES = {
    "room_not_found": "No such room.",
    "room_capacity_exceeded": "The class does not fit the room.",
    "room_not_open": "The room is not open.",
    "invalid_time_range": "The class must end after it starts.",
    "schedule_busy": "Another change to this room or trainer is in progress; try again.",
}


def _is_int(value: object) -> bool:
    return type(value) is int  # bool is an int subclass: excluded on purpose


def _check_class_input(
    trainer_id, room_id, class_title, category, schedule_date, start_time, end_time,
    max_participants,
) -> None:  # fmt: skip
    if not (_is_int(trainer_id) and _is_int(room_id) and _is_int(max_participants)):
        raise TypeError("trainer_id, room_id and max_participants must be ints")
    if type(class_title) is not str or type(category) is not str:
        raise TypeError("class_title and category must be strs")
    if not isinstance(schedule_date, date) or isinstance(schedule_date, datetime):
        raise TypeError("schedule_date must be a date")
    for value in (start_time, end_time):
        if not isinstance(value, time) or value.tzinfo is not None:
            raise TypeError("start_time and end_time must be naive times (local wall clock)")
    if not class_title.strip() or len(class_title) > _TITLE_MAX:
        raise SchedulingError("invalid_title", "The class needs a title of up to 100 characters.")
    if not category.strip() or len(category) > _CATEGORY_MAX:
        raise SchedulingError("invalid_category", "The class needs a category.")
    if end_time <= start_time:
        raise SchedulingError("invalid_time_range", _MESSAGES["invalid_time_range"])
    if max_participants <= 0:
        raise SchedulingError("invalid_max_participants", "A class needs at least one place.")
    if max_participants > _SMALLINT_MAX:
        raise SchedulingError("room_capacity_exceeded", _MESSAGES["room_capacity_exceeded"])
    if trainer_id not in _BIGINT:
        raise SchedulingError("trainer_not_allowed", "No such active trainer.")
    if room_id not in _BIGINT:
        raise SchedulingError("room_not_found", _MESSAGES["room_not_found"])


def _check_id(schedule_id) -> None:
    if not _is_int(schedule_id):
        raise TypeError("schedule_id must be an int")
    if schedule_id not in _BIGINT:
        raise SchedulingError("not_found", "No such class.")


def _lock_room_and_trainer(cur, room_id: int, trainer_id: int, first_day: date, start) -> None:
    """K34 (13) lock order: the room row, then the trainer's users row (the trainer check
    itself, so a concurrent deactivation is waited for and seen)."""
    cur.execute(_LOCK_ROOM, [room_id])
    if cur.fetchone() is None:
        raise SchedulingError("room_not_found", _MESSAGES["room_not_found"])
    cur.execute(_LOCK_TRAINER, [first_day, start, trainer_id])
    row = cur.fetchone()
    if row is None or not row[0]:
        raise SchedulingError("trainer_not_allowed", "No such active trainer.")
    if row[1]:
        raise SchedulingError("in_the_past", "The class would start in the past.")


def _as_scheduling_error(exc: DatabaseError, day: date | None) -> SchedulingError | None:
    """The business meaning of a refused class INSERT, or None for any other error."""
    code = business_error_code(exc)
    if code is not None:
        return SchedulingError(code, _MESSAGES.get(code, "The class was refused."))
    cause = exc.__cause__
    name = getattr(getattr(cause, "diag", None), "constraint_name", None)
    if (
        isinstance(exc, IntegrityError)
        and getattr(cause, "sqlstate", None) == _EXCLUSION_VIOLATION
        and name in _CONFLICTS
    ):
        conflict, message = _CONFLICTS[name]
        return SchedulingError(conflict, message, conflict_date=day)
    if getattr(cause, "sqlstate", None) == _DEADLOCK_DETECTED:
        # Safety net only (K34 (13)): possible against writers that bypass these services.
        return SchedulingError("schedule_busy", _MESSAGES["schedule_busy"])
    if name == "class_schedules_end_after_start":
        return SchedulingError("invalid_time_range", _MESSAGES["invalid_time_range"])
    return None


def _insert_classes(
    trainer_id: int,
    room_id: int,
    class_title: str,
    category: str,
    days: list[date],
    start_time: time,
    end_time: time,
    max_participants: int,
    weekly: bool,
) -> list[int]:
    """Insert one class per day in one audited scope, in the given (ascending) order."""
    ids: list[int] = []
    day: date | None = None
    try:
        with audited_atomic(), connection.cursor() as cur:
            _lock_room_and_trainer(cur, room_id, trainer_id, days[0], start_time)
            for day in days:
                if weekly:
                    parent = ids[0] if ids else None
                    params = [trainer_id, room_id, parent, class_title, category, day]
                    row: list[Any] = [*params, start_time, end_time, max_participants]
                    cur.execute(_INSERT_WEEKLY, row)  # list[Any]: the stubs' param type omits time
                else:
                    params = [trainer_id, room_id, class_title, category, day]
                    row: list[Any] = [*params, start_time, end_time, max_participants]
                    cur.execute(_INSERT, row)  # list[Any]: the stubs' param type omits time
                ids.append(cur.fetchone()[0])
    except DatabaseError as exc:
        error = _as_scheduling_error(exc, day)
        if error is None:
            raise
        raise error from exc
    return ids


def create_class(
    trainer_id: int,
    room_id: int,
    class_title: str,
    category: str,
    schedule_date: date,
    start_time: time,
    end_time: time,
    max_participants: int,
) -> int:
    """Schedule one class (recurrence NONE); returns its schedule_id."""
    _check_class_input(
        trainer_id, room_id, class_title, category, schedule_date, start_time, end_time,
        max_participants,
    )  # fmt: skip
    [schedule_id] = _insert_classes(
        trainer_id, room_id, class_title, category, [schedule_date], start_time, end_time,
        max_participants, weekly=False,
    )  # fmt: skip
    return schedule_id


def create_weekly_series(
    trainer_id: int,
    room_id: int,
    class_title: str,
    category: str,
    schedule_date: date,
    start_time: time,
    end_time: time,
    max_participants: int,
    weeks: int = DEFAULT_WEEKS,
) -> list[int]:
    """Schedule `weeks` weekly classes from schedule_date, all or nothing (U3); returns the
    ids in date order. The first row is the parent; the others point at it."""
    _check_class_input(
        trainer_id, room_id, class_title, category, schedule_date, start_time, end_time,
        max_participants,
    )  # fmt: skip
    if not _is_int(weeks):
        raise TypeError("weeks must be an int")
    if weeks not in SERIES_WEEKS:
        raise SchedulingError("invalid_weeks", "A series has 1 to 26 weeks.")
    try:
        days = [schedule_date + timedelta(weeks=w) for w in range(weeks)]
    except OverflowError:
        raise SchedulingError("invalid_date", "The series runs past the last date.") from None
    return _insert_classes(
        trainer_id, room_id, class_title, category, days, start_time, end_time,
        max_participants, weekly=True,
    )  # fmt: skip


def cancel_class(schedule_id: int) -> None:
    """Cancel one Scheduled class that has not started (one week of a series too)."""
    _check_id(schedule_id)
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_LOCK_CLASS, [schedule_id])
        row = cur.fetchone()
        if row is None:
            raise SchedulingError("not_found", "No such class.")
        status, started = row
        if status != "Scheduled":
            raise SchedulingError("not_scheduled", "Only a scheduled class can be cancelled.")
        if started:
            raise SchedulingError("already_started", "The class has already started.")
        cur.execute(_CANCEL, [schedule_id])


def cancel_series(schedule_id: int) -> int:
    """Cancel every Scheduled week of the series of `schedule_id` (the parent or any week)
    that starts after now; rows are kept (R3). Returns how many were cancelled."""
    _check_id(schedule_id)
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_SERIES_OF, [schedule_id])
        row = cur.fetchone()
        if row is None:
            raise SchedulingError("not_found", "No such class.")
        series_id, rule = row
        if rule != "WEEKLY":
            raise SchedulingError("not_a_series", "The class is not part of a series.")
        cur.execute(_CANCEL_SERIES, [series_id, series_id])
        return cur.rowcount


def complete_finished_classes() -> int:
    """Scheduled classes that have ended (local time) → Completed (U4); returns the count.
    Bookings are not touched (G-2)."""
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_COMPLETE)
        return cur.rowcount
