"""Owner/Manager analytics overview (docs/15 §6, docs/04 K43 (1)): who sees it, the JSON
period switch, and that the figures are the database's own numbers."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.accounts.models import PaymentMethod, RoleName
from apps.billing.models import Payment, TransactionType
from apps.facilities.models import AccessMethod, Checkin
from apps.portal import analytics
from tests.portal.conftest import get

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])
URL = reverse("staff_overview_data")


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER])
def test_revenue_readers_get_the_analytics_island(client_for, role):
    body = get(client_for(role)[0], "/staff/").content.decode()
    assert 'data-island="staff-overview"' in body and 'id="overview-data"' in body
    assert "<h1" in body and "Overview" in body


def test_receptionist_keeps_the_quick_links(client_for):
    body = get(client_for(RoleName.RECEPTIONIST)[0], "/staff/").content.decode()
    assert "Quick links" in body and "staff-overview" not in body


@pytest.mark.parametrize(
    ("role", "status"),
    [(RoleName.OWNER, 200), (RoleName.MANAGER, 200), (RoleName.RECEPTIONIST, 403),
     (RoleName.TRAINER, 403), (RoleName.MEMBER, 403)],
)  # fmt: skip
def test_json_endpoint_follows_the_view_1_grant(client_for, role, status):
    assert get(client_for(role)[0], URL).status_code == status


def test_json_endpoint_is_read_only(client_for):
    client, _ = client_for(RoleName.OWNER)
    assert client.post(URL).status_code == 405


@pytest.mark.parametrize(("key", "expected"), [("30d", "30d"), ("all", "all"), ("x", "all"),
                                               (None, "all")])  # fmt: skip
def test_unknown_periods_fall_back_to_the_default(client_for, key, expected):
    client, _ = client_for(RoleName.OWNER)
    data = json.loads(get(client, URL, data={"range": key} if key else {}).content)
    assert data["range"]["key"] == expected
    assert set(data) == {"range", "kpis", "revenue_by_month", "new_members_by_month",
                         "plan_mix", "class_fill", "checkin_heatmap"}  # fmt: skip


def test_period_and_previous_period(today):
    p = analytics.period_for("30d", today)
    assert (p.start, p.end) == (today - timedelta(days=29), today)
    prev = p.previous
    assert prev is not None and (prev.start, prev.end) == (today - timedelta(days=59),
                                                           today - timedelta(days=30))  # fmt: skip
    assert analytics.period_for("all", today).previous is None


def test_figures_come_from_the_database(make_user, make_sub, make_plan, today):
    plan = make_plan(plan_name="Gold")
    a, b, lapsed = make_user(), make_user(), make_user()
    make_sub(today - timedelta(days=5), today + timedelta(days=3), member=a, plan=plan)  # expiring
    make_sub(today - timedelta(days=5), today + timedelta(days=25), member=b, plan=plan)
    make_sub(today - timedelta(days=60), today - timedelta(days=31), member=lapsed,
             status="Expired")  # fmt: skip
    for amount in ("10.00", "15.50"):
        Payment.objects.create(member=a, transaction_type=TransactionType.POS_SALE,
                               item_description="Water", amount=Decimal(amount),
                               payment_method=PaymentMethod.CASH)  # fmt: skip
    Checkin.objects.create(member=b, access_method=AccessMethod.QR_PASS)

    data = analytics.overview("30d")
    k = data["kpis"]
    assert k["active_members"] == 2 and k["expiring_7d"] == 1 and k["frozen_members"] == 0
    assert k["revenue"] == {"value": 25.5, "previous": 0.0, "count": 2}
    assert data["plan_mix"] == [{"plan": "Gold", "count": 2}]
    assert data["checkin_heatmap"]["total"] == 1 and len(data["checkin_heatmap"]["cells"]) == 1
    pos = [r for r in data["revenue_by_month"] if r["type"] == TransactionType.POS_SALE]
    assert sum(r["amount"] for r in pos) == 25.5


def test_an_empty_database_gives_empty_series():
    data = analytics.overview("90d")
    assert data["revenue_by_month"] == [] and data["plan_mix"] == []
    assert data["checkin_heatmap"] == {"cells": [], "total": 0, "first": None, "last": None}
    assert data["kpis"]["class_fill_7d"] == {"booked": 0, "capacity": 0, "classes": 0}


@pytest.mark.parametrize("key", ["30d", "90d", "12m", "3y", "all"])
def test_revenue_period_boundaries(key):
    from datetime import date, datetime

    from django.utils import timezone

    today = date(2026, 12, 22)
    period = analytics.period_for(key, today)
    start = period.start or date(2026, 11, 23)
    days = [
        start - timedelta(days=1),
        start,
        today - timedelta(days=40),
        today,
        today + timedelta(days=1),
    ]
    for day in days:
        Payment.objects.create(
            transaction_type=TransactionType.POS_SALE,
            item_description="Water",
            amount=Decimal("10.00"),
            payment_method=PaymentMethod.CASH,
            paid_at=timezone.make_aware(datetime.combine(day, datetime.min.time())),
        )
    rows = analytics.revenue_by_month(period)
    kpi = analytics.kpis(period, today)["revenue"]
    assert sum(r["amount"] for r in rows) == kpi["value"]
    assert sum(r["count"] for r in rows) == kpi["count"]
