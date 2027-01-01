"""Freeze / early unfreeze / lazy unfreeze services (docs/04 K11, TXN-UC-05 card-C steps).

Dates are shifted around fn_local_today() (the clock is never faked)."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.memberships import services
from apps.memberships.models import MemberSubscription
from apps.memberships.services import (
    MembershipError,
    freeze_subscription,
    lazy_unfreeze,
    unfreeze_subscription_early,
)

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
FREEZE_FIELDS = (
    "status",
    "end_date",
    "freeze_start_date",
    "freeze_planned_end_date",
    "freeze_end_date",
    "frozen_by_id",
)


def _state(sub) -> tuple:
    sub.refresh_from_db()
    return tuple(getattr(sub, f) for f in FREEZE_FIELDS)


@pytest.fixture
def staff(make_user):
    return make_user(RoleName.RECEPTIONIST)


@pytest.fixture
def current(make_sub, today):
    """An Active subscription that started 5 days ago and ends in 25 days."""
    return make_sub(today - 5 * D, today + 25 * D)


@contextmanager
def _refused(code: str) -> Iterator[pytest.ExceptionInfo[MembershipError]]:
    """pytest.raises(MembershipError) that also checks the stable .code."""
    with pytest.raises(MembershipError) as info:
        yield info
    assert info.value.code == code


# --- freeze -----------------------------------------------------------------------------


def test_freeze_happy_path(current, staff, today):
    freeze_subscription(current.pk, 10, staff.pk)
    assert _state(current) == (
        "Frozen",
        today + 35 * D,  # end_date moved out by the planned days at once
        today,
        today + 10 * D,
        today + 10 * D,
        staff.pk,  # frozen_by = the actor
    )


@pytest.mark.parametrize("days", [7, 30])
def test_freeze_limits_accepted(current, staff, today, days):
    freeze_subscription(current.pk, days, staff.pk)
    assert _state(current)[3] == today + days * D


@pytest.mark.parametrize(
    ("days", "constraint"),
    [
        (6, "member_subs_freeze_planned_7_30_days"),
        (31, "member_subs_freeze_planned_7_30_days"),
        (0, "member_subs_freeze_planned_7_30_days"),
        # Negative: several CHECKs break at once; PostgreSQL reports another one first.
        (-1, "member_subs_freeze_dates_ordered"),
        (-30, "member_subs_end_after_start"),  # end_date + days <= start_date
    ],
)
def test_freeze_length_enforced_by_the_database(current, staff, days, constraint):
    """The service does not pre-validate: the CHECK rejects it, the scope rolls back."""
    before = _state(current)
    with _refused("invalid_duration") as info:
        freeze_subscription(current.pk, days, staff.pk)
    cause = info.value.__cause__
    assert isinstance(cause, IntegrityError)
    assert constraint in str(cause)
    assert _state(current) == before


def test_no_negative_length_leaks_another_error(current, staff):
    """Whichever CHECK PostgreSQL reports first for a negative length, it is invalid_duration."""
    before = _state(current)
    for days in range(-60, 0):
        with _refused("invalid_duration"):
            freeze_subscription(current.pk, days, staff.pk)
    assert _state(current) == before


@pytest.mark.parametrize(
    "days",
    [2**31, 2**40, -(2**31) - 1, 2**31 - 1, -(2**31), 10**8],
    ids=["int4_max+1", "2**40", "int4_min-1", "int4_max", "int4_min", "1e8"],
)
def test_every_int_is_success_or_invalid_duration(current, staff, days):
    """Huge values never surface as ProgrammingError/DataError (date overflow included)."""
    before = _state(current)
    with _refused("invalid_duration"):
        freeze_subscription(current.pk, days, staff.pk)
    assert _state(current) == before


@pytest.mark.parametrize("days", ["10", None, 10.5, 10.0, True, False])
def test_days_must_be_a_plain_int(current, staff, days):
    """A type error, not a business answer; raised before the database is touched."""
    before = _state(current)
    with (
        CaptureQueriesContext(connection) as queries,
        pytest.raises(TypeError, match="days must be an int"),
    ):
        freeze_subscription(current.pk, days, staff.pk)
    assert len(queries) == 0
    assert _state(current) == before


def test_second_freeze_while_frozen_refused(current, staff):
    freeze_subscription(current.pk, 10, staff.pk)
    after_first = _state(current)
    with _refused("already_frozen"):
        freeze_subscription(current.pk, 10, staff.pk)
    assert _state(current) == after_first


def test_freeze_is_allowed_once_even_after_it_ended(current, staff, today):
    freeze_subscription(current.pk, 7, staff.pk)
    unfreeze_subscription_early(current.pk)
    assert _state(current)[0] == "Active"
    with _refused("already_frozen"):
        freeze_subscription(current.pk, 7, staff.pk)


@pytest.mark.parametrize("status", ["Pending", "Expired", "Cancelled"])
def test_only_active_can_be_frozen(make_sub, staff, today, status):
    sub = make_sub(today - 5 * D, today + 25 * D, status=status)
    with _refused("not_active"):
        freeze_subscription(sub.pk, 10, staff.pk)


@pytest.mark.parametrize(("start", "end"), [(1, 30), (-30, -1)])
def test_subscription_must_cover_today(make_sub, staff, today, start, end):
    sub = make_sub(today + start * D, today + end * D)
    with _refused("not_current"):
        freeze_subscription(sub.pk, 10, staff.pk)


@pytest.mark.parametrize(("start", "end"), [(0, 30), (-30, 0)])
def test_first_and_last_day_are_covered(make_sub, staff, today, start, end):
    sub = make_sub(today + start * D, today + end * D)
    freeze_subscription(sub.pk, 10, staff.pk)
    assert _state(sub)[0] == "Frozen"


def test_unknown_subscription(staff):
    with _refused("not_found"):
        freeze_subscription(987654321, 10, staff.pk)


def test_freeze_refused_when_extension_reaches_next_period(make_sub, make_user, staff, today):
    member = make_user()
    sub = make_sub(today - 5 * D, today + 25 * D, member)
    make_sub(today + 35 * D, today + 65 * D, member)  # next period starts on old end + 10
    before = _state(sub)
    with _refused("period_conflict") as info:
        freeze_subscription(sub.pk, 10, staff.pk)  # new end = old end + 10: inclusive overlap
    assert info.value.__cause__ is None  # caught by the service pre-check
    assert _state(sub) == before
    freeze_subscription(sub.pk, 9, staff.pk)  # one day less fits
    assert _state(sub)[1] == today + 34 * D


def test_pending_next_subscription_is_no_conflict(make_sub, make_user, staff, today):
    member = make_user()
    sub = make_sub(today - 5 * D, today + 25 * D, member)
    make_sub(today + 26 * D, today + 56 * D, member, status="Pending")
    freeze_subscription(sub.pk, 10, staff.pk)


def test_exclusion_guard_maps_to_period_conflict(make_sub, make_user, staff, today, monkeypatch):
    """If the pre-check misses a conflict (e.g. a concurrent writer), EXCLUDE still refuses."""
    monkeypatch.setattr(
        services,
        "_LATER_PERIOD",
        "SELECT 1 WHERE %s IS NULL AND %s IS NULL AND %s IS NULL AND %s IS NULL AND %s IS NULL",
    )
    member = make_user()
    sub = make_sub(today - 5 * D, today + 25 * D, member)
    make_sub(today + 30 * D, today + 60 * D, member)
    before = _state(sub)
    with _refused("period_conflict") as info:
        freeze_subscription(sub.pk, 10, staff.pk)
    assert "member_subs_no_overlapping_period" in str(info.value.__cause__)
    assert _state(sub) == before


@pytest.mark.django_db(transaction=True)
def test_unmapped_integrity_error_is_not_hidden(current):
    """An unknown actor is a programming error, not a business answer: the deferred FK
    fails at COMMIT and the IntegrityError reaches the caller unchanged."""
    before = _state(current)
    with pytest.raises(IntegrityError, match="frozen_by_id"):
        freeze_subscription(current.pk, 10, 987654321)
    assert _state(current) == before


# --- early unfreeze ---------------------------------------------------------------------


def _frozen(make_sub, staff, today, started_days_ago: int, planned: int):
    """A Frozen row as if freeze_subscription() had run `started_days_ago` days ago."""
    start = today - started_days_ago * D
    return make_sub(
        today - 20 * D,
        today + (10 + planned) * D,
        status="Frozen",
        freeze_start_date=start,
        freeze_planned_end_date=start + planned * D,
        freeze_end_date=start + planned * D,
        frozen_by=staff,
    )


def test_early_unfreeze_gives_back_unused_days(make_sub, staff, today):
    sub = _frozen(make_sub, staff, today, started_days_ago=4, planned=10)
    unfreeze_subscription_early(sub.pk)
    assert _state(sub) == (
        "Active",
        today + 14 * D,  # 10 + 10 extended, 6 unused days given back
        today - 4 * D,
        today + 6 * D,  # the plan stays on the row
        today,
        staff.pk,
    )


def test_same_day_unfreeze_restores_end_date_and_keeps_the_freeze_used(current, staff, today):
    freeze_subscription(current.pk, 10, staff.pk)
    unfreeze_subscription_early(current.pk)
    assert _state(current) == ("Active", today + 25 * D, today, today + 10 * D, today, staff.pk)


def test_unfreeze_requires_a_running_freeze(current):
    with _refused("not_frozen"):
        unfreeze_subscription_early(current.pk)


@pytest.mark.parametrize("ended_days_ago", [0, 2])
def test_unfreeze_of_an_ended_freeze_is_the_lazy_unfreeze(make_sub, staff, today, ended_days_ago):
    """Frozen, but its real end has come and no trigger/command ran yet: the call succeeds
    as the lazy unfreeze (status only), never shortening end_date."""
    sub = _frozen(make_sub, staff, today, started_days_ago=10 + ended_days_ago, planned=10)
    other = _frozen(make_sub, staff, today, started_days_ago=10, planned=10)
    before = _state(sub)
    unfreeze_subscription_early(sub.pk)
    assert _state(sub) == ("Active", *before[1:])
    assert _state(other)[0] == "Frozen"  # only this subscription's member


def test_unfreeze_of_an_ended_freeze_touches_only_its_own_row(make_sub, staff, today):
    """K33 (10): the call updates the row it has locked; the member's other due freezes are
    left to the lazy paths and the daily command (no lazy call under a row lock)."""
    sub = _frozen(make_sub, staff, today, started_days_ago=12, planned=10)
    sibling = make_sub(
        today - 60 * D,
        today - 31 * D,
        sub.member,
        status="Frozen",
        freeze_start_date=today - 60 * D,
        freeze_planned_end_date=today - 50 * D,
        freeze_end_date=today - 50 * D,
        frozen_by=staff,
    )
    unfreeze_subscription_early(sub.pk)
    assert _state(sub)[0] == "Active"
    assert _state(sibling)[0] == "Frozen"
    with _refused("not_frozen"):
        unfreeze_subscription_early(sub.pk)


def test_unfreeze_unknown_subscription():
    with _refused("not_found"):
        unfreeze_subscription_early(987654321)


# --- lazy unfreeze ----------------------------------------------------------------------


def test_lazy_unfreeze_activates_only_ended_freezes(make_sub, staff, today):
    ended_today = _frozen(make_sub, staff, today, started_days_ago=10, planned=10)
    ended_before = _frozen(make_sub, staff, today, started_days_ago=12, planned=10)
    running = _frozen(make_sub, staff, today, started_days_ago=9, planned=10)
    dates = {s.pk: _state(s)[1:] for s in (ended_today, ended_before, running)}

    assert lazy_unfreeze() == 2
    assert lazy_unfreeze() == 0  # idempotent

    for sub, status in ((ended_today, "Active"), (ended_before, "Active"), (running, "Frozen")):
        assert _state(sub) == (status, *dates[sub.pk])  # no date column is touched


def test_lazy_unfreeze_for_one_member(make_sub, staff, today):
    mine = _frozen(make_sub, staff, today, started_days_ago=10, planned=10)
    other = _frozen(make_sub, staff, today, started_days_ago=10, planned=10)
    assert lazy_unfreeze(mine.member_id) == 1
    assert _state(mine)[0] == "Active"
    assert _state(other)[0] == "Frozen"


def test_sql_function_directly(make_sub, staff, today):
    sub = _frozen(make_sub, staff, today, started_days_ago=10, planned=10)
    with connection.cursor() as cur:
        cur.execute("SELECT fn_lazy_unfreeze(NULL)")
        assert cur.fetchone() == (1,)
    assert MemberSubscription.objects.get(pk=sub.pk).status == "Active"
