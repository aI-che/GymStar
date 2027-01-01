"""Scheduling under concurrency (docs/04 K34 (3), (7), (8), (9), (13)). Each call runs on its
own thread, i.e. its own `default` + `audit_log` sessions: at most 4 extra connections.

K34 (13): two inserts of conflicting classes wait for each other inside the EXCLUDE check
and deadlock; the create services queue them first on the room row, then on the trainer's
users row, so the second one is checked after the first commits."""

import threading
import time as clock
from collections.abc import Callable
from datetime import time, timedelta

import pytest
from django.db import DatabaseError, connection, connections

from apps.accounts.models import RoleName
from apps.core.errors import business_error_code
from apps.scheduling.services import (
    SchedulingError,
    cancel_series,
    create_class,
    create_weekly_series,
)
from tests.audit._audit import plain_atomic
from tests.memberships._concurrency import _waiters, run_queued
from tests.memberships.test_lazy_lock_order import INDEX_SCAN, SEQ_SCAN

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
ROUNDS = range(10)
ROOM_LOCK = "SELECT 1 FROM rooms_facilities WHERE room_id = %s FOR UPDATE"
INSERT = "%INSERT INTO class_schedules%"
# Where a create call may wait: its room lock, its trainer lock, or (unlocked) the INSERT.
CREATE_WAIT = ["%FROM rooms_facilities%", "%FROM users%", INSERT]


def _outcome(fn: Callable[[], object]) -> Callable[[], object]:
    def run() -> object:
        try:
            return fn()
        except SchedulingError as exc:
            return exc.code
        except DatabaseError as exc:
            return business_error_code(exc) or exc

    return run


def _args(trainer_id: int, room_id: int, day) -> dict:
    return {
        "trainer_id": trainer_id,
        "room_id": room_id,
        "class_title": "Spin",
        "category": "Cardio",
        "schedule_date": day,
        "start_time": time(10),
        "end_time": time(11),
        "max_participants": 12,
    }


def _value(sql: str, params=()) -> object:
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


@pytest.mark.parametrize("round_no", ROUNDS)
def test_two_classes_for_one_slot(make_room, make_user, today, round_no):
    room = make_room()
    a, b = (make_user(RoleName.TRAINER).pk for _ in range(2))
    results = run_queued(
        ROOM_LOCK,
        [room],
        [_outcome(lambda t=t: create_class(**_args(t, room, today + 7 * D))) for t in (a, b)],
        CREATE_WAIT,
    )
    assert sum(isinstance(r, int) for r in results) == 1 and "room_conflict" in results
    assert _value("SELECT count(*) FROM class_schedules") == 1


@pytest.mark.parametrize("round_no", ROUNDS)
def test_one_trainer_in_two_rooms_at_once(make_room, trainer, today, round_no):
    rooms = [make_room(), make_room()]
    results = run_queued(
        "SELECT 1 FROM rooms_facilities WHERE room_id = ANY(%s) FOR UPDATE",
        [rooms],
        [_outcome(lambda r=r: create_class(**_args(trainer.pk, r, today + 7 * D))) for r in rooms],
        CREATE_WAIT,
    )
    assert sum(isinstance(r, int) for r in results) == 1 and "trainer_conflict" in results
    assert _value("SELECT count(*) FROM class_schedules") == 1


@pytest.mark.parametrize("round_no", ROUNDS)
def test_two_overlapping_series(make_room, make_user, today, round_no):
    """U3 under a race: one series is written whole, the other not at all; both orders
    meet first in the third week of the earlier series."""
    room = make_room()
    a, b = (make_user(RoleName.TRAINER).pk for _ in range(2))
    day = today + 7 * D

    def series(trainer_id: int, first) -> Callable[[], object]:
        def run() -> object:
            try:
                return create_weekly_series(**_args(trainer_id, room, first), weeks=4)
            except SchedulingError as exc:
                return (exc.code, exc.conflict_date)

        return run

    results = run_queued(ROOM_LOCK, [room], [series(a, day), series(b, day + 14 * D)], CREATE_WAIT)
    won = [r for r in results if isinstance(r, list)]
    assert len(won) == 1 and len(won[0]) == 4, results
    assert [r for r in results if not isinstance(r, list)] == [("room_conflict", day + 14 * D)]
    assert _value("SELECT count(*) FROM class_schedules") == 4


