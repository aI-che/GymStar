import itertools
from datetime import date

import pytest
from django.db import connection

from apps.accounts.models import Role, RoleName, User
from apps.memberships.models import MembershipPlan, MemberSubscription

_seq = itertools.count(1)


def local_today() -> date:
    """The business day as the database sees it (fn_local_today(), docs/04 K15).

    Tests shift the data's dates around this value instead of faking the clock."""
    with connection.cursor() as cur:
        cur.execute("SELECT fn_local_today()")
        return cur.fetchone()[0]


@pytest.fixture
def today(db) -> date:
    return local_today()


@pytest.fixture
def make_user(db):
    def _make(role: str = RoleName.MEMBER) -> User:
        n = next(_seq)
        return User.objects.create_user(
            email=f"ms{n}@example.com",
            password="pw-12345",  # noqa: S106 - throwaway test password
            first_name="Mem",
            last_name=f"Ber{n}",
            role=Role.objects.get(role_name=role),
        )

    return _make


@pytest.fixture
def make_plan(db):
    def _make(**fields) -> MembershipPlan:
        fields.setdefault("plan_name", f"Plan {next(_seq)}")
        fields.setdefault("duration_days", 30)
        fields.setdefault("price", "100.00")
        return MembershipPlan.objects.create(**fields)

    return _make


@pytest.fixture
def make_sub(make_user, make_plan):
    """A subscription row; `member`/`plan` default to fresh ones, status to Active."""

    def _make(start: date, end: date, member=None, **fields) -> MemberSubscription:
        fields.setdefault("status", "Active")
        return MemberSubscription.objects.create(
            member=member or make_user(),
            plan=fields.pop("plan", None) or make_plan(),
            start_date=start,
            end_date=end,
            **fields,
        )

    return _make
