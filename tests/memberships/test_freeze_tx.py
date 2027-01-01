"""Freeze with real commits: two concurrent connections, audit rows, the daily command."""

import re
import threading
import time
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection, connections

from apps.accounts.models import RoleName
from apps.audit.transactions import audit_cli_execution
from apps.memberships.services import MembershipError, freeze_subscription
from tests.audit._audit import plain_atomic

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _lock_waiters() -> int:
    """Sessions waiting for the member's users row lock, the first lock of a freeze (K33 (8);
    polled from inside a transaction, so the cached statistics snapshot is cleared first)."""
    with connection.cursor() as cur:
        cur.execute("SELECT pg_stat_clear_snapshot()")
        cur.execute(
            """SELECT count(*) FROM pg_stat_activity
               WHERE wait_event_type = 'Lock' AND query LIKE %s""",
            ["%FROM users%FOR NO KEY UPDATE%"],
        )
        return cur.fetchone()[0]


def test_two_connections_freeze_at_once_exactly_one_wins(make_sub, make_user, today):
    """Both callers queue on the member's users row while a third session holds it; when it
    lets go they run one after the other and the second sees the first one's freeze."""
    sub = make_sub(today - 5 * D, today + 25 * D)
    actors = [make_user(RoleName.RECEPTIONIST), make_user(RoleName.MANAGER)]
    outcomes: dict[int, str] = {}

    def attempt(actor_id: int) -> None:
        try:
            freeze_subscription(sub.pk, 10, actor_id)
            outcomes[actor_id] = "ok"
        except MembershipError as exc:
            outcomes[actor_id] = exc.code
        finally:
            connections.close_all()

    threads = [threading.Thread(target=attempt, args=(a.pk,)) for a in actors]
    with plain_atomic(), connection.cursor() as cur:
        cur.execute("SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE", [sub.member_id])
        for t in threads:
            t.start()
        deadline = time.monotonic() + 15
        while _lock_waiters() < 2:
            assert time.monotonic() < deadline, "callers never blocked on the member lock"
            time.sleep(0.02)
    for t in threads:
        t.join(timeout=30)

    assert sorted(outcomes.values()) == ["already_frozen", "ok"]
    [winner] = [actor for actor, outcome in outcomes.items() if outcome == "ok"]
    sub.refresh_from_db()
    assert (sub.status, sub.frozen_by_id) == ("Frozen", winner)
    assert sub.end_date == today + 35 * D  # extended once, not twice


def _batch_rows() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT sanitized_sql, param_count, tx_status, executed_by_user_id
               FROM query_logs ORDER BY query_id"""
        )
        return cur.fetchall()


def _assert_private(rows: list[tuple], *values: object) -> None:
    """No date and no member/actor value in any stored template (NFR-06, K11)."""
    assert rows
    for sql, *_ in rows:
        assert not ISO_DATE.search(sql), sql
        for value in values:
            assert str(value) not in sql, sql


def test_freeze_audit_rows_hold_templates_only(make_sub, make_user, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    actor = make_user(RoleName.RECEPTIONIST)
    with audit_cli_execution():
        freeze_subscription(sub.pk, 10, actor.pk)

    rows = _batch_rows()
    _assert_private(rows, sub.member.email, sub.member.last_name, f"= {sub.member_id}")
    assert {status for _, _, status, _ in rows} == {"COMMITTED"}
    update = [r for r in rows if r[0].startswith("UPDATE member_subscriptions")]
    assert len(update) == 1
    assert update[0][1] == 5 and "%s" in update[0][0]  # values travel as parameters


def test_refused_freeze_is_logged_as_rolled_back(make_sub, make_user, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    actor = make_user(RoleName.RECEPTIONIST)
    with audit_cli_execution(), pytest.raises(MembershipError):
        freeze_subscription(sub.pk, 31, actor.pk)

    rows = _batch_rows()
    _assert_private(rows, sub.member.email)
    statuses = [status for sql, _, status, _ in rows if "member_subscriptions" in sql]
    assert statuses[-1] == "ERROR"  # the UPDATE the CHECK rejected
    assert set(statuses[:-1]) == {"ROLLED_BACK"}


def test_subscriptions_unfreeze_command(make_sub, make_user, today):
    staff = make_user(RoleName.RECEPTIONIST)
    start = today - 10 * D
    for _ in range(2):
        make_sub(
            today - 20 * D,
            today + 20 * D,
            status="Frozen",
            freeze_start_date=start,
            freeze_planned_end_date=start + 10 * D,
            freeze_end_date=start + 10 * D,
            frozen_by=staff,
        )
    out = StringIO()
    call_command("subscriptions_unfreeze", stdout=out)
    assert out.getvalue().strip() == "2 subscription(s) unfrozen."

    rows = _batch_rows()
    _assert_private(rows)
    assert ("SELECT fn_lazy_unfreeze(%s)", 1, "COMMITTED", None) in rows

    out = StringIO()
    call_command("subscriptions_unfreeze", stdout=out)
    assert out.getvalue().strip() == "0 subscription(s) unfrozen."
