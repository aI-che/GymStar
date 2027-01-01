"""Fallback JSONL logger (docs/01 §8): audit_log outage never fails the business operation."""

import json
import logging
import os
import stat
import threading
from contextlib import suppress

import pytest
from django.db import (
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
    connection,
    connections,
)

from apps.accounts.models import User
from apps.audit import fallback, wrapper
from apps.audit.transactions import audit_cli_execution, audited_atomic

from ._audit import fallback_record, jsonl_lines, plain_atomic, run, statuses

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

FIELDS = {
    "executed_at",
    "tx_batch_uuid",
    "executed_by_user_id",
    "sanitized_sql",
    "param_count",
    "query_type",
    "tx_status",
    "execution_ms",
    "source",
}
EMAIL = "fallback.probe.5521@example.org"
PASSWORD = "Fb-Probe-Secret-77!"  # noqa: S105 - test value that must never be logged


@pytest.mark.parametrize(
    "error", [OperationalError, InterfaceError, DataError, IntegrityError, ProgrammingError]
)
def test_business_commits_and_line_has_no_values(jsonl, audit_outage, error):
    audit_outage(error)
    with audit_cli_execution(), audited_atomic():
        User.objects.create_user(email=EMAIL, password=PASSWORD, first_name="F", last_name="B")

    assert User.objects.filter(email=EMAIL).exists()  # business row committed
    text = jsonl.read_text()
    for secret in (EMAIL, PASSWORD, "fallback.probe"):
        assert secret not in text
    lines = jsonl_lines(jsonl)
    assert all(set(line) == FIELDS for line in lines)
    assert all(line["source"] == "cli" for line in lines)
    inserts = [line for line in lines if line["sanitized_sql"].startswith('INSERT INTO "users"')]
    assert [line["tx_status"] for line in inserts] == ["PENDING_TX", "COMMITTED"]
    assert inserts[0]["param_count"] >= 7
    assert inserts[0]["tx_batch_uuid"] == inserts[1]["tx_batch_uuid"] is not None
    assert stat.S_IMODE(jsonl.stat().st_mode) == 0o600


def test_autocommit_statement_falls_back_too(jsonl, audit_outage):
    audit_outage()
    with audit_cli_execution():
        run("SELECT %s /* fb-auto */", [987654321])
    [line] = [x for x in jsonl_lines(jsonl) if "fb-auto" in x["sanitized_sql"]]
    assert line["tx_status"] == "COMMITTED" and line["param_count"] == 1
    assert "987654321" not in jsonl.read_text()


def test_real_audit_data_error_falls_back(jsonl):
    """param_count > 32767 overflows query_logs.param_count (SMALLINT): the audit INSERT
    raises a real DataError, yet the business statement succeeds and the line is written."""
    n = 32768
    sql = "SELECT cardinality(ARRAY[" + ", ".join(["%s"] * n) + "]::int[]) /* fb-overflow */"
    with audit_cli_execution(), audited_atomic(), connection.cursor() as cur:
        cur.execute(sql, [424242] * n)
        assert cur.fetchone() == (n,)
    lines = [x for x in jsonl_lines(jsonl) if "fb-overflow" in x["sanitized_sql"]]
    assert [x["tx_status"] for x in lines] == ["PENDING_TX", "COMMITTED"]
    line = lines[0]
    assert line["param_count"] == n
    assert "424242" not in jsonl.read_text()
    assert set(line) == FIELDS


def test_failed_status_update_keeps_rows_pending_without_jsonl(jsonl, monkeypatch, caplog):
    """docs/01 §8: when only the status UPDATE fails, no JSONL line is written (the row is
    already in query_logs); it stays PENDING_TX for audit_reconcile and the business
    transaction still commits. The audit role may not UPDATE sanitized_sql (docs/05), so
    the scope-exit UPDATE below fails with a real permission error."""
    monkeypatch.setattr(
        wrapper, "_SET_STATUS", "UPDATE query_logs SET sanitized_sql = %s WHERE query_id = ANY(%s)"
    )
    with (
        caplog.at_level(logging.WARNING, logger="apps.audit.wrapper"),
        audit_cli_execution(),
        audited_atomic(),
    ):
        User.objects.create_user(email=EMAIL, password=PASSWORD, first_name="F", last_name="B")
        run("SELECT %s /* fb-status-fail */", [31337])

    assert User.objects.filter(email=EMAIL).exists()  # business row committed
    assert statuses("fb-status-fail") == ["PENDING_TX"]
    assert not jsonl.exists()
    assert "query_logs status update failed" in caplog.text
    for secret in ("31337", EMAIL, PASSWORD):
        assert secret not in caplog.text


def test_fallback_line_masks_inline_literals(jsonl, audit_outage):
    audit_outage()
    with audit_cli_execution():
        run("SELECT 'jsonl.literal.leak@example.org', %s /* fb-literal */", [1])
    assert "leak@example.org" not in jsonl.read_text()
    [line] = [x for x in jsonl_lines(jsonl) if "fb-literal" in x["sanitized_sql"]]
    assert line["sanitized_sql"] == "SELECT '?', %s /* fb-literal */"


