"""fn_lazy_expire / lazy_expire() / subscriptions_expire (docs/04 K32 (5), K17 step 2)."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection

from apps.accounts.models import RoleName
from apps.memberships.services import lazy_expire

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def _row(sub) -> tuple:
    sub.refresh_from_db()
    return sub.status, sub.start_date, sub.end_date


def test_only_active_rows_past_their_end_expire(make_sub, make_user, today):
    ends_today = make_sub(today - 30 * D, today)  # end_date is inclusive (K16)
    ended = make_sub(today - 30 * D, today - D)
    pending = make_sub(today - 30 * D, today - D, status="Pending")
    frozen = make_sub(
        today - 30 * D,
        today - D,
        status="Frozen",
        freeze_start_date=today - 20 * D,
        freeze_planned_end_date=today - 10 * D,
        freeze_end_date=today - 10 * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    before = {s.pk: _row(s) for s in (ends_today, ended, pending, frozen)}

    assert lazy_expire() == 1
    assert lazy_expire() == 0  # idempotent

    assert _row(ended) == ("Expired", *before[ended.pk][1:])  # status only
    for sub in (ends_today, pending, frozen):
        assert _row(sub) == before[sub.pk]


def test_one_member_only(make_sub, today):
    mine = make_sub(today - 30 * D, today - D)
    other = make_sub(today - 30 * D, today - D)
    assert lazy_expire(mine.member_id) == 1
    assert _row(mine)[0] == "Expired"
    assert _row(other)[0] == "Active"


def test_sql_function_directly(make_sub, today):
    make_sub(today - 30 * D, today - D)
    with connection.cursor() as cur:
        cur.execute("SELECT fn_lazy_expire(NULL)")
        assert cur.fetchone() == (1,)


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_subscriptions_expire_command(make_sub, today):
    for _ in range(2):
        make_sub(today - 30 * D, today - D)
    out = StringIO()
    call_command("subscriptions_expire", stdout=out)
    assert out.getvalue().strip() == "2 subscription(s) expired."
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql, param_count, tx_status FROM query_logs")
        assert ("SELECT fn_lazy_expire(%s)", 1, "COMMITTED") in cur.fetchall()
