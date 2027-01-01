"""Check-in service (TXN-UC-04; docs/04 K33 (3), (6), (7)).

`check_in()` sends one parameterised INSERT … RETURNING checkin_status in its own
audited_atomic(); Trigger 3 decides the status (and lazily unfreezes/expires the member's
subscriptions). A Rejected_* status is a result, not an error: the row and the lazy updates
are committed. The service never sends checkin_status.

It must be the outermost scope: the member FK is deferred, so an unknown member is detected
only at COMMIT (mapped to member_not_found); inside an outer scope the row, the lazy updates
and that check would all belong to the outer transaction.

Input contract: member_id an int, access_method a str, verified_by_id an int or None (bool
excluded), else TypeError before any query. Then, still without a query: unknown method →
invalid_access_method; ids outside BIGINT → member_not_found / staff_not_allowed;
Reception_Desk needs a verifier (verifier_required), QR_Pass/RFID_Card take none
(verifier_not_allowed). In the scope: the verifier must be an active Owner, Manager or
Receptionist (staff_not_allowed).
"""

from dataclasses import dataclass

from django.db import IntegrityError, connection
from django.utils import timezone

from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError

from .models import AccessMethod, CheckinStatus


class CheckinError(BusinessError):
    """The check-in was refused before a row could be written."""


@dataclass(frozen=True)
class CheckinResult:
    status: str
    approved: bool


ACCESS_METHODS = frozenset(AccessMethod.values)
_BIGINT = range(-(2**63), 2**63)
# The PDF template (TXN-UC-04) for turnstile scans, verbatim.
_INSERT = (
    "INSERT INTO attendance_checkins (member_id, checkin_time, access_method)"
    " VALUES (%s, %s, %s) RETURNING checkin_status"
)
# Reception desk: the same template plus verified_by_id (recorded deviation, K33 (3)).
_INSERT_VERIFIED = (
    "INSERT INTO attendance_checkins (member_id, verified_by_id, checkin_time, access_method)"
    " VALUES (%s, %s, %s, %s) RETURNING checkin_status"
)
_STAFF = (
    "SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active"
    " AND r.role_name IN ('Owner', 'Manager', 'Receptionist')"
)
# Django names a single-column FK "<table>_<column>_<hash>_fk_<target>"; the schema tests
# pin this prefix.
_MEMBER_FK_PREFIX = "attendance_checkins_member_id_"
_FOREIGN_KEY_VIOLATION = "23503"


def _is_int(value: object) -> bool:
    return type(value) is int  # bool is an int subclass: excluded on purpose


def _check_input(member_id, access_method, verified_by_id) -> None:
    if not _is_int(member_id):
        raise TypeError("member_id must be an int")
    if type(access_method) is not str:
        raise TypeError("access_method must be a str")
    if verified_by_id is not None and not _is_int(verified_by_id):
        raise TypeError("verified_by_id must be an int or None")
    if access_method not in ACCESS_METHODS:
        raise CheckinError("invalid_access_method", "Unknown access method.")
    if member_id not in _BIGINT:
        raise CheckinError("member_not_found", "No such member.")
    if access_method == AccessMethod.RECEPTION_DESK:
        if verified_by_id is None:
            raise CheckinError("verifier_required", "A desk check-in needs the staff member.")
    elif verified_by_id is not None:
        raise CheckinError("verifier_not_allowed", "A turnstile scan has no verifier.")
    if verified_by_id is not None and verified_by_id not in _BIGINT:
        raise CheckinError("staff_not_allowed", "No such staff member.")


def _is_member_fk_violation(exc: IntegrityError) -> bool:
    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    name = getattr(diag, "constraint_name", None) or ""
    return getattr(cause, "sqlstate", None) == _FOREIGN_KEY_VIOLATION and name.startswith(
        _MEMBER_FK_PREFIX
    )


def check_in(
    member_id: int, access_method: str, verified_by_id: int | None = None
) -> CheckinResult:
    """Record one check-in and return Trigger 3's decision."""
    _check_input(member_id, access_method, verified_by_id)
    now = timezone.now()
    try:
        with audited_atomic(), connection.cursor() as cur:
            if verified_by_id is None:
                cur.execute(_INSERT, [member_id, now, access_method])
            else:
                cur.execute(_STAFF, [verified_by_id])
                if cur.fetchone() is None:
                    raise CheckinError("staff_not_allowed", "No such staff member.")
                cur.execute(_INSERT_VERIFIED, [member_id, verified_by_id, now, access_method])
            status = cur.fetchone()[0]
    except IntegrityError as exc:
        if not _is_member_fk_violation(exc):
            raise
        raise CheckinError("member_not_found", "No such member.") from exc
    return CheckinResult(status, status == CheckinStatus.APPROVED)