def test_rotation_limits_private_mode_and_reported_loss(jsonl, monkeypatch, caplog):
    assert (fallback.MAX_BYTES, fallback.BACKUP_COUNT) == (10 * 1024 * 1024, 5)
    size = len(json.dumps(fallback_record("fb-rot-00"), sort_keys=True)) + 1
    monkeypatch.setattr(fallback, "MAX_BYTES", 2 * size + 10)  # two records per file
    with caplog.at_level(logging.ERROR, logger="apps.audit.fallback"):
        for n in range(12):  # live + .1 … .5 filled
            fallback.append(fallback_record(f"fb-rot-{n:02d}"))
        assert "discarded" not in caplog.text
        for n in range(12, 16):  # forces the oldest backup out
            fallback.append(fallback_record(f"fb-rot-{n:02d}"))
    assert "audit fallback rotation discarded the oldest backup file" in caplog.text
    assert "fb-rot" not in caplog.text  # no record content in the log
    files = [jsonl] + [jsonl.with_name(f"{jsonl.name}.{n}") for n in range(1, 6)]
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files)
    assert not jsonl.with_name(f"{jsonl.name}.6").exists()
    assert stat.S_IMODE(jsonl.parent.stat().st_mode) == 0o700
    newest = [x["sanitized_sql"] for x in jsonl_lines(jsonl)]
    assert newest[-1] == "SELECT 1 /* fb-rot-15 */"


def test_truncated_last_line_does_not_swallow_the_next_record(jsonl):
    jsonl.parent.mkdir(mode=0o700)
    jsonl.write_text('{"tx_status": "PENDI')  # a crash cut the last write
    fallback.append(fallback_record("fb-after-crash"))
    lines = jsonl.read_text().split("\n")
    assert lines[0] == '{"tx_status": "PENDI'
    assert "fb-after-crash" in lines[1]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_unwritable_fallback_is_logged_but_business_succeeds(jsonl, audit_outage, caplog):
    jsonl.parent.mkdir(mode=0o500)
    audit_outage()
    try:
        with (
            caplog.at_level(logging.ERROR, logger="apps.audit.fallback"),
            audit_cli_execution(),
            audited_atomic(),
        ):
            User.objects.create_user(email=EMAIL, password=PASSWORD, first_name="F", last_name="B")
            run("SELECT %s /* fb-unwritable */", [4711])
    finally:
        jsonl.parent.chmod(0o700)
    assert User.objects.filter(email=EMAIL).exists()
    errors = [r for r in caplog.records if r.name == "apps.audit.fallback"]
    assert errors and all(r.levelno == logging.ERROR for r in errors)
    assert "audit fallback record could not be written" in caplog.text
    for secret in ("fb-unwritable", "users", "4711", EMAIL):
        assert secret not in caplog.text
    assert not jsonl.exists()


def test_killed_audit_connection_falls_back_then_reconnects(jsonl):
    """The audit session is really terminated: the statement that meets the dead connection
    goes to the JSONL file, the connection is discarded, the next statement reconnects."""
    with audit_cli_execution():
        run("SELECT %s /* fb-kill-before */", [1])
        with suppress(Error), connections["audit_log"].cursor() as cur:
            cur.execute("SELECT pg_terminate_backend(pg_backend_pid())")
        run("SELECT %s /* fb-kill-hit */", [2])
        run("SELECT %s /* fb-kill-after */", [3])
    assert statuses("fb-kill-before") == ["COMMITTED"]
    assert statuses("fb-kill-hit") == []
    assert statuses("fb-kill-after") == ["COMMITTED"]
    [line] = [x for x in jsonl_lines(jsonl) if "fb-kill-hit" in x["sanitized_sql"]]
    assert line["tx_status"] == "COMMITTED"


def test_real_statement_timeout_falls_back(jsonl):
    """A real statement_timeout (set on the audit session only, the role is untouched) while
    another session holds query_logs: the business statement succeeds, the row is in JSONL."""
    locked, release = threading.Event(), threading.Event()

    def hold_query_logs() -> None:
        try:
            with plain_atomic():
                run("LOCK TABLE query_logs IN ACCESS EXCLUSIVE MODE")
                locked.set()
                release.wait(timeout=10)
        finally:
            connections.close_all()

    with connections["audit_log"].cursor() as cur:
        cur.execute("SET statement_timeout = '300ms'")
    holder = threading.Thread(target=hold_query_logs)
    holder.start()
    try:
        assert locked.wait(timeout=10)
        with audit_cli_execution(), connection.cursor() as cur:
            cur.execute("SELECT %s /* fb-timeout */", [8])
            assert cur.fetchone() == (8,)
    finally:
        release.set()
        holder.join(timeout=10)
        with connections["audit_log"].cursor() as cur:
            cur.execute("RESET statement_timeout")
    assert statuses("fb-timeout") == []
    [line] = [x for x in jsonl_lines(jsonl) if "fb-timeout" in x["sanitized_sql"]]
    assert line["tx_status"] == "COMMITTED"
