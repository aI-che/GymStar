"""View 2 vw_trainer_daily_roster (docs/02 View 2, FR-TRN-01, K35 (5), G-1)."""

from datetime import time, timedelta
from decimal import Decimal

import pytest
from django.db import connection

from apps.scheduling.models import TrainerDailyRoster

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def _row(sid: int) -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT max_participants, current_enrolled, remaining_capacity, attended_count,"
            " no_show_count, attendance_rate FROM vw_trainer_daily_roster WHERE schedule_id = %s",
            [sid],
        )
        return cur.fetchone()


def _seed(sid: int, make_user, make_booking, *statuses: str) -> None:
    for status in statuses:
        make_booking(sid, make_user().pk, status)  # seed history: no eligibility check


def test_one_row_per_class_with_counts(make_class, make_user, make_member, make_booking):
    sid = make_class(max_participants=10)
    _seed(sid, make_user, make_booking, "Attended", "Attended", "No_Show", "Cancelled")
    make_booking(sid, make_member().pk)  # a real Booked place (eligibility checked)
    assert _row(sid) == (10, 4, 6, 2, 1, Decimal("0.5000"))


def test_rate_is_rounded_to_four_places(make_class, make_user, make_booking, today):
    sid = make_class(today - D)
    _seed(sid, make_user, make_booking, "Attended", "No_Show", "No_Show")
    assert _row(sid)[5] == Decimal("0.3333")


def test_empty_class_has_no_rate(make_class):
    sid = make_class(max_participants=8)
    assert _row(sid) == (8, 0, 8, 0, 0, None)


def test_cancelled_class_has_no_rate(make_class, make_user, make_booking, today):
    """G-1: its bookings stay but it is not measured."""
    sid = make_class(today - D)
    _seed(sid, make_user, make_booking, "Attended")
    with connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s", [sid])
    assert _row(sid)[3:] == (1, 0, None)


def test_every_status_is_listed(make_class):
    ids = [make_class(start=time(8 + 2 * n), end=time(9 + 2 * n)) for n in range(3)]
    with connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s",
                    [ids[1]])  # fmt: skip
        cur.execute("UPDATE class_schedules SET status = 'Completed' WHERE schedule_id = %s",
                    [ids[2]])  # fmt: skip
        cur.execute("SELECT count(*) FROM vw_trainer_daily_roster WHERE schedule_id = ANY(%s)",
                    [ids])  # fmt: skip
        assert cur.fetchone() == (3,)


def test_model_orders_by_date_time_and_id(make_class, trainer, today):
    late = make_class(today + 8 * D, time(9), time(10))
    early_b = make_class(today + 7 * D, time(10), time(11))
    early_a = make_class(today + 7 * D, time(8), time(9))
    rows = list(TrainerDailyRoster.objects.filter(trainer_id=trainer.pk))
    assert [r.pk for r in rows] == [early_a, early_b, late]
    first = rows[0]
    assert (first.trainer_first_name, first.room_name is not None, first.remaining_capacity) == (
        trainer.first_name, True, 10,
    )  # fmt: skip
