"""Test-only URLconf: one view that runs a marked query through the full middleware chain."""

from django.db import connection
from django.http import HttpResponse
from django.urls import path


def probe(request):
    with connection.cursor() as cur:
        cur.execute("SELECT %s::int /* mw-client-probe */", [1])
    return HttpResponse(b"ok")


urlpatterns = [path("audit-probe/", probe)]
