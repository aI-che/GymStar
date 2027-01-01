"""Membership services (docs/04 K11, docs/02 R4): freeze and early unfreeze.

Each runs in its own audited_atomic() and locks the member's users row before any
subscription row (docs/04 K33 (8)). "Today" is always the SQL fn_local_today() (K15), so
the service and the database agree on the business day. The 7–30 day limit and the date
order are enforced only by the CHECK constraints on member_subscriptions (TXN-UC-05): the
service does not pre-validate them and turns the constraint violation into a
MembershipError whose __cause__ is the IntegrityError (the scope is rolled back).

`days` contract (docs/04 K29): a plain int, else TypeError before any query; every int
ends in success or MembershipError("invalid_duration"). Ints outside SQL integer are
refused without a query (the same answer the CHECK would give); a date overflow from a
huge in-range value is a DataError mapped to the same code.
"""

from django.db import DataError, IntegrityError, connection

from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError

from .models import SubscriptionStatus


class MembershipError(BusinessError):
    """A membership rule refused the operation; `code` is stable for callers and tests."""


# Lock order (docs/04 K33 (8)): the member's users row first, then subscription rows. A
# subscription's member_id never changes, so the subquery names the same member as _LOCK.
_LOCK_MEMBER_OF_SUBSCRIPTION = (
    "SELECT 1 FROM users WHERE user_id ="
    " (SELECT member_id FROM member_subscriptions WHERE subscription_id = %s)"
    " FOR NO KEY UPDATE"
)
_LOCK_MEMBER = "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE"
_LOCK = (
    "SELECT member_id, status, start_date, end_date, freeze_start_date, freeze_end_date,"
    " fn_local_today() FROM member_subscriptions WHERE subscription_id = %s FOR UPDATE"
)
# Another period-holding subscription of the member that the extended period would overlap.
_LATER_PERIOD = (
    "SELECT 1 FROM member_subscriptions"
    " WHERE member_id = %s AND subscription_id <> %s AND status IN ('Active', 'Frozen')"
    " AND daterange(start_date, end_date, '[]') && daterange(%s, %s + %s, '[]')"
)
# K11 "once": the conditional UPDATE is the real guard; 0 rows means it was frozen already.
_FREEZE = (
    "UPDATE member_subscriptions"
    " SET status = 'Frozen', freeze_start_date = fn_local_today(),"
    " freeze_planned_end_date = fn_local_today() + %s, freeze_end_date = fn_local_today() + %s,"
    " frozen_by_id = %s, end_date = end_date + %s"
    " WHERE subscription_id = %s AND status = 'Active' AND freeze_start_date IS NULL"
)
# A freeze whose real end has come: status only, end_date unchanged (K29 (5)).
_UNFREEZE_DUE = (
    "UPDATE member_subscriptions SET status = 'Active'"
    " WHERE subscription_id = %s AND status = 'Frozen' AND freeze_end_date <= fn_local_today()"
)
_UNFREEZE_EARLY = (
    "UPDATE member_subscriptions"
    " SET end_date = end_date - (freeze_end_date - fn_local_today()),"
    " freeze_end_date = fn_local_today(), status = 'Active'"
    " WHERE subscription_id = %s AND status = 'Frozen' AND freeze_end_date > fn_local_today()"
)


# Constraint violations that are business answers of a freeze, by constraint name.
# A negative `days` breaks several CHECKs at once and PostgreSQL reports one of them
# (end_after_start / freeze_dates_ordered before planned_7_30). On this path only `days` can
# break them: the row was valid before, end_date changes only by +days, the freeze starts
# today and the precondition guarantees start_date <= today.
_FREEZE_CONSTRAINT_CODES = {
    "member_subs_end_after_start": "invalid_duration",
    "member_subs_freeze_dates_ordered": "invalid_duration",
    "member_subs_freeze_planned_7_30_days": "invalid_duration",
    "member_subs_no_overlapping_period": "period_conflict",
}
_INT4 = range(-(2**31), 2**31)  # PostgreSQL integer: date + integer is the only date + int
_DATETIME_FIELD_OVERFLOW = "22008"  # "date out of range"


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.__cause__, "diag", None)
    return getattr(diag, "constraint_name", None)


