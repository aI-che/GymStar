"""Scheduling tests reuse the membership fixtures and add rooms and classes (Kart F)."""

import itertools
from datetime import date, time, timedelta

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from tests.memberships.conftest import make_plan, make_sub, make_user, today

__all__ = ["make_class", "make_plan", "make_room", "make_sub", "make_user", "today", "trainer"]

_seq = itertools.count(1)
D = timedelta(days=1)


@pytest.fixture
def make_room(db):
    """A rooms_facilities row (raw SQL: Room is Card E's model); returns room_id."""

    def _make(capacity: int = 20, status: str = "Open") -> int:
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO rooms_facilities (room_name, max_capacity, status)"
                " VALUES (%s, %s, %s) RETURNING room_id",
                [f"Room {next(_seq)}", capacity, status],
            )
            return cur.fetchone()[0]

    return _make


@pytest.fixture
def trainer(make_user):
    return make_user(RoleName.TRAINER)


@pytest.fixture
def make_class(make_room, trainer, today):
    """Raw INSERT of a class_schedules row (Trigger 5 runs); defaults: a week from today,
    10:00–11:00, a fresh room. Returns schedule_id."""

    def _make(
        day: date | None = None,
        start: time = time(10),
        end: time = time(11),
        **values,
    ) -> int:
        values.setdefault("trainer_id", trainer.pk)
        if "room_id" not in values:
            values["room_id"] = make_room()
        values.setdefault("class_title", "Spin")
        values.setdefault("category", "Cardio")
        values.setdefault("max_participants", 10)
        values.update(schedule_date=day or today + 7 * D, start_time=start, end_time=end)
        cols = ", ".join(values)
        marks = ", ".join(["%s"] * len(values))
        with connection.cursor() as cur:
            cur.execute(
                f"INSERT INTO class_schedules ({cols}) VALUES ({marks})"  # noqa: S608
                " RETURNING schedule_id",
                list(values.values()),
            )
            return cur.fetchone()[0]

    return _make


# --- Kart G (bookings): additions only, the F fixtures above are frozen -----------------


@pytest.fixture
def make_member(make_user, make_sub, make_plan, today):
    """An active Member with an Active subscription from today-5 to today+60 (covers the
    default class date); `quota` sets the plan's max_classes_per_week."""

    def _make(quota: int | None = None, **sub_fields):
        member = make_user(RoleName.MEMBER)
        start = sub_fields.pop("start", today - 5 * D)
        end = sub_fields.pop("end", today + 60 * D)
        make_sub(start, end, member, plan=make_plan(max_classes_per_week=quota), **sub_fields)
        return member

    return _make


@pytest.fixture
def make_booking(db):
    """Raw INSERT of a class_bookings row (Trigger 1 and 2 run); returns booking_id."""

    def _make(schedule_id: int, member_id: int, status: str = "Booked") -> int:
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO class_bookings (schedule_id, member_id, booking_status)"
                " VALUES (%s, %s, %s) RETURNING booking_id",
                [schedule_id, member_id, status],
            )
            return cur.fetchone()[0]

    return _make
