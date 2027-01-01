"""audit_replay_fallback (docs/01 §8): quarantine, claim/archive, crash safety, late truth."""

import os
import re
import stat
import subprocess
import sys
import threading
from contextlib import nullcontext
from datetime import timedelta
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, connections
from django.utils import timezone

from apps.audit import fallback
from apps.audit.management.commands import audit_replay_fallback
from apps.audit.transactions import audit_cli_execution, audited_atomic

from ._audit import fallback_record, jsonl_lines, logs, run, statuses, write_lines

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


class Boom(Exception):
    pass


def _replay() -> dict[str, int]:
    out = StringIO()
    call_command("audit_replay_fallback", stdout=out)
    return {k: int(v) for k, v in re.findall(r"([\w\[\]]+)=(\d+)", out.getvalue())}


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _count(marker: str) -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM query_logs WHERE sanitized_sql LIKE %s", [f"%{marker}%"])
        return cur.fetchone()[0]


def test_bad_lines_are_quarantined_and_good_ones_replayed(jsonl):
    good = fallback_record("rp-q-good-first")
    lines = write_lines(
        jsonl,
        [
            good,
            fallback_record("rp-q-overflow", param_count=40000),
            '{"tx_status": "COMMI',
            fallback_record("rp-q-status", tx_status="WEIRD"),
            fallback_record("rp-q-type", query_type="MERGE"),
            {k: v for k, v in good.items() if k != "sanitized_sql"},
            "[1, 2]",
            fallback_record("rp-q-badtype", param_count="3"),
            fallback_record("rp-q-negative-ms", execution_ms=-1),  # CHECK rejects it
            fallback_record("rp-q-good-last"),
        ],
    )

    counts = _replay()

    assert statuses("rp-q-good-first") == ["COMMITTED"]
    assert statuses("rp-q-good-last") == ["COMMITTED"]
    assert _count("rp-q-") == 2
    reasons = {
        "param_count_out_of_range": 1,
        "invalid_json": 1,
        "unknown_tx_status": 1,
        "unknown_query_type": 1,
        "missing_field": 1,
        "not_an_object": 1,
        "bad_type": 1,
        "db_rejected": 1,
    }
    assert counts == {
        "inserted": 2,
        "advanced": 0,
        "already_present": 0,
        "quarantined": 8,
        **{f"quarantined[{r}]": n for r, n in reasons.items()},
        "archived_files": 1,
    }
    [qfile] = list(fallback.quarantine_dir().iterdir())
    assert _mode(qfile) == 0o600
    entries = jsonl_lines(qfile)
    assert {e["reason"] for e in entries} == set(reasons)
    assert all(set(e) == {"reason", "source_file", "line_no", "line"} for e in entries)
    assert [e["line_no"] for e in entries] == list(range(2, 10))
    assert [e["line"] for e in entries] == lines[1:9]  # exactly the original lines, nothing else
    [archived] = list(fallback.archive_dir().iterdir())
    assert {e["source_file"] for e in entries} == {archived.name}


def test_rotated_files_oldest_first_archived_and_second_run_is_noop(jsonl):
    pending = fallback_record("rp-rot-x", tx_status="PENDING_TX")
    write_lines(jsonl.with_name(f"{jsonl.name}.2"), [pending])  # oldest
    write_lines(jsonl.with_name(f"{jsonl.name}.1"), [{**pending, "tx_status": "COMMITTED"}])
    write_lines(jsonl, [fallback_record("rp-rot-y")])  # newest

    first = _replay()

    # PENDING first, then advanced: proves oldest-first order.
    assert (first["inserted"], first["advanced"], first["archived_files"]) == (2, 1, 3)
    assert statuses("rp-rot-x") == ["COMMITTED"] and statuses("rp-rot-y") == ["COMMITTED"]
    assert not any(jsonl.parent.glob("audit_fallback.jsonl*[0-9]")) and not jsonl.exists()
    assert list(fallback.claimed_dir().iterdir()) == []
    archive = fallback.archive_dir()
    assert _mode(archive) == 0o700
    archived = sorted(archive.iterdir())
    assert [p.name.split("-", 2)[2] for p in archived] == [
        "audit_fallback.jsonl.2",
        "audit_fallback.jsonl.1",
        "audit_fallback.jsonl",
    ]
    assert all(_mode(p) == 0o600 for p in archived)

    second = _replay()
    assert (second["inserted"], second["advanced"], second["archived_files"]) == (0, 0, 0)
    assert sorted(archive.iterdir()) == archived  # nothing overwritten


