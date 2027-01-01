"""Facilities tests reuse the membership fixtures (users, plans, subscriptions, local today)."""

from datetime import timedelta

import pytest

from apps.accounts.models import RoleName
from tests.memberships.conftest import make_plan, make_sub, make_user, today

__all__ = ["frozen", "make_plan", "make_sub", "make_user", "today"]

D = timedelta(days=1)


@pytest.fixture
def frozen(make_user, today):
    """Freeze columns of a Frozen row: offsets in days from today (planned defaults to end)."""

    def _fields(start: int, end: int, planned: int | None = None) -> dict:
        return {
            "status": "Frozen",
            "freeze_start_date": today + start * D,
            "freeze_planned_end_date": today + (end if planned is None else planned) * D,
            "freeze_end_date": today + end * D,
            "frozen_by": make_user(RoleName.RECEPTIONIST),
        }

    return _fields
