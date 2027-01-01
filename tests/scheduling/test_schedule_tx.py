"""Scheduling services under the audit subsystem (docs/04 K34 (3), (4), (9), (10)); real
commits and rollbacks: transaction=True."""

from datetime import time, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection

from apps.accounts.models import RoleName
from apps.audit.sanitize import mask_literals
from apps.audit.transactions import audit_cli_execution
from apps.scheduling.services import (
    SchedulingError,
    cancel_class,
    cancel_series,
    create_class,
    create_weekly_series,
)

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
W = timedelta(weeks=1)
CLASS_SQL = (
    "INSERT INTO class_schedules (trainer_id, room_id, class_title, category, schedule_date,"
    " start_time, end_time, max_participants) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
    " RETURNING schedule_id"
)
# Inline constants are masked like any literal ('WEEKLY' → '?'; apps/audit/sanitize.py).
WEEKLY_SQL = mask_literals(
    "INSERT INTO class_schedules (trainer_id, room_id, parent_schedule_id, class_title,"
    " category, schedule_date, start_time, end_time, max_participants, recurrence_rule)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'WEEKLY') RETURNING schedule_id"
)
ORDERED_LOCK = "ORDER BY schedule_id FOR NO KEY UPDATE"
# K34 (13): the create services queue on the room, then on the trainer, before inserting.
ROOM_LOCK_SQL = "SELECT 1 FROM rooms_facilities WHERE room_id = %s FOR NO KEY UPDATE"
TRAINER_LOCK_SQL = mask_literals(
    "SELECT u.is_active AND r.role_name = 'Trainer', %s::date + %s::time <= fn_local_now()"
    " FROM users u JOIN roles r ON r.role_id = u.role_id WHERE u.user_id = %s"
    " FOR NO KEY UPDATE OF u"
)


def _logs() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql, param_count, tx_status, tx_batch_uuid FROM query_logs"
            " WHERE sanitized_sql NOT LIKE 'SAVEPOINT%%' AND sanitized_sql NOT LIKE 'RELEASE%%'"
            " ORDER BY query_id"
        )
        return cur.fetchall()


def _count() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM class_schedules")
        return cur.fetchone()[0]


@pytest.fixture
def args(trainer, make_room, today):
    return {
        "trainer_id": trainer.pk,
        "room_id": make_room(capacity=20),
        "class_title": "Spin",
        "category": "Cardio",
        "schedule_date": today + 7 * D,
        "start_time": time(10),
        "end_time": time(11),
        "max_participants": 12,
    }


def test_create_class_is_one_committed_batch(args):
    with audit_cli_execution():
        create_class(**args)
    rows = _logs()
    assert [r[:3] for r in rows] == [
        (ROOM_LOCK_SQL, 1, "COMMITTED"),
        (TRAINER_LOCK_SQL, 3, "COMMITTED"),
        (CLASS_SQL, 8, "COMMITTED"),
    ]
    assert len({r[3] for r in rows}) == 1


def test_series_is_one_batch_of_inserts_in_date_order(args):
    with audit_cli_execution():
        ids = create_weekly_series(**args, weeks=3)
    rows = _logs()
    assert [r[0] for r in rows[:2]] == [ROOM_LOCK_SQL, TRAINER_LOCK_SQL]  # K34 (13) order
    assert [r[:3] for r in rows[2:]] == [(WEEKLY_SQL, 9, "COMMITTED")] * 3
    assert len({r[3] for r in rows}) == 1
    assert ids == sorted(ids)


def test_conflicting_week_rolls_the_whole_series_back(args, make_user, today):
    blocker = dict(
        args, trainer_id=make_user(RoleName.TRAINER).pk, schedule_date=today + 7 * D + 2 * W
    )
    with audit_cli_execution():
        create_class(**blocker)
        with pytest.raises(SchedulingError) as info:
            create_weekly_series(**args, weeks=4)  # the third week is taken
    assert info.value.code == "room_conflict"
    series = [r[:3] for r in _logs() if r[0] == WEEKLY_SQL]
    assert series == [
        (WEEKLY_SQL, 9, "ROLLED_BACK"),
        (WEEKLY_SQL, 9, "ROLLED_BACK"),
        (WEEKLY_SQL, 9, "ERROR"),
    ]
    assert _count() == 1


def test_trigger_refusal_is_logged_as_error(args, make_room):
    args["room_id"] = make_room(status="Closed")
    with audit_cli_execution(), pytest.raises(SchedulingError):
        create_class(**args)
    assert _logs()[-1][:3] == (CLASS_SQL, 8, "ERROR")
    assert {r[2] for r in _logs()[:-1]} == {"ROLLED_BACK"}
    assert _count() == 0


def test_logs_hold_no_values(args, trainer):
    args["class_title"], args["category"] = "Secret Title", "Hidden"
    with audit_cli_execution():
        ids = create_weekly_series(**args, weeks=2)
        cancel_class(ids[1])
        cancel_series(ids[0])
    text = " ".join(r[0] for r in _logs())
    for value in ("Secret Title", "Hidden", str(trainer.pk), str(args["schedule_date"])):
        assert value not in text


def test_cancel_class_locks_then_updates(args):
    sid = create_class(**args)
    with audit_cli_execution():
        cancel_class(sid)
    rows = _logs()
    assert [r[1:3] for r in rows] == [(1, "COMMITTED"), (1, "COMMITTED")]
    assert "FOR NO KEY UPDATE" in rows[0][0]
    assert rows[1][0] == "UPDATE class_schedules SET status = '?' WHERE schedule_id = %s"


def test_cancel_series_locks_rows_in_id_order(args):
    ids = create_weekly_series(**args, weeks=3)
    with audit_cli_execution():
        assert cancel_series(ids[1]) == 3
    rows = _logs()
    assert {r[2] for r in rows} == {"COMMITTED"}
    assert ORDERED_LOCK in rows[-1][0] and rows[-1][0].startswith("WITH")


def test_schedules_complete_command(args, make_class, today):
    """The boundary itself is pinned in test_schedule_services (local_clock needs a plain
    transaction, which audited_atomic() refuses); here: audit, output, past vs future."""
    ended = make_class(today - 3 * D)  # raw insert: the DB has no date rule (seed)
    future = create_class(**args)
    out = StringIO()
    call_command("schedules_complete", stdout=out)
    with connection.cursor() as cur:
        cur.execute("SELECT schedule_id, status FROM class_schedules ORDER BY schedule_id")
        assert cur.fetchall() == [(ended, "Completed"), (future, "Scheduled")]
    assert out.getvalue().strip() == "1 class(es) completed."
    [row] = [r for r in _logs() if "end_time <= fn_local_now()" in r[0]]
    assert ORDERED_LOCK in row[0] and row[1:3] == (0, "COMMITTED")
