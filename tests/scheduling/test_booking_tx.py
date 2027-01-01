"""TXN-UC-02 acceptance (docs/11, row by row; K35 (6)). Real commits: transaction=True."""

import pytest
from django.db import connection

from apps.audit.sanitize import mask_literals
from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.scheduling.bookings import BookingError, book_class, cancel_booking
from tests.audit._audit import in_thread

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

# The PDF template (TXN-UC-02), verbatim; its 'Booked' literal is masked in the log.
BOOK_SQL = mask_literals(
    "INSERT INTO class_bookings (schedule_id, member_id, booking_status) VALUES (%s, %s, 'Booked')"
)
LOOKUP_SQL = (
    "SELECT booking_id, booking_status FROM class_bookings"
    " WHERE schedule_id = %s AND member_id = %s"
)
REBOOK_SQL = mask_literals(
    "UPDATE class_bookings SET booking_status = 'Booked'"
    " WHERE booking_id = %s AND booking_status = 'Cancelled'"
)
CANCEL_SQL = mask_literals(
    "UPDATE class_bookings SET booking_status = 'Cancelled'"
    " WHERE schedule_id = %s AND member_id = %s AND booking_status = 'Booked'"
)


def _logs() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql, param_count, tx_status FROM query_logs"
            " WHERE sanitized_sql NOT LIKE 'SAVEPOINT%%' AND sanitized_sql NOT LIKE 'RELEASE%%'"
            " ORDER BY query_id"
        )
        return cur.fetchall()


def _d2_holds() -> bool:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT count(*) FROM class_schedules c
               WHERE c.current_enrolled <> (SELECT count(*) FROM class_bookings b
                   WHERE b.schedule_id = c.schedule_id AND b.booking_status <> 'Cancelled')"""
        )
        return cur.fetchone()[0] == 0


def test_txn_uc_02_book_pending_then_committed(make_class, make_member):
    sid, member = make_class(), make_member()
    with audit_cli_execution(), audited_atomic():
        book_class(member.pk, sid)
        pending = in_thread(_logs)
    assert [r for r in pending if r[0] == BOOK_SQL] == [(BOOK_SQL, 2, "PENDING_TX")]
    assert {r[2] for r in pending} == {"PENDING_TX"}
    rows = _logs()
    assert [r[:2] for r in rows] == [(LOOKUP_SQL, 2), (BOOK_SQL, 2), (LOOKUP_SQL, 2)]
    assert {r[2] for r in rows} == {"COMMITTED"}  # Trigger 1/2's work: no rows of their own
    assert _d2_holds()


def test_txn_uc_02_refusal_is_error_and_the_rest_rolled_back(make_class, make_member):
    sid = make_class(max_participants=1)
    book_class(make_member().pk, sid)
    late = make_member()
    with audit_cli_execution(), pytest.raises(BookingError) as info:
        book_class(late.pk, sid)
    assert info.value.code == "class_full"
    assert _logs() == [(LOOKUP_SQL, 2, "ROLLED_BACK"), (BOOK_SQL, 2, "ERROR")]
    assert _d2_holds()


def test_txn_uc_02_cancel_and_rebook(make_class, make_member):
    sid, member = make_class(), make_member()
    book_class(member.pk, sid)
    with audit_cli_execution():
        cancel_booking(member.pk, sid)
        assert book_class(member.pk, sid)[1] is True
    rows = _logs()
    assert [r[:2] for r in rows] == [(CANCEL_SQL, 2), (LOOKUP_SQL, 2), (REBOOK_SQL, 1)]
    assert {r[2] for r in rows} == {"COMMITTED"}
    assert _d2_holds()


def test_logs_hold_no_values(make_class, make_member):
    sid, member = make_class(), make_member()
    with audit_cli_execution():
        book_class(member.pk, sid)
        cancel_booking(member.pk, sid)
    text = " ".join(r[0] for r in _logs()).replace("%s", "")
    assert str(member.pk) not in text and str(sid) not in text
