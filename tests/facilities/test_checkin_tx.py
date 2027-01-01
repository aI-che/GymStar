"""TXN-UC-04 acceptance (docs/11, row by row; docs/04 K33). Real commits: transaction=True."""

from datetime import timedelta

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.facilities.services import CheckinError, check_in
from apps.memberships.models import MemberSubscription
from tests.audit._audit import in_thread

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
QR_SQL = (
    "INSERT INTO attendance_checkins (member_id, checkin_time, access_method)"
    " VALUES (%s, %s, %s) RETURNING checkin_status"
)
DESK_SQL = (
    "INSERT INTO attendance_checkins (member_id, verified_by_id, checkin_time, access_method)"
    " VALUES (%s, %s, %s, %s) RETURNING checkin_status"
)


def _logs() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql, param_count, tx_status FROM query_logs ORDER BY query_id"
        )
        return cur.fetchall()


def _checkins() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute("SELECT member_id, checkin_status FROM attendance_checkins")
        return cur.fetchall()


def test_txn_uc_04_turnstile_scan(make_sub, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    with audit_cli_execution(), audited_atomic():
        result = check_in(sub.member_id, "QR_Pass")
        pending = in_thread(_logs)
    assert result.status == "Approved" and result.approved
    rows = _logs()
    assert [r for r in pending if "attendance_checkins" in r[0]] == [(QR_SQL, 3, "PENDING_TX")]
    assert {r[2] for r in pending} == {"PENDING_TX"}  # the SAVEPOINT rows of the nesting
    # The PDF template with 3 parameters; the trigger's work is not a row of its own.
    assert [r for r in rows if not r[0].startswith(("SAVEPOINT", "RELEASE"))] == [
        (QR_SQL, 3, "COMMITTED")
    ]
    assert {r[2] for r in rows} == {"COMMITTED"}


def test_txn_uc_04_rejection_and_expiry_are_committed(make_sub, today):
    sub = make_sub(today - 30 * D, today - D)
    with audit_cli_execution():
        assert check_in(sub.member_id, "RFID_Card").status == "Rejected_Expired"
    assert MemberSubscription.objects.get(pk=sub.pk).status == "Expired"  # not rolled back
    assert _checkins() == [(sub.member_id, "Rejected_Expired")]
    assert _logs() == [(QR_SQL, 3, "COMMITTED")]
    assert not any("member_subscriptions" in sql for sql, _, _ in _logs())


def test_txn_uc_04_log_has_no_values(make_sub, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    with audit_cli_execution():
        check_in(sub.member_id, "QR_Pass")
    [(sql, _, _)] = _logs()
    assert "%s" in sql and "QR_Pass" not in sql and "Approved" not in sql
    assert str(sub.member_id) not in sql.replace("%s", "")


def test_txn_uc_04_reception_desk_template(make_sub, make_user, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    staff = make_user(RoleName.RECEPTIONIST)
    with audit_cli_execution():
        check_in(sub.member_id, "Reception_Desk", staff.pk)
    rows = _logs()
    assert rows[-1] == (DESK_SQL, 4, "COMMITTED")  # recorded deviation (K33 (3))
    assert len(rows) == 2 and rows[0][1:] == (1, "COMMITTED")  # the verifier check
    assert {r[2] for r in rows} == {"COMMITTED"}


def test_unknown_member_writes_nothing(make_user):
    missing = make_user().pk + 10_000
    with audit_cli_execution(), pytest.raises(CheckinError) as info:
        check_in(missing, "QR_Pass")
    assert info.value.code == "member_not_found"
    assert _checkins() == []
    assert _logs() == [(QR_SQL, 3, "ROLLED_BACK")]  # the deferred FK failed the commit


def test_inactive_member_is_rejected_and_logged(make_sub, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    sub.member.is_active = False
    sub.member.save()
    with audit_cli_execution():
        assert check_in(sub.member_id, "QR_Pass").status == "Rejected_No_Sub"
    assert _checkins() == [(sub.member_id, "Rejected_No_Sub")]
