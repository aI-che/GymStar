"""Training services (docs/04 K36 (4), H-1): clone a template, create a program, log a set."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.core.errors import BusinessError
from apps.training.services import (
    MAX_PROGRAM_EXERCISES,
    ExerciseSlot,
    TrainingError,
    clone_workout_program,
    create_program,
    log_workout,
)
from tests._clock import local_clock

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
BIG = 2**63


def _code(fn, *a, **kw) -> str:
    with pytest.raises(TrainingError) as info:
        fn(*a, **kw)
    return info.value.code


def _no_query_code(fn, *a, **kw) -> str:
    with CaptureQueriesContext(connection) as queries:
        code = _code(fn, *a, **kw)
    assert queries.captured_queries == []
    return code


def _count(table: str) -> int:
    with connection.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
        return cur.fetchone()[0]


def test_error_type():
    assert issubclass(TrainingError, BusinessError)
    assert MAX_PROGRAM_EXERCISES == 200


# --- clone_workout_program (SP 2) ---------------------------------------------------------


@pytest.fixture
def template(make_program):
    return make_program(slots=2, trainer_notes="Template note")


def test_clone(template, trainer, member, today):
    new = clone_workout_program(trainer.pk, member.pk, template, today, "Mine")
    with connection.cursor() as cur:
        cur.execute(
            "SELECT member_id, is_template, start_date, trainer_notes,"
            " (SELECT count(*) FROM program_exercises p WHERE p.program_id = w.program_id)"
            " FROM workout_programs w WHERE program_id = %s",
            [new],
        )
        assert cur.fetchone() == (member.pk, False, today, "Mine", 2)


def test_clone_keeps_the_template_note_by_default(template, trainer, member, today):
    new = clone_workout_program(trainer.pk, member.pk, template, today)
    with connection.cursor() as cur:
        cur.execute("SELECT trainer_notes FROM workout_programs WHERE program_id = %s", [new])
        assert cur.fetchone() == ("Template note",)


def test_clone_refusals_become_training_errors(template, make_program, trainer, member, today):
    assert _code(clone_workout_program, trainer.pk, member.pk, template + 10_000, today) == (
        "template_not_found"
    )
    assert _code(clone_workout_program, trainer.pk, member.pk, make_program(member.pk), today) == (
        "not_a_template"
    )
    assert _code(clone_workout_program, member.pk, member.pk, template, today) == (
        "trainer_not_allowed"
    )
    assert _code(clone_workout_program, trainer.pk, trainer.pk, template, today) == (
        "member_not_eligible"
    )


@pytest.mark.parametrize(
    ("position", "code"),
    [(0, "trainer_not_allowed"), (1, "member_not_eligible"), (2, "template_not_found")],
)
@pytest.mark.parametrize("value", [BIG, -BIG - 1])
def test_clone_ids_outside_bigint(trainer, member, today, position, code, value):
    ids = [trainer.pk, member.pk, 1]
    ids[position] = value
    assert _no_query_code(clone_workout_program, *ids, today) == code


@pytest.mark.parametrize(
    "args",
    [
        (True, 1, 1, date(2026, 12, 1)),
        (1, "1", 1, date(2026, 12, 1)),
        (1, 1, 1.0, date(2026, 12, 1)),
        (1, 1, 1, "2026-12-01"),
        (1, 1, 1, datetime(2026, 12, 1)),
        (1, 1, 1, date(2026, 12, 1), 5),
    ],
)
def test_clone_type_errors(args):
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        clone_workout_program(*args)
    assert queries.captured_queries == []


# --- create_program (H-1) -----------------------------------------------------------------


@pytest.fixture
def slots(make_exercise):
    a, b = make_exercise(), make_exercise()
    return [
        ExerciseSlot(
            exercise_id=a,
            day_of_week=1,
            order_index=1,
            target_sets=4,
            target_reps=6,
            target_rpe=Decimal("8.5"),
            rest_seconds=120,
        ),  # fmt: skip
        ExerciseSlot(exercise_id=b, day_of_week=1, order_index=2, target_sets=3, target_reps=12),
        ExerciseSlot(exercise_id=a, day_of_week=4, order_index=1, target_sets=5, target_reps=5),
    ]


@pytest.fixture
def program_args(trainer, member, slots, today):
    return {
        "trainer_id": trainer.pk,
        "member_id": member.pk,
        "program_name": "Strength block",
        "goal": "Strength",
        "exercises": slots,
        "start_date": today,
        "end_date": today + 28 * D,
        "trainer_notes": "Keep a log.",
    }


def _program_rows(pid: int) -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT trainer_id, member_id, program_name, goal, is_template, start_date,"
            " end_date, trainer_notes FROM workout_programs WHERE program_id = %s",
            [pid],
        )
        header = cur.fetchone()
        cur.execute(
            "SELECT exercise_id, day_of_week, order_index, target_sets, target_reps,"
            " target_rpe, rest_seconds FROM program_exercises WHERE program_id = %s"
            " ORDER BY day_of_week, order_index",
            [pid],
        )
        return header, cur.fetchall()


def test_create_member_program(program_args, slots, trainer, member, today):
    pid = create_program(**program_args)
    header, rows = _program_rows(pid)
    assert header == (
        trainer.pk, member.pk, "Strength block", "Strength", False, today, today + 28 * D,
        "Keep a log.",
    )  # fmt: skip
    assert rows == [
        (slots[0].exercise_id, 1, 1, 4, 6, Decimal("8.5"), 120),
        (slots[1].exercise_id, 1, 2, 3, 12, None, None),
        (slots[2].exercise_id, 4, 1, 5, 5, None, None),
    ]


def test_create_template(program_args):
    """member_id None = template; is_template is derived, never an input."""
    program_args.update(member_id=None, start_date=None, end_date=None)
    header, rows = _program_rows(create_program(**program_args))
    assert header[1] is None and header[4] is True and len(rows) == 3


def test_minimal_program(trainer, slots):
    pid = create_program(trainer_id=trainer.pk, program_name="T", goal="Mobility",
                         exercises=slots[:1])  # fmt: skip
    header, rows = _program_rows(pid)
    assert header[4:] == (True, None, None, None) and len(rows) == 1


def test_inactive_or_wrong_role_trainer(program_args, trainer, make_user):
    program_args["trainer_id"] = make_user(RoleName.MANAGER).pk
    assert _code(create_program, **program_args) == "trainer_not_allowed"
    trainer.is_active = False
    trainer.save()
    program_args["trainer_id"] = trainer.pk
    assert _code(create_program, **program_args) == "trainer_not_allowed"
    assert _count("workout_programs") == 0


def test_member_must_be_an_active_member(program_args, make_user, member):
    program_args["member_id"] = make_user(RoleName.TRAINER).pk
    assert _code(create_program, **program_args) == "member_not_eligible"
    member.is_active = False
    member.save()
    program_args["member_id"] = member.pk
    assert _code(create_program, **program_args) == "member_not_eligible"


def test_unknown_exercise_writes_nothing(program_args, slots):
    program_args["exercises"] = [*slots, ExerciseSlot(slots[0].exercise_id + 10_000, 2, 1, 3, 10)]
    assert _code(create_program, **program_args) == "exercise_not_found"
    assert _count("workout_programs") == 0 and _count("program_exercises") == 0


def _slot(**changes) -> ExerciseSlot:
    base = {"exercise_id": 1, "day_of_week": 1, "order_index": 1, "target_sets": 3,
            "target_reps": 10}  # fmt: skip
    return ExerciseSlot(**(base | changes))


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"program_name": ""}, "invalid_program_name"),
        ({"program_name": "  "}, "invalid_program_name"),
        ({"program_name": "x" * 101}, "invalid_program_name"),
        ({"goal": "Cardio"}, "invalid_goal"),
        ({"exercises": []}, "no_exercises"),
        ({"exercises": [_slot(order_index=n) for n in range(1, 202)]}, "too_many_exercises"),
        ({"exercises": [_slot(), _slot(exercise_id=2)]}, "duplicate_slot"),
        ({"exercises": [_slot(day_of_week=0)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(day_of_week=8)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(order_index=0)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(order_index=2**15)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(target_sets=0)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(target_reps=-1)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(target_rpe=Decimal("0.5"))]}, "invalid_exercise_values"),
        ({"exercises": [_slot(target_rpe=Decimal("10.5"))]}, "invalid_exercise_values"),
        ({"exercises": [_slot(target_rpe=Decimal("7.25"))]}, "invalid_exercise_values"),
        ({"exercises": [_slot(target_rpe=Decimal("NaN"))]}, "invalid_exercise_values"),
        ({"exercises": [_slot(rest_seconds=-1)]}, "invalid_exercise_values"),
        ({"exercises": [_slot(exercise_id=BIG)]}, "exercise_not_found"),
        ({"end_date": date(2026, 1, 1), "start_date": date(2026, 1, 1)}, "invalid_date_range"),
        ({"end_date": date(2026, 1, 1), "start_date": date(2026, 1, 2)}, "invalid_date_range"),
        ({"end_date": date(2026, 1, 1), "start_date": None}, "invalid_date_range"),
        ({"trainer_id": BIG}, "trainer_not_allowed"),
        ({"member_id": -BIG - 1}, "member_not_eligible"),
    ],
)
def test_create_program_refusals_without_a_query(program_args, changes, code):
    program_args.update(changes)
    assert _no_query_code(create_program, **program_args) == code


def test_two_hundred_exercises_are_allowed(program_args, slots):
    eid = slots[0].exercise_id
    program_args["exercises"] = [
        _slot(exercise_id=eid, day_of_week=1 + n % 7, order_index=1 + n // 7) for n in range(200)
    ]
    assert len(_program_rows(create_program(**program_args))[1]) == 200


@pytest.mark.parametrize(
    "changes",
    [
        {"trainer_id": True},
        {"member_id": "1"},
        {"program_name": None},
        {"goal": 1},
        {"exercises": None},
        {"exercises": ({"exercise_id": 1},)},
        {"exercises": [_slot(exercise_id=True)]},
        {"exercises": [_slot(target_rpe=7.5)]},  # float: TypeError (Decimal or int only)
        {"exercises": [_slot(rest_seconds="90")]},
        {"start_date": datetime(2026, 1, 1)},
        {"end_date": "2026-02-01"},
        {"trainer_notes": 5},
    ],
)
def test_create_program_type_errors(program_args, changes):
    program_args.update(changes)
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        create_program(**program_args)
    assert queries.captured_queries == []


def test_create_program_is_keyword_only(program_args):
    with pytest.raises(TypeError):
        create_program(*program_args.values())  # type: ignore[misc]


# --- log_workout ------------------------------------------------------------------------


@pytest.fixture
def exercise(make_exercise):
    return make_exercise()


def _log(lid: int) -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT member_id, exercise_id, program_id, performed_date, sets_completed,"
            " reps_completed, weight_kg, rpe, member_comment, trainer_feedback"
            " FROM member_workout_logs WHERE log_id = %s",
            [lid],
        )
        return cur.fetchone()


def test_log_today_by_default(member, exercise, today):
    lid = log_workout(member_id=member.pk, exercise_id=exercise, sets_completed=1,
                      reps_completed=8, weight_kg=Decimal("105.0"))  # fmt: skip
    assert _log(lid) == (
        member.pk, exercise, None, today, 1, 8, Decimal("105.00"), None, None, None,
    )  # fmt: skip


def test_log_with_everything(member, exercise, make_program, today):
    program = make_program(member.pk)
    lid = log_workout(member_id=member.pk, exercise_id=exercise, sets_completed=3,
                      reps_completed=10, weight_kg=60, rpe=Decimal("8.5"), program_id=program,
                      performed_date=today - 2 * D, member_comment="Felt good")  # fmt: skip
    assert _log(lid) == (
        member.pk, exercise, program, today - 2 * D, 3, 10, Decimal("60.00"), Decimal("8.5"),
        "Felt good", None,
    )  # fmt: skip


def _log_args(member, exercise, **changes) -> dict:
    return {"member_id": member.pk, "exercise_id": exercise, "sets_completed": 3,
            "reps_completed": 8, "weight_kg": Decimal("50")} | changes  # fmt: skip


def test_log_member_must_be_an_active_member(member, exercise, trainer):
    assert _code(log_workout, **_log_args(trainer, exercise)) == "member_not_eligible"
    member.is_active = False
    member.save()
    assert _code(log_workout, **_log_args(member, exercise)) == "member_not_eligible"
    assert _count("member_workout_logs") == 0


def test_log_unknown_exercise(member, exercise):
    assert _code(log_workout, **_log_args(member, exercise + 10_000)) == "exercise_not_found"


def test_log_program_must_be_the_members_own(member, exercise, make_program, make_user):
    others = make_program(make_user().pk)
    template = make_program()
    for program in (others, template, others + 10_000):
        args = _log_args(member, exercise, program_id=program)
        assert _code(log_workout, **args) == "program_not_owned"
    assert _count("member_workout_logs") == 0


def test_log_in_the_future(member, exercise, today):
    args = _log_args(member, exercise, performed_date=today + D)
    assert _code(log_workout, **args) == "date_in_future"
    log_workout(**_log_args(member, exercise, performed_date=today))


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"sets_completed": 0}, "invalid_values"),
        ({"sets_completed": 2**15}, "invalid_values"),
        ({"reps_completed": -1}, "invalid_values"),
        ({"weight_kg": Decimal("-0.5")}, "invalid_values"),
        ({"weight_kg": Decimal("10000")}, "invalid_values"),
        ({"weight_kg": Decimal("10.005")}, "invalid_values"),
        ({"weight_kg": Decimal("Infinity")}, "invalid_values"),
        ({"rpe": Decimal("0.9")}, "invalid_values"),
        ({"rpe": Decimal("10.1")}, "invalid_values"),
        ({"rpe": Decimal("8.25")}, "invalid_values"),
        ({"member_id": BIG}, "member_not_eligible"),
        ({"exercise_id": -BIG - 1}, "exercise_not_found"),
        ({"program_id": BIG}, "program_not_owned"),
    ],
)
def test_log_refusals_without_a_query(member, exercise, changes, code):
    assert _no_query_code(log_workout, **_log_args(member, exercise, **changes)) == code


@pytest.mark.parametrize(
    "changes",
    [
        {"member_id": True},
        {"exercise_id": "1"},
        {"sets_completed": 3.0},
        {"weight_kg": 50.5},  # float: TypeError (K36 (4))
        {"rpe": 8.0},
        {"weight_kg": "50"},
        {"program_id": False},
        {"performed_date": datetime(2026, 1, 1)},
        {"member_comment": 3},
    ],
)
def test_log_type_errors(member, exercise, changes):
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        log_workout(**_log_args(member, exercise, **changes))
    assert queries.captured_queries == []


def test_trainer_feedback_is_not_an_input(member, exercise):
    with pytest.raises(TypeError):
        log_workout(**_log_args(member, exercise, trainer_feedback="x"))


# --- refusal orders (docs/04 K36 (6)) -------------------------------------------------------


def _first_codes(fn, args: dict, fixes: list[dict]) -> list[str]:
    """Codes while everything is wrong, then after each fix in turn (the last fix succeeds)."""
    codes = []
    for fix in fixes:
        codes.append(_code(fn, **args))
        args.update(fix)
    fn(**args)
    return codes


def test_create_program_refusal_order(program_args, trainer, member, make_user, slots):
    """trainer → member → exercise, in the pre-check query."""
    program_args.update(
        trainer_id=make_user(RoleName.MANAGER).pk,
        member_id=make_user(RoleName.TRAINER).pk,
        exercises=[*slots, ExerciseSlot(slots[0].exercise_id + 10_000, 2, 1, 3, 10)],
    )
    fixes = [{"trainer_id": trainer.pk}, {"member_id": member.pk}, {"exercises": slots}]
    assert _first_codes(create_program, program_args, fixes) == [
        "trainer_not_allowed", "member_not_eligible", "exercise_not_found",
    ]  # fmt: skip


def test_create_program_refusal_order_without_a_query(program_args, trainer, member, slots):
    """The same order for ids outside BIGINT (no query)."""
    program_args.update(trainer_id=BIG, member_id=BIG, exercises=[_slot(exercise_id=BIG)])
    codes = []
    for fix in ({"trainer_id": trainer.pk}, {"member_id": member.pk}, {"exercises": slots}):
        codes.append(_no_query_code(create_program, **program_args))
        program_args.update(fix)
    assert codes == ["trainer_not_allowed", "member_not_eligible", "exercise_not_found"]


def test_log_refusal_order(member, exercise, trainer, make_program, make_user, today):
    """member → exercise → program → date, in the pre-check query."""
    args = _log_args(trainer, exercise + 10_000, program_id=make_program(make_user().pk),
                     performed_date=today + D)  # fmt: skip
    fixes = [{"member_id": member.pk}, {"exercise_id": exercise},
             {"program_id": make_program(member.pk)}, {"performed_date": today}]  # fmt: skip
    assert _first_codes(log_workout, args, fixes) == [
        "member_not_eligible", "exercise_not_found", "program_not_owned", "date_in_future",
    ]  # fmt: skip


def test_log_refusal_order_without_a_query(member, exercise):
    args = _log_args(member, exercise, member_id=BIG, exercise_id=BIG, program_id=BIG)
    codes = []
    for fix in ({"member_id": member.pk}, {"exercise_id": exercise}, {"program_id": None}):
        codes.append(_no_query_code(log_workout, **args))
        args.update(fix)
    assert codes == ["member_not_eligible", "exercise_not_found", "program_not_owned"]


def test_clone_refusal_order_without_a_query(template, trainer, member, today):
    """SP 2's order (template → trainer → member) also for ids outside BIGINT."""
    ids = {"template_id": BIG, "trainer_id": -BIG - 1, "member_id": BIG}
    codes = []
    for fix in ({"template_id": template}, {"trainer_id": trainer.pk}, {"member_id": member.pk}):
        codes.append(_no_query_code(clone_workout_program, start_date=today, **ids))
        ids.update(fix)
    assert codes == ["template_not_found", "trainer_not_allowed", "member_not_eligible"]


