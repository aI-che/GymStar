"""Members directory (docs/15 §6, U4): one query for the server-rendered list and the MUI Data
Grid's JSON endpoint. A member's state comes from the period that covers today by date, so a
stale Active row whose end date has passed already reads as Expired (lazy_expire runs only on
the member's own page). Read-only; every query passes the audit middleware."""

from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet, Subquery

from apps.accounts.models import User
from apps.memberships.models import PERIOD_STATUSES, MemberSubscription, SubscriptionStatus

PAGE_SIZES = (25, 50, 100)
EXPIRING_DAYS = 7  # "ends within 7 days" counts today, like the Overview KPI
MAX_WORDS = 6
STATES = {
    "all": "All",
    "active": "Active",
    "expiring": "Ends within 7 days",
    "frozen": "Frozen",
    "expired": "Expired",
    "none": "No membership",
}
SORTS = {
    "name": ("last_name", "first_name"),
    "joined": ("joined_at",),
    "ends": ("current_end",),
}


@dataclass(frozen=True)
class Query:
    q: str = ""
    state: str = "all"
    sort: str = "name"
    desc: bool = False
    page: int = 1
    size: int = PAGE_SIZES[0]


def parse(get, q: str) -> Query:
    """Request GET values -> a Query; anything unknown falls back to the default."""
    sort = get.get("sort", "name")
    try:
        page = max(1, int(get.get("page", 1)))
        size = int(get.get("size", PAGE_SIZES[0]))
    except ValueError:
        page, size = 1, PAGE_SIZES[0]
    return Query(
        q=q,
        state=get.get("state") if get.get("state") in STATES else "all",
        sort=sort if sort in SORTS else "name",
        desc=get.get("dir") == "desc",
        page=page,
        size=size if size in PAGE_SIZES else PAGE_SIZES[0],
    )


def annotated(today: date) -> QuerySet[User]:
    subs = MemberSubscription.objects.filter(member=OuterRef("pk"))
    current = subs.filter(
        start_date__lte=today, end_date__gte=today, status__in=PERIOD_STATUSES
    ).order_by("-start_date")
    return User.objects.filter(role__role_name="Member").annotate(
        current_status=Subquery(current.values("status")[:1]),
        current_plan=Subquery(current.values("plan__plan_name")[:1]),
        current_end=Subquery(current.values("end_date")[:1]),
        remaining_pt=Subquery(current.values("remaining_pt_sessions")[:1]),
        ever=Exists(
            subs.exclude(status=SubscriptionStatus.CANCELLED).filter(start_date__lte=today)
        ),
        renewed=Exists(subs.filter(start_date__gt=today, status__in=PERIOD_STATUSES)),
    )


def _state_filter(state: str, today: date) -> Q:
    soon = today + timedelta(days=EXPIRING_DAYS - 1)
    return {
        "all": Q(),
        "active": Q(current_status=SubscriptionStatus.ACTIVE),
        "expiring": Q(current_status=SubscriptionStatus.ACTIVE, current_end__lte=soon,
                      renewed=False),
        "frozen": Q(current_status=SubscriptionStatus.FROZEN),
        "expired": Q(current_status__isnull=True, ever=True),
        "none": Q(current_status__isnull=True, ever=False),
    }[state]  # fmt: skip


def _search(rows: QuerySet[User], q: str) -> QuerySet[User]:
    for word in q.split()[:MAX_WORDS]:  # every word must match one of the fields
        rows = rows.filter(
            Q(first_name__icontains=word) | Q(last_name__icontains=word)
            | Q(email__icontains=word) | Q(phone__icontains=word)
        )  # fmt: skip
    return rows


def counts(today: date, q: str = "") -> dict[str, int]:
    """Members per state for the filter labels, for the current search (one query)."""
    rows = _search(annotated(today), q)
    found = rows.aggregate(**{key: Count("pk", filter=_state_filter(key, today)) for key in STATES})
    return {key: found[key] or 0 for key in STATES}


def _row(u: User, today: date) -> dict:
    renewed = bool(getattr(u, "renewed", False))  # annotations from annotated()
    status = getattr(u, "current_status", None) or (
        "Expired" if getattr(u, "ever", False) else "Upcoming" if renewed else "None"
    )
    end = getattr(u, "current_end", None)
    return {
        "id": u.pk,
        "name": f"{u.first_name} {u.last_name}",
        "initials": f"{u.first_name[:1]}{u.last_name[:1]}".upper(),
        "email": u.email,
        "phone": u.phone or "",
        "status": status,
        "plan": getattr(u, "current_plan", None) or "",
        "ends": end.isoformat() if end else None,
        "days_left": (end - today).days if end else None,
        "renewed": renewed,
        "pt_left": getattr(u, "remaining_pt", None),
        "joined": u.joined_at.date().isoformat(),
    }


def page(query: Query, today: date) -> dict:
    rows = _search(annotated(today), query.q).filter(_state_filter(query.state, today))
    total = rows.count()
    pages = max(1, -(-total // query.size))
    number = min(query.page, pages)
    order = [
        F(col).desc(nulls_last=True) if query.desc else F(col).asc(nulls_last=True)
        for col in SORTS[query.sort]
    ]
    start = (number - 1) * query.size
    chunk = rows.order_by(*order, "pk")[start : start + query.size]
    return {
        "rows": [_row(u, today) for u in chunk],
        "total": total,
        "page": number,
        "pages": pages,
        "size": query.size,
        "query": {"q": query.q, "state": query.state, "sort": query.sort,
                  "dir": "desc" if query.desc else "asc"},
    }  # fmt: skip


def find(q: str, today: date, limit: int = 8) -> list[dict]:
    """Check-in desk search: the first members (by name) matching every word."""
    if not q.strip():
        return []
    rows = _search(annotated(today), q).order_by("last_name", "first_name", "pk")[:limit]
    return [_row(u, today) for u in rows]
