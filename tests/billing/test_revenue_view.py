"""View 1 vw_admin_monthly_revenue (docs/02 §3, docs/04 K31): monthly revenue per
(local month, transaction stream, payment method) and the active plan count."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from apps.billing.models import MonthlyRevenue

from .test_constraints import pay

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
JAN, FEB = date(2026, 1, 1), date(2026, 2, 1)
IN_JAN = "2026-01-15 10:00:00+00"
COLUMNS = {
    "revenue_month": "date",
    "transaction_type": "character varying",
    "payment_method": "character varying",
    "transaction_count": "bigint",
    "total_amount": "numeric",
    "active_plan_count": "bigint",
}


def _view() -> set[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT revenue_month, transaction_type, payment_method, transaction_count,
                      total_amount, active_plan_count
               FROM vw_admin_monthly_revenue"""
        )
        return set(cur.fetchall())


def _membership(sub, amount: str, method: str = "Credit_Card", at: str = IN_JAN) -> None:
    pay(
        transaction_type="Membership",
        subscription_id=sub.pk,
        member_id=sub.member_id,
        amount=amount,
        payment_method=method,
        paid_at=at,
    )


@pytest.fixture
def ledger(make_plan, make_sub, make_user, today):
    """Known January/February ledger; subscription statuses are what the view reads now."""
    plan_a, plan_b = make_plan(), make_plan()
    period = (today - 10 * D, today + 20 * D)
    active_a1 = make_sub(*period, plan=plan_a)
    active_a2 = make_sub(*period, plan=plan_a)  # same plan, other member
    expired_b = make_sub(today - 60 * D, today - 30 * D, plan=plan_b, status="Expired")
    frozen_b = make_sub(
        *period,
        plan=plan_b,
        status="Frozen",
        freeze_start_date=today,
        freeze_planned_end_date=today + 7 * D,
        freeze_end_date=today + 7 * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    _membership(active_a1, "100.00")
    _membership(active_a1, "50.00")  # second receipt of the same subscription
    _membership(active_a2, "70.00")
    _membership(expired_b, "30.00")
    _membership(frozen_b, "40.00", method="Cash")
    pay(transaction_type="POS_Sale", amount="9.99", paid_at=IN_JAN)  # walk-in, no member
    pay(transaction_type="POS_Sale", amount="5.00", member_id=active_a1.member_id, paid_at=IN_JAN)
    # 31 Jan 22:00 UTC = 1 Feb 01:00 Istanbul: February.
    pay(
        transaction_type="PT_Package",
        amount="200.00",
        payment_method="Transfer",
        member_id=active_a2.member_id,
        paid_at="2026-01-31 22:00:00+00",
    )
    return {"expired_b": expired_b, "active_a1": active_a1, "active_a2": active_a2}


EXPECTED = {
    # 4 receipts; plan A counted once (two subscriptions, two receipts); B is Expired.
    (JAN, "Membership", "Credit_Card", 4, Decimal("250.00"), 1),
    (JAN, "Membership", "Cash", 1, Decimal("40.00"), 0),  # Frozen is not counted
    (JAN, "POS_Sale", "Cash", 2, Decimal("14.99"), 0),  # 0, not NULL
    (FEB, "PT_Package", "Transfer", 1, Decimal("200.00"), 0),
}


def test_known_ledger(ledger):
    assert _view() == EXPECTED


def test_totals_are_not_inflated_by_the_joins(ledger):
    with connection.cursor() as cur:
        cur.execute("SELECT count(*), sum(amount) FROM payments_and_pos")
        count, total = cur.fetchone()
        cur.execute(
            "SELECT sum(transaction_count), sum(total_amount) FROM vw_admin_monthly_revenue"
        )
        assert cur.fetchone() == (count, total)


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Tokyo"])
def test_months_do_not_depend_on_the_session_time_zone(ledger, zone):
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('TimeZone', %s, true)", [zone])
    assert _view() == EXPECTED


def test_active_plan_count_follows_the_stored_status(ledger):
    """Not historical: it reads today's status, so old months drop as subscriptions end."""
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE member_subscriptions SET status = 'Active' WHERE subscription_id = %s",
            [ledger["expired_b"].pk],
        )
    assert (JAN, "Membership", "Credit_Card", 4, Decimal("250.00"), 2) in _view()
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE member_subscriptions SET status = 'Expired' WHERE subscription_id = ANY(%s)",
            [[ledger["expired_b"].pk, ledger["active_a1"].pk, ledger["active_a2"].pk]],
        )
    assert (JAN, "Membership", "Credit_Card", 4, Decimal("250.00"), 0) in _view()


def test_empty_ledger_has_no_rows():
    assert _view() == set()


def test_view_columns():
    with connection.cursor() as cur:
        cur.execute(
            """SELECT column_name, data_type FROM information_schema.columns
               WHERE table_name = 'vw_admin_monthly_revenue'"""
        )
        assert dict(cur.fetchall()) == COLUMNS


def test_view_has_no_order_by():
    with connection.cursor() as cur:
        cur.execute("SELECT pg_get_viewdef('vw_admin_monthly_revenue'::regclass)")
        assert "ORDER BY" not in cur.fetchone()[0].upper()


def test_read_through_the_unmanaged_model(ledger):
    rows = MonthlyRevenue.objects.order_by("revenue_month", "transaction_type", "payment_method")
    assert [
        (
            r.revenue_month,
            r.transaction_type,
            r.payment_method,
            r.transaction_count,
            r.total_amount,
            r.active_plan_count,
        )
        for r in rows
    ] == sorted(EXPECTED)
    feb = MonthlyRevenue.objects.get(pk=(FEB, "PT_Package", "Transfer"))
    assert feb.total_amount == Decimal("200.00")
    assert feb._meta.managed is False
