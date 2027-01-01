"""SP 2 sp_clone_workout_program called directly (docs/02 SP 2, docs/04 C3, K36 (2))."""

from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import DatabaseError, connection

from apps.accounts.models import RoleName
from apps.core.errors import business_error_code
from tests.accounts._db import savepoint
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
CALL = "CALL sp_clone_workout_program(%s, %s, %s, %s, %s)"
SLOT_COLUMNS = (
    "exercise_id, day_of_week, order_index, target_sets, target_reps, target_rpe, rest_seconds"
)


def _call(*args) -> int:
    with connection.cursor() as cur:
        cur.execute(CALL, list(args))
        return cur.fetchone()[0]


@contextmanager
def refused(code: str):
    with pytest.raises(DatabaseError) as info, savepoint():
        yield
    assert business_error_code(info.value) == code
    assert info.value.__cause__.diag.message_detail is None  # type: ignore[union-attr]


def _slots(program_id: int) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            f"SELECT {SLOT_COLUMNS} FROM program_exercises"  # noqa: S608
            " WHERE program_id = %s ORDER BY day_of_week, order_index",
            [program_id],
        )
        return cur.fetchall()


def _program(program_id: int) -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT trainer_id, member_id, program_name, goal, is_template, start_date,"
            " end_date, trainer_notes FROM workout_programs WHERE program_id = %s",
            [program_id],
        )
        return cur.fetchone()


@pytest.fixture
def template(make_program):
    return make_program(slots=3, program_name="5x5", trainer_notes="Warm up first.")


def test_clone_copies_the_header_and_every_slot(template, member, make_user, today):
    """Any trainer may clone any template (K36 (2)); the copy belongs to p_trainer_id."""
    other = make_user(RoleName.TRAINER)
    new = _call(other.pk, member.pk, template, today, "Go easy.")
    assert new != template
    assert _program(new) == (
        other.pk, member.pk, "5x5", "Strength", False, today, None, "Go easy.",
    )  # fmt: skip
    assert _slots(new) == _slots(template) and len(_slots(new)) == 3
    assert _slots(template)[0][5] == Decimal("7.5")


def test_null_notes_keep_the_template_note(template, trainer, member, today):
    new = _call(trainer.pk, member.pk, template, today, None)
    assert _program(new)[7] == "Warm up first."


def test_template_is_left_unchanged(template, trainer, member, today):
    before = (_program(template), _slots(template))
    _call(trainer.pk, member.pk, template, today, None)
    assert (_program(template), _slots(template)) == before


def test_template_without_slots_gives_an_empty_program(make_program, trainer, member, today):
    new = _call(trainer.pk, member.pk, make_program(slots=0), today, None)
    assert _slots(new) == []


def test_inout_input_is_ignored(template, trainer, member, today):
    with connection.cursor() as cur:
        cur.execute(
            "CALL sp_clone_workout_program(%s, %s, %s, %s, %s, %s)",
            [trainer.pk, member.pk, template, today, None, 999_999],
        )
        new = cur.fetchone()[0]
    assert new != 999_999 and _program(new)[1] == member.pk


def test_unknown_template(template, trainer, member, today):
    with refused("template_not_found"):
        _call(trainer.pk, member.pk, template + 10_000, today, None)


def test_member_program_is_not_a_template(make_program, trainer, member, today):
    with refused("not_a_template"):
        _call(trainer.pk, member.pk, make_program(member.pk), today, None)


@pytest.mark.parametrize("role", [RoleName.MEMBER, RoleName.MANAGER])
def test_trainer_must_be_an_active_trainer(template, member, make_user, today, role):
    with refused("trainer_not_allowed"):
        _call(make_user(role).pk, member.pk, template, today, None)


def test_inactive_trainer(template, trainer, member, today):
    trainer.is_active = False
    trainer.save()
    with refused("trainer_not_allowed"):
        _call(trainer.pk, member.pk, template, today, None)


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.RECEPTIONIST])
def test_member_must_be_an_active_member(template, trainer, make_user, today, role):
    with refused("member_not_eligible"):
        _call(trainer.pk, make_user(role).pk, template, today, None)


def test_inactive_or_unknown_member(template, trainer, member, today):
    with refused("member_not_eligible"):
        _call(trainer.pk, member.pk + 10_000, template, today, None)
    member.is_active = False
    member.save()
    with refused("member_not_eligible"):
        _call(trainer.pk, member.pk, template, today, None)


def test_refusal_order_is_template_trainer_member(make_program, member, make_user, today):
    """K36 (2): template → trainer → member."""
    not_template = make_program(member.pk)
    bad_trainer, bad_member = make_user(RoleName.MEMBER).pk, make_user(RoleName.TRAINER).pk
    with refused("not_a_template"):
        _call(bad_trainer, bad_member, not_template, today, None)
    with refused("trainer_not_allowed"):
        _call(bad_trainer, bad_member, make_program(), today, None)


def test_refusal_writes_nothing(template, trainer, make_user, today):
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM workout_programs")
        before = cur.fetchone()[0]
    with refused("member_not_eligible"):
        _call(trainer.pk, make_user(RoleName.TRAINER).pk, template, today, None)
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM workout_programs")
        assert cur.fetchone()[0] == before


def test_clone_copies_a_varied_template(make_exercise, trainer, member, today):
    """T1: the goal and every slot come from the template (all 7 days, NULL and set targets);
    start_date is p_start_date and end_date is NULL, never the template's dates."""
    template = insert("workout_programs", trainer_id=trainer.pk, member_id=None,
                      program_name="Flow", goal="Mobility", is_template=True,
                      start_date=today - 30 * D, end_date=today - 2 * D)  # fmt: skip
    for day in range(1, 8):
        for order in (1, 2):
            insert("program_exercises", program_id=template, exercise_id=make_exercise(),
                   day_of_week=day, order_index=order, target_sets=day, target_reps=10 + order,
                   target_rpe=Decimal("6.5") if order == 1 else None,
                   rest_seconds=None if order == 1 else 30 * day)  # fmt: skip
    new = _call(trainer.pk, member.pk, template, today + 3 * D, "Daily")
    assert _program(new) == (
        trainer.pk, member.pk, "Flow", "Mobility", False, today + 3 * D, None, "Daily",
    )  # fmt: skip
    assert _slots(new) == _slots(template) and len(_slots(new)) == 14
    assert {row[1] for row in _slots(new)} == set(range(1, 8))
