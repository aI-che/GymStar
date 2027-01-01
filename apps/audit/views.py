"""FR-ADM-06 Owner audit panel (docs/04 K39 (5), docs/15 §6 U5): query_logs, read-only.

Only stored columns are shown: the SQL template and param_count, never parameter values
(none are stored, NFR-06). The page works without JavaScript (filters + pages); the MUI Data
Grid island reads the same query from audit_query_logs_data."""

from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from apps.accounts.guards import rbac

from . import panel
from .models import QueryType, TxStatus


@rbac("query_logs", "R")
def query_logs(request):
    data = panel.page(panel.parse(request.GET))
    data["minutes"] = panel.minutes()
    return render(request, "audit/query_logs.html", {
        "data": data, "rows": data["rows"], "title": "SQL audit log",
        "types": QueryType.values, "statuses": TxStatus.values,
        "island": {"initial": data, "endpoint": reverse("audit_query_logs_data"),
                   "types": QueryType.values, "statuses": TxStatus.values,
                   "pageSizes": panel.PAGE_SIZES},
    })  # fmt: skip


@rbac("query_logs", "R")
@require_GET
def query_logs_data(request):
    data = panel.page(panel.parse(request.GET))
    data["minutes"] = panel.minutes()
    return JsonResponse(data)
