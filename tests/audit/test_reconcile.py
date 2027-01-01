"""audit_reconcile (docs/01 §8): stale PENDING_TX of DEAD batches → UNKNOWN_INTERRUPTED."""

import os
import subprocess
import sys
import time
import uuid
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection, connections

from apps.accounts.models import User
from apps.audit import liveness
from apps.audit.management.commands import audit_reconcile
from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.audit.wrapper import scope_stack

from ._audit import advisory_locks, age_rows, audit_session_pid, in_thread, logs, run, statuses

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


def _insert(marker: str, status: str, age: str, batch: str | None = "new") -> None:
    batch_uuid = str(uuid.uuid4()) if batch == "new" else batch
    with connection.cursor() as cur:
        cur.execute(
            """INSERT INTO query_logs (tx_batch_uuid, sanitized_sql, param_count, query_type,
                                       tx_status, execution_ms, executed_at)
               VALUES (%s, %s, 0, 'SELECT', %s, 0, now() - %s::interval)""",
            [batch_uuid, f"SELECT 1 /* {marker} */", status, age],
        )


def _reconcile() -> str:
    out = StringIO()
    call_command("audit_reconcile", stdout=out)
    return out.getvalue().strip()


def test_reconcile_marks_only_stale_pending_rows():
    _insert("rc-stale", "PENDING_TX", "61 minutes")
    _insert("rc-fresh", "PENDING_TX", "59 minutes")
    _insert("rc-done", "COMMITTED", "3 hours")
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM query_logs")
        before = cur.fetchone()[0]

    assert _reconcile().startswith("1 audit row(s) marked UNKNOWN_INTERRUPTED; 0 active")
    assert _reconcile().startswith("0 audit row(s)")  # idempotent

    assert statuses("rc-stale") == ["UNKNOWN_INTERRUPTED"]
    assert statuses("rc-fresh") == ["PENDING_TX"]
    assert statuses("rc-done") == ["COMMITTED"]
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM query_logs")
        assert cur.fetchone()[0] == before  # the command does not audit itself


def test_reconcile_uses_the_audit_role(monkeypatch):
    used = []
    real = connections["audit_log"].cursor

    def spy(*args, **kwargs):
        used.append(connections["audit_log"].settings_dict["USER"])
        return real(*args, **kwargs)

    monkeypatch.setattr(connections["audit_log"], "cursor", spy)
    call_command("audit_reconcile", verbosity=0, stdout=StringIO())
    assert used == [connections["audit_log"].settings_dict["USER"]]


def test_live_scope_older_than_an_hour_is_skipped_and_commits():
    """A transaction running for more than an hour keeps its rows: reconcile runs on another
    session (session advisory locks are re-entrant within one session) and skips it."""
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* rc-live */")
        batch = scope_stack()[-1].uuid
        age_rows("tx_batch_uuid = %s", [batch], "2 hours")
        report = in_thread(_reconcile)
        assert report == ("0 audit row(s) marked UNKNOWN_INTERRUPTED; 1 active batch(es) skipped.")
        assert in_thread(lambda: statuses("rc-live")) == ["PENDING_TX"]
    assert statuses("rc-live") == ["COMMITTED"]


def test_dead_batches_marked_in_chunks_live_batch_skipped_no_endless_loop(monkeypatch):
    monkeypatch.setattr(audit_reconcile, "BATCHES_PER_ROUND", 2)
    monkeypatch.setattr(audit_reconcile, "ROWS_PER_UPDATE", 2)
    dead = [str(uuid.uuid4()) for _ in range(5)]
    for i, batch in enumerate(dead):
        for _ in range(3):
            _insert(f"rc-dead-{i}", "PENDING_TX", "2 hours", batch)
    for _ in range(3):
        _insert("rc-nobatch", "PENDING_TX", "2 hours", None)
    live = str(uuid.uuid4())
    for _ in range(3):
        _insert("rc-held", "PENDING_TX", "2 hours", live)

    with connection.cursor() as cur:  # another session holds the live batch's lock
        cur.execute(liveness.LOCK_SQL, [live])
    try:
        report = _reconcile()
    finally:
        with connection.cursor() as cur:
            cur.execute(liveness.UNLOCK_SQL, [live])

    assert report == "18 audit row(s) marked UNKNOWN_INTERRUPTED; 1 active batch(es) skipped."
    for i in range(5):
        assert statuses(f"rc-dead-{i}") == ["UNKNOWN_INTERRUPTED"] * 3
    assert statuses("rc-nobatch") == ["UNKNOWN_INTERRUPTED"] * 3
    assert statuses("rc-held") == ["PENDING_TX"] * 3
    assert advisory_locks(audit_session_pid()) == 0  # reconcile released what it took


_CHILD = """
import os, sys
import django
django.setup()
from django.db import connection, connections
from apps.accounts.models import User
from apps.audit.transactions import audit_cli_execution, audited_atomic

with audit_cli_execution(), audited_atomic():
    User.objects.create_user(email=sys.argv[1], password="x", first_name="C", last_name="R")
    with connection.cursor() as cur:
        cur.execute("SELECT 1 /* rc-crash */")
    with connections["audit_log"].cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        print(cur.fetchone()[0], flush=True)
    os._exit(17)  # the process dies inside the scope: no commit, no status update
"""


def _wait_until_gone(pid: int, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_stat_activity WHERE pid = %s", [pid])
            if cur.fetchone()[0] == 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"backend {pid} is still alive")


def test_crash_simulation_real_process_dies_inside_a_scope():
    """docs/07 'çökme simülasyonu → reconcile': a real child process is killed with os._exit
    inside audited_atomic(); both its sessions die with it."""
    email = "crash.child.7731@example.org"
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.test",
        "POSTGRES_DB": connection.settings_dict["NAME"],  # the throwaway test database
    }
    child = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", _CHILD, email],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert child.returncode == 17, child.stderr
    _wait_until_gone(int(child.stdout.strip()))

    assert not User.objects.filter(email=email).exists()  # never committed
    [row] = logs("rc-crash")
    batch = row[4]
    with connection.cursor() as cur:
        cur.execute("SELECT DISTINCT tx_status FROM query_logs WHERE tx_batch_uuid = %s", [batch])
        assert cur.fetchall() == [("PENDING_TX",)]

    assert _reconcile().endswith("0 active batch(es) skipped.")  # fresh rows: not yet
    age_rows("tx_batch_uuid = %s", [batch], "2 hours")
    report = _reconcile()

    assert report.endswith("0 active batch(es) skipped.")
    with connection.cursor() as cur:
        cur.execute(
            "SELECT tx_status, count(*) FROM query_logs WHERE tx_batch_uuid = %s GROUP BY 1",
            [batch],
        )
        [(status, count)] = cur.fetchall()
    assert status == "UNKNOWN_INTERRUPTED" and count >= 2  # the INSERT and the marker
    assert report.startswith(f"{count} audit row(s) marked")