@pytest.mark.parametrize("round_no", ROUNDS)
def test_new_class_waits_for_a_trainer_deactivation(trainer, make_room, today, round_no):
    """K34 (13) 3: the trainer check is a locked read, so an uncommitted deactivation is
    waited for and then seen (a plain read would still see the trainer active)."""
    room = make_room()
    results = run_queued(
        "UPDATE users SET is_active = false WHERE user_id = %s",
        [trainer.pk],
        [_outcome(lambda: create_class(**_args(trainer.pk, room, today + 7 * D)))],
        "%FROM users%",
    )
    assert results == ["trainer_not_allowed"]
    assert _value("SELECT count(*) FROM class_schedules") == 0


def test_deadlock_with_an_outside_writer_is_schedule_busy(trainer, make_room, today):
    """K34 (13) safety net: a raw writer (not a service) holds an uncommitted class of the
    same trainer and then waits for the service's room lock; the service, already waiting
    in its EXCLUDE check, is the deadlock victim and reports schedule_busy, not 40P01."""
    room, other = make_room(), make_room()
    day = today + 7 * D
    result: list[object] = []

    def target() -> None:
        try:
            result.append(_outcome(lambda: create_class(**_args(trainer.pk, room, day)))())
        finally:
            connections.close_all()

    thread = threading.Thread(target=target)
    with plain_atomic(), connection.cursor() as cur:
        cur.execute(
            "INSERT INTO class_schedules (trainer_id, room_id, class_title, category,"
            " schedule_date, start_time, end_time, max_participants)"
            " VALUES (%s, %s, 'Yoga', 'Mind', %s, '10:30', '11:30', 5)",
            [trainer.pk, other, day],
        )
        thread.start()
        deadline = clock.monotonic() + 15
        while _waiters([INSERT]) < 1:
            assert clock.monotonic() < deadline, "the service never waited in its INSERT"
            clock.sleep(0.02)
        cur.execute("SELECT 1 FROM rooms_facilities WHERE room_id = %s FOR UPDATE", [room])
    thread.join(timeout=60)
    assert result == ["schedule_busy"]
    assert _value("SELECT count(*) FROM class_schedules") == 1  # the raw writer's class


@pytest.mark.parametrize("round_no", ROUNDS)
def test_new_class_and_capacity_reduction(make_room, trainer, today, round_no):
    """Trigger 5 reads the room FOR SHARE, Trigger 6 updates it: one of them wins and
    max_participants <= max_capacity holds for every Scheduled class afterwards."""
    room = make_room(capacity=20)

    def reduce() -> object:
        with connection.cursor() as cur:
            cur.execute("UPDATE rooms_facilities SET max_capacity = 8 WHERE room_id = %s", [room])
        return "reduced"

    results = run_queued(
        ROOM_LOCK,
        [room],
        [
            _outcome(lambda: create_class(**_args(trainer.pk, room, today + 7 * D))),
            _outcome(reduce),
        ],
        [*CREATE_WAIT, "%UPDATE rooms_facilities%"],
    )
    assert results in (
        [results[0], "room_capacity_below_classes"],
        ["room_capacity_exceeded", "reduced"],
    ), results
    assert isinstance(results[0], int) or results[1] == "reduced"
    assert (
        _value(
            "SELECT count(*) FROM class_schedules c JOIN rooms_facilities r USING (room_id)"
            " WHERE c.status = 'Scheduled' AND c.max_participants > r.max_capacity"
        )
        == 0
    )


def _move_behind(schedule_id: int) -> None:
    """HOT update (no indexed column): the live tuple goes to a later heap slot."""
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE class_schedules SET class_title = class_title || '.' WHERE schedule_id = %s",
            [schedule_id],
        )


def _series(trainer, make_room, today) -> list[int]:
    ids = create_weekly_series(**_args(trainer.pk, make_room(), today + 7 * D), weeks=2)
    _move_behind(ids[0])
    return ids


def _cancel(schedule_id: int, plan: list[str]) -> Callable[[], object]:
    def run() -> object:
        with connection.cursor() as cur:
            for setting in plan:
                cur.execute(setting)
        return cancel_series(schedule_id)

    return run


def _queue_in_order(lock_id: int, calls: list[Callable[[], object]], pattern: str) -> list:
    """Hold class row `lock_id`; start each call only after the previous ones wait on a
    lock while running a query LIKE `pattern` (or have finished); then release."""
    results: list[object] = [None] * len(calls)

    def target(i: int) -> None:
        try:
            results[i] = calls[i]()
        except BaseException as exc:
            results[i] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=target, args=(i,)) for i in range(len(calls))]
    with plain_atomic(), connection.cursor() as cur:
        cur.execute("SELECT 1 FROM class_schedules WHERE schedule_id = %s FOR UPDATE", [lock_id])
        for i, thread in enumerate(threads):
            thread.start()
            deadline = clock.monotonic() + 15
            while thread.is_alive() and _waiters([pattern]) < i + 1:
                assert clock.monotonic() < deadline, f"call {i} never queued"
                clock.sleep(0.02)
    for thread in threads:
        thread.join(timeout=60)
    return results


