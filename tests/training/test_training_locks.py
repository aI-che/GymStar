"""Service pre-checks lock the exercise and program rows they check (docs/04 K36 (6), R1):
FOR KEY SHARE, the lock the deferred FK would only take at COMMIT. A concurrent DELETE either
waits for the service (then RESTRICT refuses it, or SET NULL clears the log's program_id) or
comes first (then the service refuses with its code). Never a raw IntegrityError.
At most 2 extra connections."""

import threading
from decimal import Decimal

import pytest
from django.db import DatabaseError, connection, connections

from apps.training.services import (
    _CHECK_LOG,
    _CHECK_PROGRAM,
    ExerciseSlot,
    TrainingError,
    create_program,
    log_workout,
)
from tests.memberships._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

PRECHECK = "SELECT EXISTS (SELECT 1 FROM users u%"
RACE_ROUNDS = 20


def _outcome(fn):
    def run():
        try:
            return fn()
        except TrainingError as exc:
            return exc.code

    return run


def _log(member_id: int, exercise_id: int, program_id: int | None = None) -> int:
    return log_workout(
        member_id=member_id,
        exercise_id=exercise_id,
        sets_completed=3,
        reps_completed=8,
        weight_kg=Decimal("50"),
        program_id=program_id,
    )


def _program(trainer_id: int, member_id: int, exercise_id: int) -> int:
    return create_program(
        trainer_id=trainer_id,
        member_id=member_id,
        program_name="Block",
        goal="Strength",
        exercises=[ExerciseSlot(exercise_id, 1, 1, 3, 10)],
    )


def _delete(table: str, key: str, value: int):
    def run() -> int:
        with connection.cursor() as cur:
            cur.execute(f"DELETE FROM {table} WHERE {key} = %s", [value])  # noqa: S608
            return cur.rowcount

    return run


def _count(sql: str, params: list | None = None) -> int:
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchone()[0]


# --- the service waits for an open DELETE, then refuses with its code ---------------------


def test_log_waits_for_an_exercise_deletion(member, make_exercise):
    exercise = make_exercise()
    results = run_queued(
        "DELETE FROM exercises WHERE exercise_id = %s",
        [exercise],
        [_outcome(lambda: _log(member.pk, exercise))],
        PRECHECK,
    )
    assert results == ["exercise_not_found"]
    assert _count("SELECT count(*) FROM member_workout_logs") == 0


def test_log_waits_for_a_program_deletion(member, make_exercise, make_program):
    exercise, program = make_exercise(), make_program(member.pk)
    results = run_queued(
        "DELETE FROM workout_programs WHERE program_id = %s",
        [program],
        [_outcome(lambda: _log(member.pk, exercise, program))],
        PRECHECK,
    )
    assert results == ["program_not_owned"]
    assert _count("SELECT count(*) FROM member_workout_logs") == 0


def test_create_program_waits_for_an_exercise_deletion(trainer, member, make_exercise):
    exercise = make_exercise()
    results = run_queued(
        "DELETE FROM exercises WHERE exercise_id = %s",
        [exercise],
        [_outcome(lambda: _program(trainer.pk, member.pk, exercise))],
        PRECHECK,
    )
    assert results == ["exercise_not_found"]
    assert _count("SELECT count(*) FROM workout_programs") == 0


# --- the other way round: a DELETE waits while a pre-check is open --------------------------


def test_exercise_deletion_waits_for_the_log_precheck(member, make_exercise):
    exercise = make_exercise()
    results = run_queued(
        _CHECK_LOG,
        [member.pk, exercise, None, None, member.pk, None],
        [_delete("exercises", "exercise_id", exercise)],
        "DELETE FROM exercises%",
    )
    assert results == [1]


def test_program_deletion_waits_for_the_log_precheck(member, make_exercise, make_program):
    exercise, program = make_exercise(), make_program(member.pk)
    results = run_queued(
        _CHECK_LOG,
        [member.pk, exercise, program, program, member.pk, None],
        [_delete("workout_programs", "program_id", program)],
        "DELETE FROM workout_programs%",
    )
    assert results == [1]


def test_exercise_deletion_waits_for_the_program_precheck(trainer, member, make_exercise):
    first, second = make_exercise(), make_exercise()
    results = run_queued(
        _CHECK_PROGRAM,
        [trainer.pk, member.pk, member.pk, [first, second]],
        [_delete("exercises", "exercise_id", second)],
        "DELETE FROM exercises%",
    )
    assert results == [1]


# --- a real race: only success or a TrainingError, no orphan rows ---------------------------


def _race(service, deletion) -> tuple[object, object]:
    barrier = threading.Barrier(2)
    results: list[object] = [None, None]

    def target(i: int, fn) -> None:
        try:
            barrier.wait()
            results[i] = fn()
        except (TrainingError, DatabaseError) as exc:
            results[i] = exc
        finally:
            connections.close_all()

    pair = (service, deletion)
    threads = [threading.Thread(target=target, args=(i, fn)) for i, fn in enumerate(pair)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results[0], results[1]


def _no_orphans() -> bool:
    return (
        _count(
            "SELECT (SELECT count(*) FROM member_workout_logs l WHERE NOT EXISTS"
            " (SELECT 1 FROM exercises e WHERE e.exercise_id = l.exercise_id))"
            " + (SELECT count(*) FROM program_exercises p WHERE NOT EXISTS"
            " (SELECT 1 FROM exercises e WHERE e.exercise_id = p.exercise_id))"
            " + (SELECT count(*) FROM member_workout_logs l WHERE l.program_id IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM workout_programs w WHERE w.program_id = l.program_id))"
        )
        == 0
    )


def _service_ok(result: object, code: str) -> bool:
    return type(result) is int or (isinstance(result, TrainingError) and result.code == code)


def test_log_races_an_exercise_deletion(member, make_exercise):
    for _ in range(RACE_ROUNDS):
        exercise = make_exercise()
        logged, deleted = _race(lambda e=exercise: _log(member.pk, e),
                                _delete("exercises", "exercise_id", exercise))  # fmt: skip
        assert _service_ok(logged, "exercise_not_found"), logged
        # A written log keeps its exercise: RESTRICT refuses the deletion.
        assert (type(logged) is int) == isinstance(deleted, DatabaseError), (logged, deleted)
    assert _no_orphans()


def test_log_races_a_program_deletion(member, make_exercise, make_program):
    exercise = make_exercise()
    for _ in range(RACE_ROUNDS):
        program = make_program(member.pk, slots=0)
        logged, deleted = _race(lambda p=program: _log(member.pk, exercise, p),
                                _delete("workout_programs", "program_id", program))  # fmt: skip
        assert _service_ok(logged, "program_not_owned"), logged
        assert deleted == 1, deleted  # SET NULL: the deletion always goes through
    assert _no_orphans()
    assert _count("SELECT count(*) FROM member_workout_logs WHERE program_id IS NOT NULL") == 0


def test_create_program_races_an_exercise_deletion(trainer, member, make_exercise):
    for _ in range(RACE_ROUNDS):
        exercise = make_exercise()
        created, deleted = _race(lambda e=exercise: _program(trainer.pk, member.pk, e),
                                 _delete("exercises", "exercise_id", exercise))  # fmt: skip
        assert _service_ok(created, "exercise_not_found"), created
        assert (type(created) is int) == isinstance(deleted, DatabaseError), (created, deleted)
    assert _no_orphans()
