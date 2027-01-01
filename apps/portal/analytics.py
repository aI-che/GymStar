"""Owner/Manager overview figures (docs/15 §6, docs/04 K43 (1)).

Read-only aggregates over the business tables and Views 1–2; every query runs on the
`default` connection, so the audit middleware logs it like any page query. Periods are
whole local days ending today (fn_local_today(), K15); "all" has no start and no previous
period. Nothing is estimated: an empty period returns empty series."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from django.db.models import Count, DateField, Exists, Max, Min, OuterRef, Q, Sum
from django.db.models.functions import ExtractHour, ExtractIsoWeekDay, TruncMonth
from django.utils import timezone

from apps.accounts.models import RoleName, User
from apps.billing.models import MonthlyRevenue, Payment
from apps.facilities.models import Checkin, CheckinStatus
from apps.memberships.models import MemberSubscription, SubscriptionStatus
from apps.scheduling.models import ClassSchedule, ScheduleStatus, TrainerDailyRoster

from .dates import local_today

RANGES: dict[str, int | None] = {"30d": 30, "90d": 90, "12m": 365, "3y": 3 * 365, "all": None}
DEFAULT_RANGE = "all"  # the seeded history is mostly older than a year
SOON_DAYS = 7


@dataclass(frozen=True)
class Period:
    key: str
    start: date | None  # None: from the first record
    end: date

    @property
    def previous(self) -> "Period | None":
        if self.start is None:
            return None
        days = (self.end - self.start).days + 1
        return Period(self.key, self.start - timedelta(days=days), self.start - timedelta(days=1))


def period_for(key: str | None, today: date) -> Period:
    """Unknown keys fall back to the default range (the endpoint never errors on input)."""
    key = key if key in RANGES else DEFAULT_RANGE
    days = RANGES[key]
    return Period(key, None if days is None else today - timedelta(days=days - 1), today)


def _in(field: str, p: Period) -> Q:
    """Date filter for a DateField, or a DateTimeField through `__date` (local time)."""
    if p.start is None:
        return Q(**{f"{field}__lte": p.end})
    return Q(**{f"{field}__range": (p.start, p.end)})


def _current(today: date) -> Q:
    return Q(start_date__lte=today, end_date__gte=today)


def _revenue(p: Period | None) -> tuple[float | None, int]:
    if p is None:
        return None, 0
    agg = Payment.objects.filter(_in("paid_at__date", p)).aggregate(
        total=Sum("amount"), n=Count("pk")
    )
    return float(agg["total"] or 0), agg["n"]


def _new_members(p: Period | None) -> int | None:
    if p is None:
        return None
    members = User.objects.filter(role__role_name=RoleName.MEMBER)
    return members.filter(_in("joined_at__date", p)).count()


def kpis(p: Period, today: date) -> dict[str, Any]:
    current = MemberSubscription.objects.filter(_current(today))
    active = current.filter(status=SubscriptionStatus.ACTIVE)
    later = MemberSubscription.objects.filter(
        member=OuterRef("member"), start_date__gt=OuterRef("end_date")
    ).exclude(status=SubscriptionStatus.CANCELLED)
    expiring = active.filter(end_date__lt=today + timedelta(days=SOON_DAYS)).filter(~Exists(later))
    revenue, count = _revenue(p)
    previous_revenue, _ = _revenue(p.previous)
    week = ClassSchedule.objects.filter(
        status=ScheduleStatus.SCHEDULED,
        schedule_date__range=(today, today + timedelta(days=SOON_DAYS - 1)),
    ).aggregate(booked=Sum("current_enrolled"), capacity=Sum("max_participants"), n=Count("pk"))
    return {
        "active_members": active.values("member").distinct().count(),
        "frozen_members": current.filter(status=SubscriptionStatus.FROZEN)
        .values("member")
        .distinct()
        .count(),
        "expiring_7d": expiring.values("member").distinct().count(),
        "revenue": {"value": revenue, "previous": previous_revenue, "count": count},
        "new_members": {"value": _new_members(p), "previous": _new_members(p.previous)},
        "class_fill_7d": {
            "booked": week["booked"] or 0,
            "capacity": week["capacity"] or 0,
            "classes": week["n"],
        },
    }


def revenue_by_month(p: Period) -> list[dict[str, Any]]:
    """Use View 1 for whole months and the ledger for partial months."""
    last = p.end.replace(day=1)
    partial = {last}
    if p.start and p.start.day != 1:
        partial.add(p.start.replace(day=1))
    rows = MonthlyRevenue.objects.filter(revenue_month__lte=p.end)
    if p.start is not None:
        rows = rows.filter(revenue_month__gte=p.start.replace(day=1))
    result = [
        {
            "month": r.revenue_month.strftime("%Y-%m"),
            "type": r.transaction_type,
            "method": r.payment_method,
            "amount": float(r.total_amount),
            "count": r.transaction_count,
        }
        for r in rows.exclude(revenue_month__in=partial)
    ]
    boundary = (
        Payment.objects.filter(_in("paid_at__date", p))
        .annotate(month=TruncMonth("paid_at", output_field=DateField()))
        .filter(month__in=partial)
        .values("month", "transaction_type", "payment_method")
        .annotate(total=Sum("amount"), n=Count("pk"))
    )
    result.extend(
        {
            "month": r["month"].strftime("%Y-%m"),
            "type": r["transaction_type"],
            "method": r["payment_method"],
            "amount": float(r["total"]),
            "count": r["n"],
        }
        for r in boundary
    )
    return sorted(result, key=lambda r: (r["month"], r["type"], r["method"]))


def new_members_by_month(p: Period) -> list[dict[str, Any]]:
    rows = (
        User.objects.filter(role__role_name=RoleName.MEMBER)
        .filter(_in("joined_at__date", p))
        .annotate(month=TruncMonth("joined_at"))
        .values("month")
        .annotate(count=Count("pk"))
        .order_by("month")
    )
    return [{"month": r["month"].strftime("%Y-%m"), "count": r["count"]} for r in rows]


def plan_mix(today: date) -> list[dict[str, Any]]:
    rows = (
        MemberSubscription.objects.filter(_current(today), status=SubscriptionStatus.ACTIVE)
        .values("plan__plan_name")
        .annotate(count=Count("member", distinct=True))
        .order_by("-count", "plan__plan_name")
    )
    return [{"plan": r["plan__plan_name"], "count": r["count"]} for r in rows]


def class_fill(p: Period) -> list[dict[str, Any]]:
    """View 2, classes held or scheduled in the period (cancelled ones left out)."""
    rows = (
        TrainerDailyRoster.objects.filter(_in("schedule_date", p))
        .exclude(status=ScheduleStatus.CANCELLED)
        .values("category")
        .annotate(
            enrolled=Sum("current_enrolled"),
            capacity=Sum("max_participants"),
            attended=Sum("attended_count"),
            classes=Count("schedule_id"),
        )
        .order_by("category")
    )
    return [
        {
            "category": r["category"],
            "enrolled": r["enrolled"] or 0,
            "capacity": r["capacity"] or 0,
            "attended": r["attended"] or 0,
            "classes": r["classes"],
        }
        for r in rows
    ]


def checkin_heatmap() -> dict[str, Any]:
    """All approved check-ins by local ISO weekday (1 = Monday) and hour. Labelled with its
    own date span on the page, because the seeded visits are older than the periods."""
    approved = Checkin.objects.filter(checkin_status=CheckinStatus.APPROVED)
    span = approved.aggregate(first=Min("checkin_time"), last=Max("checkin_time"), n=Count("pk"))
    cells = (
        approved.annotate(
            weekday=ExtractIsoWeekDay("checkin_time"), hour=ExtractHour("checkin_time")
        )
        .values("weekday", "hour")
        .annotate(count=Count("pk"))
        .order_by("weekday", "hour")
    )
    fmt = "%d %b %Y"
    return {
        "cells": [{"weekday": c["weekday"], "hour": c["hour"], "count": c["count"]} for c in cells],
        "total": span["n"],
        "first": timezone.localtime(span["first"]).strftime(fmt) if span["first"] else None,
        "last": timezone.localtime(span["last"]).strftime(fmt) if span["last"] else None,
    }


def overview(key: str | None) -> dict[str, Any]:
    today = local_today()
    p = period_for(key, today)
    fmt = "%d %b %Y"
    return {
        "range": {
            "key": p.key,
            "start": p.start.strftime(fmt) if p.start else None,
            "end": p.end.strftime(fmt),
        },
        "kpis": kpis(p, today),
        "revenue_by_month": revenue_by_month(p),
        "new_members_by_month": new_members_by_month(p),
        "plan_mix": plan_mix(today),
        "class_fill": class_fill(p),
        "checkin_heatmap": checkin_heatmap(),
    }