# --- accepted bounds and the local date (K15) ------------------------------------------------


def test_create_program_accepts_the_bounds(program_args, slots):
    eid = slots[0].exercise_id
    program_args["exercises"] = [
        _slot(exercise_id=eid, day_of_week=1, rest_seconds=0, target_rpe=Decimal("1.0")),
        _slot(exercise_id=eid, day_of_week=7, rest_seconds=0, target_rpe=Decimal("10.0")),
        _slot(exercise_id=eid, day_of_week=7, order_index=2, target_rpe=10),
    ]
    rows = _program_rows(create_program(**program_args))[1]
    assert [(r[1], r[2], r[5], r[6]) for r in rows] == [
        (1, 1, Decimal("1.0"), 0), (7, 1, Decimal("10.0"), 0), (7, 2, Decimal("10.0"), None),
    ]  # fmt: skip


def test_log_uses_the_local_date(member, exercise):
    """K15: at 21:30 UTC on 31 January it is already 1 February in the gym."""
    with local_clock("2026-01-31 21:30:00+00"):
        undated = log_workout(**_log_args(member, exercise))
        dated = log_workout(**_log_args(member, exercise, performed_date=date(2026, 2, 1)))
        late = _log_args(member, exercise, performed_date=date(2026, 2, 2))
        assert _code(log_workout, **late) == "date_in_future"
    assert _log(undated)[3] == _log(dated)[3] == date(2026, 2, 1)


# --- the CHECKs stay the last guard -------------------------------------------


def test_log_check_violation_becomes_invalid_values(member, exercise, monkeypatch):
    """N2: with the Python pre-validation bypassed, the table CHECK refuses and the service
    maps that IntegrityError to its code; nothing is written."""
    monkeypatch.setattr("apps.training.services._check_log_input", lambda *a: None)
    assert _code(log_workout, **_log_args(member, exercise, sets_completed=0)) == "invalid_values"
    assert _count("member_workout_logs") == 0


def test_program_name_is_stored_as_given(program_args):
    """N1: no trimming; the name is stored exactly as given."""
    program_args["program_name"] = "  Block A  "
    assert _program_rows(create_program(**program_args))[0][2] == "  Block A  "
