"""Owner audit panel query (FR-ADM-06, docs/15 §6 U5): filters, paging and statements per
minute over query_logs for the server-rendered page and the Data Grid's JSON endpoint.
Only stored columns are returned: the SQL template and param_count, never values (NFR-06)."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Count, Q
from django.db.models.functions import TruncMinute
from django.utils import timezone

from .models import QueryLog, QueryType, TxStatus

PAGE_SIZES = (50, 100, 200)
FAILED = (TxStatus.ERROR, TxStatus.ROLLED_BACK)
SEARCH_MAX = 100


@dataclass(frozen=True)
class Filters:
    type: str = ""
    status: str = ""
    user: str = ""
    q: str = ""
    page: int = 1
    size: int = PAGE_SIZES[0]


def parse(get) -> Filters:
    """GET values -> Filters; unknown values are dropped (no error page for a bad link)."""
    try:
        page = max(1, int(get.get("page", 1)))
        size = int(get.get("size", PAGE_SIZES[0]))
    except ValueError:
        page, size = 1, PAGE_SIZES[0]
    user = get.get("user", "")
    q = get.get("q", "").replace("\x00", "")[:SEARCH_MAX].strip()
    return Filters(
        type=get.get("type", "") if get.get("type") in QueryType.values else "",
        status=get.get("status", "") if get.get("status") in TxStatus.values else "",
        user=user if user.isdigit() and len(user) <= 12 else "",
        q=q,
        page=page,
        size=size if size in PAGE_SIZES else PAGE_SIZES[0],
    )


def _row(r: QueryLog) -> dict:
    return {
        "id": r.query_id,
        "at": r.executed_at.isoformat(),
        "at_text": f"{timezone.localtime(r.executed_at):%d %b %H:%M:%S}",
        "user": r.executed_by_user_id,
        "type": r.query_type,
        "status": r.tx_status,
        "params": r.param_count,
        "ms": float(r.execution_ms) if r.execution_ms is not None else None,
        "sql": r.sanitized_sql,
    }


def page(f: Filters) -> dict:
    rows = QueryLog.objects.all()
    if f.type:
        rows = rows.filter(query_type=f.type)
    if f.status:
        rows = rows.filter(tx_status=f.status)
    if f.user:
        rows = rows.filter(executed_by_user_id=int(f.user))
    if f.q:
        rows = rows.filter(sanitized_sql__icontains=f.q)
    total = rows.count()
    pages = max(1, -(-total // f.size))
    number = min(f.page, pages)
    start = (number - 1) * f.size
    chunk = rows.order_by("-query_id")[start : start + f.size]
    return {
        "rows": [_row(r) for r in chunk],
        "total": total,
        "page": number,
        "pages": pages,
        "size": f.size,
        "query": {"type": f.type, "status": f.status, "user": f.user, "q": f.q},
    }


def minutes(now: datetime | None = None) -> list[dict]:
    """Statements per minute over the last hour (minutes with none are left out)."""
    now = now or timezone.now()
    found = (
        QueryLog.objects.filter(executed_at__gte=now - timedelta(hours=1))
        .annotate(minute=TruncMinute("executed_at"))
        .values("minute")
        .annotate(count=Count("pk"), failed=Count("pk", filter=Q(tx_status__in=FAILED)))
        .order_by("minute")
    )
    return [
        {
            "minute": timezone.localtime(m["minute"]).strftime("%H:%M"),
            "count": m["count"],
            "failed": m["failed"],
        }
        for m in found
    ]