def test_setup_really_crosses_the_scan_orders(trainer, make_room, today):
    ids = _series(trainer, make_room, today)
    assert _value("SELECT array_agg(schedule_id ORDER BY ctid) FROM class_schedules") == [
        ids[1],
        ids[0],
    ]


@pytest.mark.parametrize("round_no", ROUNDS)
def test_two_series_cancellations_do_not_deadlock(trainer, make_room, today, round_no):
    """K34 (9): from the parent with a seq scan (heap order: high id first) and from the
    child with an index scan (id order): ordered locking queues them instead of crossing."""
    low, high = _series(trainer, make_room, today)
    results = _queue_in_order(
        high,
        [_cancel(low, SEQ_SCAN), _cancel(high, INDEX_SCAN)],
        "%class_schedules%",
    )
    assert all(isinstance(r, int) for r in results), results
    assert sum(results) == 2  # type: ignore[arg-type]  # each week cancelled exactly once
    assert _value("SELECT count(*) FROM class_schedules WHERE status = 'Cancelled'") == 2


# --- Trigger 5's FOR SHARE protects raw writers too (K34 (8)) --------------------

RAW_INSERT = (
    "INSERT INTO class_schedules (trainer_id, room_id, class_title, category, schedule_date,"
    " start_time, end_time, max_participants) VALUES (%s, %s, 'Spin', 'Cardio', %s, '10:00',"
    " '11:00', %s)"
)
REDUCE = "UPDATE rooms_facilities SET max_capacity = %s WHERE room_id = %s"
TRIGGER_ROUNDS = range(3)


def _raw(sql: str, params: list) -> Callable[[], object]:
    """Run raw SQL (no service, autocommit); return "ok" or the GM001 code."""

    def run() -> object:
        try:
            with connection.cursor() as cur:
                cur.execute(sql, params)
            return "ok"
        except DatabaseError as exc:
            return business_error_code(exc) or exc

    return run


def _capacity(room: int) -> object:
    return _value("SELECT max_capacity FROM rooms_facilities WHERE room_id = %s", [room])


@pytest.mark.parametrize("round_no", TRIGGER_ROUNDS)
def test_reduction_waits_for_an_open_raw_insert(make_room, trainer, today, round_no):
    """(a) The uncommitted class holds its room FOR SHARE: the reduction waits, then sees
    it and is refused."""
    room = make_room(capacity=10)
    results = run_queued(
        RAW_INSERT,
        [trainer.pk, room, today + 7 * D, 10],
        [_raw(REDUCE, [5, room])],
        "%UPDATE rooms_facilities%",
    )
    assert results == ["room_capacity_below_classes"]
    assert _capacity(room) == 10


@pytest.mark.parametrize("round_no", TRIGGER_ROUNDS)
@pytest.mark.parametrize("change", ["grow", "move"])
def test_reduction_waits_for_an_open_class_update(make_room, make_class, today, round_no, change):
    """(b) Raising max_participants, or moving a class into the room, holds the room too."""
    room, big = make_room(capacity=10), make_room(capacity=20)
    if change == "grow":
        sid = make_class(room_id=room, max_participants=5)
        sql, params = (
            "UPDATE class_schedules SET max_participants = 10 WHERE schedule_id = %s",
            [sid],
        )
    else:
        sid = make_class(room_id=big, max_participants=10)
        sql, params = "UPDATE class_schedules SET room_id = %s WHERE schedule_id = %s", [room, sid]
    results = run_queued(sql, params, [_raw(REDUCE, [8, room])], "%UPDATE rooms_facilities%")
    assert results == ["room_capacity_below_classes"]
    assert _capacity(room) == 10


@pytest.mark.parametrize("round_no", TRIGGER_ROUNDS)
def test_raw_insert_waits_for_an_open_reduction(make_room, trainer, today, round_no):
    """(c) The other order: the class waits for the reduction and is then too big."""
    room = make_room(capacity=10)
    results = run_queued(
        REDUCE,
        [5, room],
        [_raw(RAW_INSERT, [trainer.pk, room, today + 7 * D, 10])],
        INSERT,
    )
    assert results == ["room_capacity_exceeded"]
    assert _value("SELECT count(*) FROM class_schedules") == 0