def test_line_appended_right_after_the_claim_is_replayed_next_run(jsonl, monkeypatch):
    write_lines(jsonl, [fallback_record("rp-claim-a")])
    real_claim = fallback.claim

    def claim_then_append():
        files = real_claim()
        fallback.append(fallback_record("rp-claim-b"))  # a writer right after the claim
        return files

    monkeypatch.setattr(fallback, "claim", claim_then_append)
    _replay()
    assert statuses("rp-claim-a") == ["COMMITTED"] and statuses("rp-claim-b") == []
    assert "rp-claim-b" in jsonl.read_text()  # a fresh live file, not the claimed one
    monkeypatch.undo()
    _replay()
    assert statuses("rp-claim-b") == ["COMMITTED"]


def test_concurrent_writer_loses_nothing(jsonl):
    """A thread appends while replays run: every record ends up in query_logs exactly once."""
    n = 150
    done = threading.Event()

    def writer() -> None:
        for i in range(n):
            fallback.append(fallback_record(f"rp-conc-{i:03d}-"))
        done.set()

    thread = threading.Thread(target=writer)
    thread.start()
    while not done.is_set():
        _replay()
    thread.join()
    _replay()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*), count(DISTINCT sanitized_sql) FROM query_logs"
            " WHERE sanitized_sql LIKE %s",
            ["%rp-conc-%"],
        )
        assert cur.fetchone() == (n, n)


_WRITER = """
import sys
import django
django.setup()
from django.conf import settings
settings.AUDIT_FALLBACK_LOG = sys.argv[1]
from apps.audit import fallback
from tests.audit._audit import fallback_record
tag, n = sys.argv[2], int(sys.argv[3])
for i in range(n):
    fallback.append(fallback_record(f"rp-mp-{tag}-{i:04d}-"))
"""


def test_writer_processes_and_replay_lose_nothing(jsonl):
    """m1: real writer processes (no DB access) contend for the flock with replays running
    in this process; every record lands in query_logs exactly once, nothing quarantined."""
    procs, n = 3, 300
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"}
    writers = [
        subprocess.Popen(  # noqa: S603 - fixed interpreter and script
            [sys.executable, "-c", _WRITER, str(jsonl), str(tag), str(n)],
            cwd=settings.BASE_DIR,
            env=env,
        )
        for tag in range(procs)
    ]
    replays = 0
    while any(w.poll() is None for w in writers):
        _replay()
        replays += 1
    assert [w.wait(timeout=60) for w in writers] == [0] * procs
    _replay()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*), count(DISTINCT sanitized_sql) FROM query_logs"
            " WHERE sanitized_sql LIKE %s",
            ["%rp-mp-%"],
        )
        assert cur.fetchone() == (procs * n, procs * n)
    qdir = fallback.quarantine_dir()
    assert not qdir.exists() or not any(qdir.iterdir())
    assert replays >= 1


def test_crashed_pending_line_is_reconciled_then_advanced_by_late_truth(jsonl):
    at = (timezone.now() - timedelta(hours=2)).isoformat()
    pending = fallback_record("rp-late", tx_status="PENDING_TX", executed_at=at)
    write_lines(jsonl, [pending])  # the process died before the scope closed
    assert _replay()["inserted"] == 1
    assert statuses("rp-late") == ["PENDING_TX"]
    with connection.cursor() as cur:
        cur.execute("SELECT executed_at FROM query_logs WHERE sanitized_sql LIKE '%%rp-late%%'")
        assert cur.fetchone()[0].isoformat() == at  # original timestamp kept

    call_command("audit_reconcile", stdout=StringIO())
    assert statuses("rp-late") == ["UNKNOWN_INTERRUPTED"]

    write_lines(jsonl, [{**pending, "tx_status": "COMMITTED"}])  # the real outcome arrives
    counts = _replay()
    assert (counts["inserted"], counts["advanced"]) == (0, 1)
    assert statuses("rp-late") == ["COMMITTED"]


