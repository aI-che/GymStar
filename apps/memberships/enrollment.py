"""SP 1 callers (docs/04 K18, K19, K30, K32): enrolment/renewal, registration, auto-renewal.

Input contract (K32 (3)): ids are plain ints (bool excluded), the method a str, staff_id an
int or None, else TypeError before any query. Every well-typed input ends in success or a
MembershipError: ids outside BIGINT are refused without a query (PostgreSQL would not even
find the procedure), and a method outside PaymentMethod is refused without a query too (the
same enum the payments CHECK is generated from; the CHECK stays the last guard).
Refusals raised by SP 1 come as SQLSTATE GM001 (apps.core.errors); codes outside SP1_CODES
are re-raised unchanged.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from django.db import DatabaseError, IntegrityError, connection

from apps.accounts.models import PaymentMethod, User
from apps.audit.transactions import audited_atomic
from apps.core.errors import business_error_code

from .services import MembershipError

SP1_CODES = frozenset(
    {
        "member_not_found",
        "member_not_eligible",
        "plan_not_found",
        "plan_inactive",
        "staff_not_allowed",
        "online_cash_not_allowed",
    }
)
PAYMENT_METHODS = frozenset(PaymentMethod.values)
_BIGINT = range(-(2**63), 2**63)
_CALL = "CALL sp_enroll_or_renew_member(%s, %s, %s, %s)"
_CONSTRAINT_CODES = {
    "payments_method_valid": "invalid_payment_method",
    "users_email_lower_uniq": "email_taken",
}


def _is_int(value: object) -> bool:
    return type(value) is int  # bool is an int subclass: excluded on purpose


def _check_input(member_id, plan_id, payment_method, staff_id) -> None:
    if not (_is_int(member_id) and _is_int(plan_id)):
        raise TypeError("member_id and plan_id must be ints")
    if type(payment_method) is not str:
        raise TypeError("payment_method must be a str")
    if staff_id is not None and not _is_int(staff_id):
        raise TypeError("staff_id must be an int or None")
    for value, code in ((member_id, "member_not_found"), (plan_id, "plan_not_found")):
        if value not in _BIGINT:
            raise MembershipError(code, "No such row.")
    if staff_id is not None and staff_id not in _BIGINT:
        raise MembershipError("staff_not_allowed", "No such staff member.")
    if payment_method not in PAYMENT_METHODS:
        raise MembershipError("invalid_payment_method", "Unknown payment method.")


@contextmanager
def _business_errors() -> Iterator[None]:
    """Outside the audited scope: turn known refusals into MembershipError."""
    try:
        yield
    except IntegrityError as exc:
        diag = getattr(exc.__cause__, "diag", None)
        code = _CONSTRAINT_CODES.get(getattr(diag, "constraint_name", None) or "")
        if code is None:
            raise
        raise MembershipError(code, "The database rejected the request.") from exc
    except DatabaseError as exc:
        code = business_error_code(exc)
        if code not in SP1_CODES:
            raise
        raise MembershipError(code, "The enrolment was refused.") from exc


def _call_sp1(cur, member_id: int, plan_id: int, payment_method: str, staff_id) -> int:
    cur.execute(_CALL, [member_id, plan_id, payment_method, staff_id])
    return cur.fetchone()[0]


def enroll_or_renew_member(
    member_id: int, plan_id: int, payment_method: str, staff_id: int | None = None
) -> int:
    """SP 1 in its own audited scope; returns the new subscription_id (Active via Trigger 4).

    staff_id None = online purchase (K18)."""
    _check_input(member_id, plan_id, payment_method, staff_id)
    with _business_errors(), audited_atomic(), connection.cursor() as cur:
        return _call_sp1(cur, member_id, plan_id, payment_method, staff_id)


def register_member_and_enroll(
    *,
    email: str,
    password: str,
    first_name: str,
    last_name: str,
    phone: str | None = None,
    gender: str | None = None,
    birth_date: date | None = None,
    emergency_contact_name: str | None = None,
    emergency_contact_phone: str | None = None,
    preferred_payment_method: str | None = None,
    plan_id: int,
    payment_method: str,
    staff_id: int | None = None,
) -> tuple[int, int]:
    """TXN-UC-01: users INSERT (role always Member) + SP 1 in one audited scope.

    Only these named fields exist: role, is_active and other columns cannot be passed in.
    Minimum rule (K32 (3)): email and password are non-empty strs (TypeError /
    email_required / password_required, before any query); the policy is card L's.
    Returns (user_id, subscription_id); on any refusal neither row remains."""
    if type(email) is not str or type(password) is not str:
        raise TypeError("email and password must be strs")
    if not email:
        raise MembershipError("email_required", "An e-mail address is required.")
    if not password:
        raise MembershipError("password_required", "A password is required.")
    _check_input(0, plan_id, payment_method, staff_id)
    with _business_errors(), audited_atomic(), connection.cursor() as cur:
        user = User.objects.create_user(  # create_user always picks the Member role (K18)
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            phone=phone,
            gender=gender,
            birth_date=birth_date,
            emergency_contact_name=emergency_contact_name,
            emergency_contact_phone=emergency_contact_phone,
            preferred_payment_method=preferred_payment_method,
        )
        return user.pk, _call_sp1(cur, user.pk, plan_id, payment_method, staff_id)


# --- renew_subscriptions (K19, K32 (6)) -------------------------------------------------

_DUE_CONDITION = (
    " s.status = 'Active' AND s.auto_renew AND s.end_date <= fn_local_today()"
    " AND NOT EXISTS (SELECT 1 FROM member_subscriptions n"
    " WHERE n.member_id = s.member_id AND n.start_date > s.end_date"
    " AND n.status IN ('Active', 'Frozen', 'Pending'))"
)
_DUE = (
    "SELECT s.subscription_id, s.member_id FROM member_subscriptions s WHERE"  # noqa: S608
    + _DUE_CONDITION
    + " ORDER BY s.subscription_id"
)
_STILL_DUE = (
    "SELECT s.plan_id FROM member_subscriptions s"  # noqa: S608
    " WHERE s.subscription_id = %s AND s.member_id = %s AND" + _DUE_CONDITION
)
_LOCK_MEMBER = "SELECT preferred_payment_method FROM users WHERE user_id = %s FOR NO KEY UPDATE"
_KEEP_RENEWING = "UPDATE member_subscriptions SET auto_renew = true WHERE subscription_id = %s"
_ONLINE_METHODS = frozenset({PaymentMethod.CREDIT_CARD, PaymentMethod.TRANSFER})


def due_subscriptions() -> list[tuple[int, int]]:
    """(subscription_id, member_id) of every subscription renew_subscriptions would renew."""
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_DUE)
        return cur.fetchall()


def renew_subscription(subscription_id: int, member_id: int) -> int | None:
    """Renew one due subscription in its own audited scope; None if no longer due.

    The member row is locked first and the selection re-checked under that lock, so a
    concurrent run or a manual purchase never gets a second period on top (K32 (6)). A
    subscription that does not belong to `member_id` is never due: nothing is written."""
    with _business_errors(), audited_atomic(), connection.cursor() as cur:
        cur.execute(_LOCK_MEMBER, [member_id])
        row = cur.fetchone()
        cur.execute(_STILL_DUE, [subscription_id, member_id])  # the pair must match
        due = cur.fetchone()
        if row is None or due is None:
            return None
        preferred = row[0]
        method = preferred if preferred in _ONLINE_METHODS else PaymentMethod.CREDIT_CARD
        new_id = _call_sp1(cur, member_id, due[0], method, None)
        cur.execute(_KEEP_RENEWING, [new_id])
        return new_id
