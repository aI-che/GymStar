"""PostgreSQL itself rejects bad membership data (docs/02 §1; K11, K16). Raw SQL on purpose:
the constraints must hold for writes that bypass Django and the services."""

from datetime import timedelta

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from tests.accounts._db import rejected

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def _sql(sql: str, params=()) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params)


def _insert_plan(**overrides) -> None:
    values = {"plan_name": "Raw plan", "duration_days": 30, "price": "10.00"} | overrides
    cols = ", ".join(values)
    _sql(
        f"INSERT INTO membership_plans ({cols}) VALUES ({', '.join(['%s'] * len(values))})",  # noqa: S608
        list(values.values()),
    )


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"duration_days": 0}, "membership_plans_duration_positive"),
        ({"price": "0.00"}, "membership_plans_price_positive"),
        ({"max_classes_per_week": -1}, "membership_plans_max_classes_non_negative"),
        ({"includes_pt_sessions": -1}, "membership_plans_pt_sessions_non_negative"),
    ],
)
def test_plan_checks(overrides, constraint):
    with rejected(constraint):
        _insert_plan(**overrides)


def test_plan_name_unique():
    _insert_plan(plan_name="Gold")
    with rejected("membership_plans_plan_name_key"):
        _insert_plan(plan_name="Gold")


def test_unlimited_plan_is_null(make_plan):
    plan = make_plan(max_classes_per_week=None)
    plan.refresh_from_db()
    assert plan.max_classes_per_week is None
    assert plan.includes_pt_sessions == 0 and plan.is_active is True


def _update(sub, sets: str, params=()) -> None:
    _sql(
        f"UPDATE member_subscriptions SET {sets} WHERE subscription_id = %s",  # noqa: S608
        [*params, sub.pk],
    )


@pytest.mark.parametrize(
    ("sets", "params", "constraint"),
    [
        ("end_date = start_date", (), "member_subs_end_after_start"),
        ("status = %s", ("Paused",), "member_subs_status_valid"),
        ("remaining_pt_sessions = -1", (), "member_subs_pt_sessions_non_negative"),
        ("freeze_start_date = start_date", (), "member_subs_freeze_all_or_none"),
        ("status = 'Frozen'", (), "member_subs_frozen_has_freeze_dates"),
    ],
)
def test_subscription_checks(make_sub, today, sets, params, constraint):
    sub = make_sub(today, today + 30 * D)
    with rejected(constraint):
        _update(sub, sets, params)


def _freeze_raw(sub, start, planned, end, actor) -> None:
    _update(
        sub,
        "freeze_start_date = %s, freeze_planned_end_date = %s, freeze_end_date = %s,"
        " frozen_by_id = %s",
        [start, planned, end, actor.pk],
    )


@pytest.mark.parametrize("days", [6, 31])
def test_planned_freeze_outside_7_to_30_days_rejected(make_sub, make_user, today, days):
    sub = make_sub(today, today + 60 * D)
    with rejected("member_subs_freeze_planned_7_30_days"):
        _freeze_raw(sub, today, today + days * D, today + days * D, make_user())


@pytest.mark.parametrize("days", [7, 30])
def test_planned_freeze_of_7_and_30_days_accepted(make_sub, make_user, today, days):
    sub = make_sub(today, today + 60 * D)
    _freeze_raw(sub, today, today + days * D, today + days * D, make_user())


@pytest.mark.parametrize(
    ("start", "planned", "end"),
    [
        (0, 10, 11),  # real end after the planned end
        (5, 15, 4),  # real end before the start
        (-1, 9, 9),  # freeze starts before the subscription
    ],
)
def test_freeze_dates_ordered(make_sub, make_user, today, start, planned, end):
    sub = make_sub(today, today + 60 * D)
    with rejected("member_subs_freeze_dates_ordered"):
        _freeze_raw(sub, today + start * D, today + planned * D, today + end * D, make_user())


def test_same_day_early_unfreeze_shape_is_valid(make_sub, make_user, today):
    """K11: an early unfreeze on the first day leaves freeze_end_date = freeze_start_date."""
    sub = make_sub(today, today + 60 * D)
    _freeze_raw(sub, today, today + 10 * D, today, make_user())


# --- EXCLUDE member_subs_no_overlapping_period (K16: end_date is inclusive) ---------------


def test_overlapping_active_periods_rejected(make_sub, make_user, today):
    member = make_user()
    make_sub(today, today + 30 * D, member)
    with rejected("member_subs_no_overlapping_period"):
        make_sub(today + 10 * D, today + 40 * D, member)


def test_next_period_may_not_start_on_the_inclusive_end_day(make_sub, make_user, today):
    member = make_user()
    make_sub(today, today + 30 * D, member)
    with rejected("member_subs_no_overlapping_period"):
        make_sub(today + 30 * D, today + 60 * D, member)
    make_sub(today + 31 * D, today + 61 * D, member)  # the day after is free


def test_frozen_subscription_holds_its_period(make_sub, make_user, today):
    member = make_user()
    make_sub(
        today,
        today + 30 * D,
        member,
        status="Frozen",
        freeze_start_date=today,
        freeze_planned_end_date=today + 7 * D,
        freeze_end_date=today + 7 * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    with rejected("member_subs_no_overlapping_period"):
        make_sub(today + 5 * D, today + 35 * D, member)


@pytest.mark.parametrize("status", ["Pending", "Expired", "Cancelled"])
def test_non_period_statuses_may_overlap(make_sub, make_user, today, status):
    member = make_user()
    make_sub(today, today + 30 * D, member)
    make_sub(today, today + 30 * D, member, status=status)


def test_other_members_may_overlap(make_sub, today):
    make_sub(today, today + 30 * D)
    make_sub(today, today + 30 * D)


def test_raw_update_extending_into_next_period_rejected(make_sub, make_user, today):
    """The guard under the freeze service's pre-check: a write that skips the service."""
    member = make_user()
    current = make_sub(today, today + 30 * D, member)
    make_sub(today + 31 * D, today + 61 * D, member)
    with rejected("member_subs_no_overlapping_period"):
        _update(current, "end_date = end_date + 1")


@pytest.mark.parametrize(
    ("target", "fk"),
    [("plan", "member_subscriptions_plan_id"), ("member", "member_subscriptions_member_id")],
)
def test_history_rows_block_deletes(make_sub, today, target, fk):
    sub = make_sub(today, today + 30 * D)
    obj = getattr(sub, target)
    table, pk = obj._meta.db_table, obj._meta.pk.column
    with rejected(fk):
        _sql(f"DELETE FROM {table} WHERE {pk} = %s", [obj.pk])  # noqa: S608