@pytest.mark.parametrize("outcome", ["COMMITTED", "ROLLED_BACK"])
def test_outage_in_the_middle_of_one_scope(jsonl, monkeypatch, outcome):
    def broken_cursor(*args, **kwargs):
        raise OperationalError("simulated audit_log outage")

    expect = pytest.raises(Boom) if outcome == "ROLLED_BACK" else nullcontext()
    with expect, audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* rp-mid-a */")
        monkeypatch.setattr(connections["audit_log"], "cursor", broken_cursor)
        run("SELECT 1 /* rp-mid-b */")
        monkeypatch.undo()
        run("SELECT 1 /* rp-mid-c */")
        if outcome == "ROLLED_BACK":
            raise Boom
    assert [x["tx_status"] for x in jsonl_lines(jsonl)] == ["PENDING_TX", outcome]

    _replay()
    _replay()
    for marker in ("rp-mid-a", "rp-mid-b", "rp-mid-c"):
        assert statuses(marker) == [outcome]
    batches = {row[4] for marker in ("rp-mid-a", "rp-mid-b", "rp-mid-c") for row in logs(marker)}
    assert len(batches) == 1


def test_connection_error_aborts_cleanly_and_next_run_finishes(jsonl, monkeypatch):
    write_lines(jsonl, [fallback_record("rp-abort-1"), fallback_record("rp-abort-2")])
    real_apply = audit_replay_fallback.Command._apply
    calls = []

    def flaky_apply(cur, line, counts):
        calls.append(line)
        if len(calls) == 2:
            raise OperationalError("connection lost")
        return real_apply(cur, line, counts)

    monkeypatch.setattr(audit_replay_fallback.Command, "_apply", staticmethod(flaky_apply))
    with pytest.raises(CommandError, match="nothing archived"):
        call_command("audit_replay_fallback", stdout=StringIO())
    assert statuses("rp-abort-1") == []  # rolled back
    assert not fallback.archive_dir().exists() or not any(fallback.archive_dir().iterdir())
    assert len(list(fallback.claimed_dir().iterdir())) == 1  # kept for the next run

    monkeypatch.undo()
    counts = _replay()
    assert (counts["inserted"], counts["archived_files"]) == (2, 1)
    assert list(fallback.claimed_dir().iterdir()) == []


def test_crash_after_commit_before_archive_is_finished_by_the_next_run(jsonl, monkeypatch):
    write_lines(jsonl, [fallback_record("rp-crash-ok"), "{broken"])

    def crash(path):
        raise KeyboardInterrupt  # the process dies after COMMIT, before archiving

    monkeypatch.setattr(fallback, "archive", crash)
    with pytest.raises(KeyboardInterrupt):
        call_command("audit_replay_fallback", stdout=StringIO())
    assert statuses("rp-crash-ok") == ["COMMITTED"]
    monkeypatch.undo()

    counts = _replay()
    assert (counts["inserted"], counts["already_present"], counts["archived_files"]) == (0, 1, 1)
    assert statuses("rp-crash-ok") == ["COMMITTED"]  # no duplicate
    [qfile] = list(fallback.quarantine_dir().iterdir())
    assert len(jsonl_lines(qfile)) == 1  # rewritten, not appended twice


def test_only_one_replay_at_a_time(jsonl):
    with fallback.replay_guard(), pytest.raises(CommandError, match="held by another"):
        call_command("audit_replay_fallback", stdout=StringIO())


def test_replay_is_idempotent_and_keeps_timestamps(jsonl, audit_outage, monkeypatch):
    audit_outage()
    with audit_cli_execution():
        with audited_atomic():
            run("SELECT 1 /* fb-replay-scope */")
        run("SELECT 1 /* fb-replay-auto */")
    monkeypatch.undo()  # audit_log is back
    original = {x["sanitized_sql"]: x["executed_at"] for x in jsonl_lines(jsonl)}

    _replay()
    first = logs("fb-replay")
    _replay()

    assert logs("fb-replay") == first
    assert [(r[0], r[3]) for r in first] == [
        ("SELECT 1 /* fb-replay-scope */", "COMMITTED"),
        ("SELECT 1 /* fb-replay-auto */", "COMMITTED"),
    ]
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql, executed_at FROM query_logs WHERE sanitized_sql LIKE %s",
            ["%fb-replay%"],
        )
        for sql, executed_at in cur.fetchall():
            assert executed_at.isoformat() == original[sql]


def test_replay_does_not_audit_itself(jsonl, audit_outage, monkeypatch):
    audit_outage()
    with audit_cli_execution():
        run("SELECT 1 /* fb-self */")
    monkeypatch.undo()
    _replay()
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM query_logs")
        assert cur.fetchone()[0] == 1
