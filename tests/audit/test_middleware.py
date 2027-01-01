"""AuditLoggerMiddleware: placement (K21), user id per request, scope stack reset."""

from typing import Any, cast

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory

from apps.accounts.models import User
from apps.audit.middleware import AuditLoggerMiddleware
from apps.audit.wrapper import scope_stack

from ._audit import run

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


def _user_ids(marker: str) -> list:
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(
            "SELECT executed_by_user_id, tx_status FROM query_logs"
            " WHERE sanitized_sql LIKE %s ORDER BY query_id",
            [f"%{marker}%"],
        )
        return cur.fetchall()


def _request(user) -> Any:
    request: Any = RequestFactory().get("/")
    request.user = user  # what AuthenticationMiddleware would have set
    return request


def _view(marker: str):
    def view(request):
        run(f"SELECT 1 /* {marker} */")
        return HttpResponse(b"ok")

    return view


def test_middleware_runs_right_after_authentication():
    mw = settings.MIDDLEWARE
    auth = mw.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    assert mw[auth + 1] == "apps.audit.middleware.AuditLoggerMiddleware"


def test_request_queries_carry_authenticated_user_id():
    user = User.objects.create_user(email="mw@example.com", first_name="M", last_name="W")
    request = _request(user)
    AuditLoggerMiddleware(_view("mw-auth"))(request)
    assert _user_ids("mw-auth") == [(user.pk, "COMMITTED")]


def test_anonymous_request_logs_null_user():
    request = _request(AnonymousUser())
    AuditLoggerMiddleware(_view("mw-anon"))(request)
    assert _user_ids("mw-anon") == [(None, "COMMITTED")]


def test_no_logging_after_the_request():
    request = _request(AnonymousUser())
    AuditLoggerMiddleware(_view("mw-during"))(request)
    run("SELECT 1 /* mw-after */")
    assert _user_ids("mw-after") == []


def test_scope_stack_reset_even_when_view_raises():
    def leaky_view(request):
        cast(Any, scope_stack()).append("dangling scope")  # a view that never exits a scope
        raise RuntimeError("view failed")

    request = _request(AnonymousUser())
    with pytest.raises(RuntimeError, match="view failed"):
        AuditLoggerMiddleware(leaky_view)(request)
    assert scope_stack() == []


@pytest.mark.urls("tests.audit.urls")
def test_full_client_chain_logs_logged_in_user(client):
    user = User.objects.create_user(email="client@example.com", first_name="C", last_name="L")
    client.force_login(user)
    response = client.get("/audit-probe/")
    assert response.status_code == 200
    assert _user_ids("mw-client-probe") == [(user.pk, "COMMITTED")]
    assert scope_stack() == []


@pytest.mark.urls("tests.audit.urls")
def test_session_reads_user_lookup_and_session_save_are_audited(client, settings):
    from apps.audit.models import QueryLog

    settings.SESSION_SAVE_EVERY_REQUEST = True
    user = User.objects.create_user(email="scope@example.com", first_name="A", last_name="B")
    client.force_login(user)
    key = client.cookies[settings.SESSION_COOKIE_NAME].value
    assert client.get("/audit-probe/").status_code == 200
    rows = list(QueryLog.objects.order_by("pk"))
    for table in ('"django_session"', '"users"'):
        assert any(
            row.query_type == "SELECT"
            and table in row.sanitized_sql
            and row.executed_by_user_id is None
            for row in rows
        )
    assert any(
        'UPDATE "django_session"' in row.sanitized_sql and row.executed_by_user_id == user.pk
        for row in rows
    )
    assert all(key not in row.sanitized_sql for row in rows)
    assert _user_ids("mw-client-probe") == [(user.pk, "COMMITTED")]
