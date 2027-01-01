"""Training tests reuse the membership fixtures and add exercises, programs and logs (Kart H)."""

import itertools
from decimal import Decimal

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from tests.memberships.conftest import make_plan, make_user, today

__all__ = [
    "make_exercise",
    "make_log",
    "make_plan",
    "make_program",
    "make_user",
    "member",
    "today",
    "trainer",
]

_seq = itertools.count(1)


def insert(table: str, **values) -> int:
    """Raw INSERT … RETURNING the first column (the identity PK); returns it."""
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    with connection.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table} ({cols}) VALUES ({marks}) RETURNING *",  # noqa: S608
            list(values.values()),
        )
        return cur.fetchone()[0]


@pytest.fixture
def trainer(make_user):
    return make_user(RoleName.TRAINER)


@pytest.fixture
def member(make_user):
    return make_user(RoleName.MEMBER)


@pytest.fixture
def make_exercise(db):
    def _make(muscle: str = "Chest", **values) -> int:
        values.setdefault("exercise_name", f"Press {next(_seq)}")
        return insert("exercises", target_muscle_group=muscle, **values)

    return _make


@pytest.fixture
def make_program(trainer, make_exercise):
    """A workout_programs row (template unless member_id is given) with `slots` exercise rows
    (day 1, order 1..n). Returns program_id."""

    def _make(member_id: int | None = None, slots: int = 2, **values) -> int:
        values.setdefault("trainer_id", trainer.pk)
        values.setdefault("program_name", "Push Day")
        values.setdefault("goal", "Strength")
        values.setdefault("is_template", member_id is None)
        program = insert("workout_programs", member_id=member_id, **values)
        for n in range(1, slots + 1):
            insert(
                "program_exercises",
                program_id=program,
                exercise_id=make_exercise(),
                day_of_week=1,
                order_index=n,
                target_sets=3 + n,
                target_reps=10,
                target_rpe=Decimal("7.5"),
                rest_seconds=90,
            )
        return program

    return _make


@pytest.fixture
def make_log(member, make_exercise):
    def _make(**values) -> int:
        values.setdefault("member_id", member.pk)
        if "exercise_id" not in values:
            values["exercise_id"] = make_exercise()
        values.setdefault("sets_completed", 3)
        values.setdefault("reps_completed", 8)
        values.setdefault("weight_kg", Decimal("100.00"))
        return insert("member_workout_logs", **values)

    return _make