def _lock(cur, subscription_id: int) -> tuple:
    """Member row, then the subscription row (K33 (8)); not_found if there is none."""
    cur.execute(_LOCK_MEMBER_OF_SUBSCRIPTION, [subscription_id])
    cur.execute(_LOCK, [subscription_id])
    row = cur.fetchone()
    if row is None:
        raise MembershipError("not_found", "Subscription does not exist.")
    return row


def _overlaps_next(cur, member_id, subscription_id, start, end, days: int) -> bool:
    cur.execute(_LATER_PERIOD, [member_id, subscription_id, start, end, days])
    return cur.fetchone() is not None


def freeze_subscription(subscription_id: int, days: int, actor_id: int) -> None:
    """Active → Frozen from today for `days` days; end_date moves out by `days` at once.

    Allowed once per subscription, only while it covers today (K11)."""
    if type(days) is not int:  # bool is an int subclass: excluded on purpose
        raise TypeError(f"days must be an int, not {type(days).__name__}")
    if days not in _INT4:
        raise MembershipError("invalid_duration", "The freeze length is out of range.")
    try:
        _freeze(subscription_id, days, actor_id)
    except IntegrityError as exc:
        code = _FREEZE_CONSTRAINT_CODES.get(_constraint_name(exc) or "")
        if code is None:
            raise
        raise MembershipError(code, "The database rejected the freeze.") from exc
    except DataError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != _DATETIME_FIELD_OVERFLOW:
            raise
        raise MembershipError("invalid_duration", "The freeze length is out of range.") from exc


def _freeze(subscription_id: int, days: int, actor_id: int) -> None:
    with audited_atomic(), connection.cursor() as cur:
        member_id, status, start, end, freeze_start, _, today = _lock(cur, subscription_id)
        if freeze_start is not None:
            raise MembershipError("already_frozen", "This subscription was frozen before.")
        if status != SubscriptionStatus.ACTIVE:
            raise MembershipError("not_active", "Only an Active subscription can be frozen.")
        if not start <= today <= end:
            raise MembershipError("not_current", "The subscription does not cover today.")
        # Only an extension can reach another period; for days <= 0 the CHECKs answer (and
        # daterange() itself would raise once end + days < start).
        if days > 0 and _overlaps_next(cur, member_id, subscription_id, start, end, days):
            raise MembershipError(
                "period_conflict", "Freezing would overlap the member's next subscription."
            )
        cur.execute(_FREEZE, [days, days, actor_id, days, subscription_id])
        if cur.rowcount != 1:
            raise MembershipError("already_frozen", "This subscription was frozen before.")


def unfreeze_subscription_early(subscription_id: int) -> None:
    """End a running freeze today; end_date gives back the unused days (K11).

    The freeze still counts as used and its dates stay on the row. A Frozen row whose real
    end has already come (not yet lazily unfrozen) gets the lazy result instead: status only,
    end_date unchanged (K29). Only this row: the member's other due freezes are left to the
    lazy paths and the daily command (K33 (10))."""
    with audited_atomic(), connection.cursor() as cur:
        _, status, _, _, _, freeze_end, today = _lock(cur, subscription_id)
        if status == SubscriptionStatus.FROZEN and freeze_end <= today:
            # Only this, already locked row: no lazy call under a row lock (K33 (10)).
            cur.execute(_UNFREEZE_DUE, [subscription_id])
            return
        cur.execute(_UNFREEZE_EARLY, [subscription_id])
        if cur.rowcount != 1:
            raise MembershipError("not_frozen", "The subscription has no running freeze.")


def _lazy(function_sql: str, member_id: int | None) -> int:
    """One member: lock its users row first (K33 (8)). None (the daily bulk run): no member
    lock; the function's UPDATE locks only subscription rows."""
    with audited_atomic(), connection.cursor() as cur:
        if member_id is not None:
            cur.execute(_LOCK_MEMBER, [member_id])
        cur.execute(function_sql, [member_id])
        return cur.fetchone()[0]


def lazy_unfreeze(member_id: int | None = None) -> int:
    """fn_lazy_unfreeze(): Frozen rows whose real end has come → Active. None = everyone."""
    return _lazy("SELECT fn_lazy_unfreeze(%s)", member_id)


def lazy_expire(member_id: int | None = None) -> int:
    """fn_lazy_expire(): Active rows past their end_date → Expired. None = everyone (K32)."""
    return _lazy("SELECT fn_lazy_expire(%s)", member_id)
