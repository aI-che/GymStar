"""PostgreSQL rejects inconsistent training data (docs/02 §1, K36 (1)). Raw SQL on purpose."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection

from tests.accounts._db import rejected

from .conftest import insert

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def _one(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def _run(sql: str, params=()) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params)


def test_exercise_defaults_and_unique_name(make_exercise):
    make_exercise(exercise_name="Bench Press")
    with rejected("exercise_name"):
        make_exercise(exercise_name="Bench Press")


@pytest.mark.parametrize("level", ["Beginner", "Intermediate", "Expert", None])
def test_difficulty_levels(make_exercise, level):
    make_exercise(difficulty_level=level)


def test_unknown_difficulty_level(make_exercise):
    with rejected("exercises_difficulty_valid"):
        make_exercise(difficulty_level="Pro")


def test_program_defaults(trainer, member):
    pid = insert(
        "workout_programs",
        trainer_id=trainer.pk,
        member_id=member.pk,
        program_name="Plan",
        goal="Mobility",
    )
    assert _one("SELECT is_template FROM workout_programs WHERE program_id = %s", [pid]) == (False,)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"goal": "Cardio"}, "workout_programs_goal_valid"),
        ({"is_template": True}, "workout_programs_template_iff_no_member"),  # has a member
        ({"member_id": None}, "workout_programs_template_iff_no_member"),  # is_template false
        ({"end_offset": 0}, "workout_programs_end_after_start"),
        ({"end_offset": -1}, "workout_programs_end_after_start"),
    ],
)
def test_program_checks(trainer, member, today, values, constraint):
    row = {
        "trainer_id": trainer.pk,
        "member_id": member.pk,
        "program_name": "Plan",
        "goal": "Strength",
        "is_template": False,
        "start_date": today,
    }
    offset = values.pop("end_offset", None)
    if offset is not None:
        row["end_date"] = today + offset * D
    row.update(values)
    with rejected(constraint):
        insert("workout_programs", **row)


def test_open_ended_program_and_template_without_dates(make_program, member, today):
    make_program(member.pk, start_date=today, end_date=None)
    make_program(start_date=None, end_date=None)  # a template


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"day_of_week": 0}, "program_exercises_day_of_week_range"),
        ({"day_of_week": 8}, "program_exercises_day_of_week_range"),
        ({"order_index": 0}, "program_exercises_order_index_positive"),
        ({"target_sets": 0}, "program_exercises_target_sets_positive"),
        ({"target_reps": 0}, "program_exercises_target_reps_positive"),
        ({"target_rpe": Decimal("0.9")}, "program_exercises_target_rpe_range"),
        ({"target_rpe": Decimal("10.1")}, "program_exercises_target_rpe_range"),
        ({"rest_seconds": -1}, "program_exercises_rest_seconds_non_negative"),
    ],
)
def test_program_exercise_checks(make_program, make_exercise, values, constraint):
    row = {
        "program_id": make_program(slots=0),
        "exercise_id": make_exercise(),
        "day_of_week": 2,
        "order_index": 1,
        "target_sets": 3,
        "target_reps": 10,
    } | values
    with rejected(constraint):
        insert("program_exercises", **row)


@pytest.mark.parametrize(
    ("day", "rpe", "rest"), [(1, Decimal("1.0"), 0), (7, Decimal("10.0"), None)]
)
def test_program_exercise_bounds(make_program, make_exercise, day, rpe, rest):
    insert(
        "program_exercises",
        program_id=make_program(slots=0),
        exercise_id=make_exercise(),
        day_of_week=day,
        order_index=1,
        target_sets=1,
        target_reps=1,
        target_rpe=rpe,
        rest_seconds=rest,
    )


def test_one_exercise_per_slot(make_program, make_exercise):
    program = make_program(slots=1)  # day 1, order 1
    with rejected("program_exercises"):
        insert(
            "program_exercises",
            program_id=program,
            exercise_id=make_exercise(),
            day_of_week=1,
            order_index=1,
            target_sets=3,
            target_reps=10,
        )


def test_log_defaults_to_the_local_day(make_log, today):
    lid = make_log()
    assert _one(
        "SELECT performed_date, program_id, trainer_feedback FROM member_workout_logs"
        " WHERE log_id = %s",
        [lid],
    ) == (today, None, None)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"sets_completed": 0}, "workout_logs_sets_positive"),
        ({"reps_completed": 0}, "workout_logs_reps_positive"),
        ({"weight_kg": Decimal("-0.01")}, "workout_logs_weight_non_negative"),
        ({"rpe": Decimal("0.5")}, "workout_logs_rpe_range"),
        ({"rpe": Decimal("10.5")}, "workout_logs_rpe_range"),
    ],
)
def test_log_checks(make_log, values, constraint):
    with rejected(constraint):
        make_log(**values)


def test_bodyweight_log_is_allowed(make_log):
    make_log(weight_kg=Decimal("0"), rpe=Decimal("10.0"))


# --- FK actions (docs/02 §3, K36 (1)) ----------------------------------------------------


def test_deleting_a_program_cascades_to_its_exercises_and_unlinks_logs(
    make_program, make_log, member
):
    program = make_program(member.pk, slots=3)
    log = make_log(program_id=program)
    _run("DELETE FROM workout_programs WHERE program_id = %s", [program])
    assert _one("SELECT count(*) FROM program_exercises WHERE program_id = %s", [program]) == (0,)
    assert _one("SELECT program_id FROM member_workout_logs WHERE log_id = %s", [log]) == (None,)


def test_member_with_programs_only_takes_them_along(make_program, member):
    make_program(member.pk)
    _run("DELETE FROM users WHERE user_id = %s", [member.pk])
    assert _one("SELECT count(*) FROM workout_programs WHERE member_id = %s", [member.pk]) == (0,)


def test_member_with_logs_cannot_be_deleted(make_log, member):
    """K36 (1): a workout log is history (K9), RESTRICT, not CASCADE."""
    make_log()
    with rejected("member_workout_logs_member_id"):
        _run("DELETE FROM users WHERE user_id = %s", [member.pk])


def test_trainer_and_used_exercise_cannot_be_deleted(
    make_program, make_log, make_exercise, trainer
):
    make_program()
    with rejected("workout_programs_trainer_id"):
        _run("DELETE FROM users WHERE user_id = %s", [trainer.pk])
    planned, logged = make_exercise(), make_exercise()
    insert(
        "program_exercises",
        program_id=make_program(slots=0),
        exercise_id=planned,
        day_of_week=1,
        order_index=1,
        target_sets=3,
        target_reps=10,
    )
    make_log(exercise_id=logged)
    with rejected("program_exercises_exercise_id"):
        _run("DELETE FROM exercises WHERE exercise_id = %s", [planned])
    with rejected("member_workout_logs_exercise_id"):
        _run("DELETE FROM exercises WHERE exercise_id = %s", [logged])
