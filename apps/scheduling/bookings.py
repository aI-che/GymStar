"""Class booking services (TXN-UC-02; docs/04 K35 (6), (7); R2). Each runs in its own
audited_atomic() and writes one booking row. Trigger 1 decides eligibility and transitions,
Trigger 2 keeps current_enrolled (D2); a Trigger 1 refusal comes back as a BookingError
with the trigger's code.

- book_class(): no row → the PDF INSERT; a Cancelled row → conditional UPDATE back to
  Booked (CON-BR-04, the same row); any other row (or a lost UNIQUE race) → already_booked.
- cancel_booking(): Booked → Cancelled (Trigger 1 refuses after the start, R2).
- mark_attendance(): Attended / No_Show by the class's trainer or an active Owner/Manager,
  after the start, not for a cancelled class; touches only the booking row (no class lock).

Input contract (K32 (3)): ids plain ints (bool excluded), `attended` a bool; else TypeError
before any query. Ids outside BIGINT are refused without a query with the not-found code of
that argument. Lock order (K35 (7)): booking row → class_schedules → users →
member_subscriptions; a service never locks another booking row after a class row.
"""

from typing import NamedTuple

from django.db import DatabaseError, IntegrityError, connection

from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError, business_error_code


class BookingError(BusinessError):
    """A booking, cancellation or attendance mark was refused."""


class BookingResult(NamedTuple):
    booking_id: int
    rebooked: bool  # True: a Cancelled place was taken again (same row)


TRIGGER_1_CODES = frozenset(
    {
        "booking_key_immutable",
        "attendance_final",
        "invalid_transition",
        "class_not_found",
        "class_not_scheduled",
        "class_already_started",
        "member_not_found",
        "member_not_eligible",
        "no_active_subscription",
        "weekly_quota_reached",
        "class_full",
        "cancel_after_start",
    }
)
_BIGINT = range(-(2**63), 2**63)
_UNIQUE_BOOKING = "class_bookings_schedule_member_key"

_LOOKUP = (
    "SELECT booking_id, booking_status FROM class_bookings"
    " WHERE schedule_id = %s AND member_id = %s"
)
# The PDF template (TXN-UC-02), verbatim (param_count 2); the id is read back by _LOOKUP.
_BOOK = (
    "INSERT INTO class_bookings (schedule_id, member_id, booking_status) VALUES (%s, %s, 'Booked')"
)
_REBOOK = (
    "UPDATE class_bookings SET booking_status = 'Booked'"
    " WHERE booking_id = %s AND booking_status = 'Cancelled'"
)
_CANCEL = (
    "UPDATE class_bookings SET booking_status = 'Cancelled'"
    " WHERE schedule_id = %s AND member_id = %s AND booking_status = 'Booked'"
)
# No lock: the class row is only read (attendance must not queue behind bookings).
_CHECK_MARK = (
    "SELECT c.status, c.schedule_date + c.start_time <= fn_local_now(),"
    " EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active"
    " AND (u.user_id = c.trainer_id OR r.role_name IN ('Owner', 'Manager')))"
    " FROM class_schedules c WHERE c.schedule_id = %s"
)
_MARK = (
    "UPDATE class_bookings SET booking_status = %s,"
    " checked_in_at = CASE WHEN %s THEN COALESCE(checked_in_at, now()) END"
    " WHERE schedule_id = %s AND member_id = %s AND booking_status <> 'Cancelled'"
)


def _is_int(value: object) -> bool:
    return type(value) is int  # bool is an int subclass: excluded on purpose


def _check_ids(*pairs: tuple[object, str]) -> None:
    if not all(_is_int(value) for value, _ in pairs):
        raise TypeError("ids must be ints")
    for value, code in pairs:
        if value not in _BIGINT:
            raise BookingError(code, "No such row.")


def _as_booking_error(exc: DatabaseError) -> BookingError | None:
    code = business_error_code(exc)
    if code in TRIGGER_1_CODES:
        return BookingError(code, "The booking was refused.")
    name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
    if isinstance(exc, IntegrityError) and name == _UNIQUE_BOOKING:
        return BookingError("already_booked", "The member already has this class.")
    return None


def book_class(member_id: int, schedule_id: int) -> BookingResult:
    """Book a place (or take a cancelled place again); returns (booking_id, rebooked)."""
    _check_ids((member_id, "member_not_found"), (schedule_id, "class_not_found"))
    try:
        with audited_atomic(), connection.cursor() as cur:
            cur.execute(_LOOKUP, [schedule_id, member_id])
            row = cur.fetchone()
            if row is None:
                cur.execute(_BOOK, [schedule_id, member_id])
                cur.execute(_LOOKUP, [schedule_id, member_id])
                return BookingResult(cur.fetchone()[0], False)
            booking_id, status = row
            if status == "Cancelled":
                cur.execute(_REBOOK, [booking_id])
                if cur.rowcount == 1:
                    return BookingResult(booking_id, True)
            raise BookingError("already_booked", "The member already has this class.")
    except DatabaseError as exc:
        error = _as_booking_error(exc)
        if error is None:
            raise
        raise error from exc


def cancel_booking(member_id: int, schedule_id: int) -> None:
    """Booked → Cancelled, only before the class starts (R2)."""
    _check_ids((member_id, "not_booked"), (schedule_id, "not_booked"))
    try:
        with audited_atomic(), connection.cursor() as cur:
            cur.execute(_CANCEL, [schedule_id, member_id])
            if cur.rowcount == 0:
                raise BookingError("not_booked", "No booked place to cancel.")
    except DatabaseError as exc:
        error = _as_booking_error(exc)
        if error is None:
            raise
        raise error from exc


def mark_attendance(schedule_id: int, member_id: int, attended: bool, marked_by_id: int) -> None:
    """Mark a live booking Attended (checked_in_at kept from the first mark) or No_Show."""
    _check_ids(
        (schedule_id, "class_not_found"),
        (member_id, "not_booked"),
        (marked_by_id, "marker_not_allowed"),
    )
    if type(attended) is not bool:
        raise TypeError("attended must be a bool")
    try:
        with audited_atomic(), connection.cursor() as cur:
            cur.execute(_CHECK_MARK, [marked_by_id, schedule_id])
            row = cur.fetchone()
            if row is None:
                raise BookingError("class_not_found", "No such class.")
            status, started, allowed = row
            if not allowed:
                raise BookingError("marker_not_allowed", "Only the trainer or a manager.")
            if not started:
                raise BookingError("class_not_started", "The class has not started yet.")
            if status == "Cancelled":
                raise BookingError("class_not_scheduled", "The class was cancelled.")
            new_status = "Attended" if attended else "No_Show"
            cur.execute(_MARK, [new_status, attended, schedule_id, member_id])
            if cur.rowcount == 0:
                raise BookingError("not_booked", "The member has no place in this class.")
    except DatabaseError as exc:
        error = _as_booking_error(exc)
        if error is None:
            raise
        raise error from exc
