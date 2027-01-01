"""R7 PT sessions (docs/02 §5 R7; docs/04 K38, user decisions 2026-11-15). Each service runs
in its own audited_atomic().

- sell_pt_package(): billing staff (active Owner/Manager/Receptionist) sells `sessions` for
  `amount`; one payments_and_pos row (PT_Package, no subscription_id: CHECK
  payments_membership_iff_subscription) and remaining_pt_sessions += sessions on the
  member's subscription that is Active today, in one transaction.
- use_pt_session(): an active Trainer or billing staff records one used session;
  remaining_pt_sessions − 1, never below 0. Returns what is left.

SP 1 starts each period with plan.includes_pt_sessions; nothing carries over to a renewal
(K38 (2)). Lock order (K33 (8), (10)): the member's users row FOR NO KEY UPDATE →
fn_lazy_unfreeze(member) → the subscription row → payments_and_pos. Input contract (K32 (3)):
ids/counts plain ints, amount Decimal or int (no float), method str; else TypeError before
any query; out-of-range values are refused without a query.
"""

from decimal import Decimal

from django.db import connection

from apps.accounts.models import PaymentMethod
from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError


class PtSessionError(BusinessError):
    """A PT package sale or session use was refused."""


_BIGINT = range(-(2**63), 2**63)
_SESSIONS = range(1, 2**15)  # SMALLINT
_AMOUNT_MAX = Decimal("99999999.99")  # NUMERIC(10,2)
_SMALLINT_MAX = 2**15 - 1

_LOCK_MEMBER = (
    "SELECT u.is_active AND r.role_name = 'Member' FROM users u"
    " JOIN roles r ON r.role_id = u.role_id WHERE u.user_id = %s FOR NO KEY UPDATE OF u"
)
_CHECK_STAFF = (
    "SELECT EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active AND r.role_name = ANY(%s::text[]))"
)
_UNFREEZE = "SELECT fn_lazy_unfreeze(%s)"
_TODAYS_SUB = (
    "SELECT subscription_id, remaining_pt_sessions FROM member_subscriptions"
    " WHERE member_id = %s AND status = 'Active'"
    " AND start_date <= fn_local_today() AND end_date >= fn_local_today()"
    " ORDER BY subscription_id LIMIT 1 FOR NO KEY UPDATE"
)
_ADD = (
    "UPDATE member_subscriptions SET remaining_pt_sessions = remaining_pt_sessions + %s"
    " WHERE subscription_id = %s"
)
_TAKE_ONE = (
    "UPDATE member_subscriptions SET remaining_pt_sessions = remaining_pt_sessions - 1"
    " WHERE subscription_id = %s AND remaining_pt_sessions > 0"
    " RETURNING remaining_pt_sessions"
)
_PAYMENT = (
    "INSERT INTO payments_and_pos (member_id, subscription_id, staff_id, transaction_type,"
    " item_description, amount, payment_method)"
    " VALUES (%s, NULL, %s, 'PT_Package', 'PT package', %s, %s) RETURNING transaction_id"
)
_SELLERS = ["Owner", "Manager", "Receptionist"]
_RECORDERS = ["Owner", "Manager", "Receptionist", "Trainer"]


def _is_int(value: object) -> bool:
    return type(value) is int  # bool is an int subclass: excluded on purpose


def _amount_ok(value: Decimal | int) -> bool:
    number = Decimal(value)
    if not number.is_finite() or not Decimal(0) < number <= _AMOUNT_MAX:
        return False
    return number == number.quantize(Decimal("0.01"))


def _member_and_sub(cur, member_id: int, actor_id: int, roles: list[str], actor_code: str):
    """Shared start: actor check, member lock + check, lazy unfreeze, today's Active row."""
    cur.execute(_CHECK_STAFF, [actor_id, roles])
    if not cur.fetchone()[0]:
        raise PtSessionError(actor_code, "Not allowed.")
    cur.execute(_LOCK_MEMBER, [member_id])
    row = cur.fetchone()
    if row is None or not row[0]:
        raise PtSessionError("member_not_eligible", "No such active member.")
    cur.execute(_UNFREEZE, [member_id])
    cur.execute(_TODAYS_SUB, [member_id])
    sub = cur.fetchone()
    if sub is None:
        raise PtSessionError("no_active_subscription", "No subscription is active today.")
    return sub


def sell_pt_package(
    *, member_id: int, sessions: int, amount: Decimal | int, payment_method: str, staff_id: int
) -> int:
    """Sell a PT package; returns the payments_and_pos transaction_id."""
    if not (_is_int(member_id) and _is_int(sessions) and _is_int(staff_id)):
        raise TypeError("member_id, sessions and staff_id must be ints")
    if not (_is_int(amount) or type(amount) is Decimal):
        raise TypeError("amount must be a Decimal or int (not float)")
    if type(payment_method) is not str:
        raise TypeError("payment_method must be a str")
    if sessions not in _SESSIONS:
        raise PtSessionError("invalid_sessions", "1 to 32767 sessions.")
    if not _amount_ok(amount):
        raise PtSessionError("invalid_amount", "The amount is out of range.")
    if payment_method not in PaymentMethod.values:
        raise PtSessionError("invalid_payment_method", "Unknown payment method.")
    if staff_id not in _BIGINT:  # order: staff → member → subscription
        raise PtSessionError("staff_not_allowed", "Only billing staff.")
    if member_id not in _BIGINT:
        raise PtSessionError("member_not_eligible", "No such active member.")
    with audited_atomic(), connection.cursor() as cur:
        sub_id, remaining = _member_and_sub(cur, member_id, staff_id, _SELLERS,
                                            "staff_not_allowed")  # fmt: skip
        if remaining + sessions > _SMALLINT_MAX:
            raise PtSessionError("too_many_sessions", "Too many sessions on one period.")
        cur.execute(_ADD, [sessions, sub_id])
        cur.execute(_PAYMENT, [member_id, staff_id, Decimal(amount), payment_method])
        return cur.fetchone()[0]


def use_pt_session(*, member_id: int, recorded_by_id: int) -> int:
    """Record one used session; returns the sessions left on today's period."""
    if not (_is_int(member_id) and _is_int(recorded_by_id)):
        raise TypeError("member_id and recorded_by_id must be ints")
    if recorded_by_id not in _BIGINT:  # order: recorder → member → subscription
        raise PtSessionError("recorder_not_allowed", "Only a trainer or staff.")
    if member_id not in _BIGINT:
        raise PtSessionError("member_not_eligible", "No such active member.")
    with audited_atomic(), connection.cursor() as cur:
        sub_id, _ = _member_and_sub(cur, member_id, recorded_by_id, _RECORDERS,
                                    "recorder_not_allowed")  # fmt: skip
        cur.execute(_TAKE_ONE, [sub_id])
        row = cur.fetchone()
        if row is None:
            raise PtSessionError("no_pt_sessions_left", "No PT sessions left.")
        return row[0]
