"""R7 PT sessions (docs/02 §5 R7, docs/04 K38): a PT_Package sale adds `sessions` to the
member's subscription that is Active today, in the same transaction as its payments row; a
used session takes one off (never below 0). Lock order users → member_subscriptions →
payments_and_pos (K33 (8)); fn_lazy_unfreeze before the subscription lock (K33 (10))."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.audit.transactions import audit_cli_execution
from apps.memberships.pt_sessions import PtSessionError, sell_pt_package, use_pt_session
from tests.memberships._concurrency import run_queued


def _logged_since(start: int) -> str:
    """SQL templates the audit wrapper wrote after query_id `start`."""
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql FROM query_logs WHERE query_id > %s", [start])
        return " ".join(row[0] for row in cur.fetchall())


def _last_log_id() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT coalesce(max(query_id), 0) FROM query_logs")
        return cur.fetchone()[0]


pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

BIG = 2**63
D = timedelta(days=1)


def _code(fn, **kw) -> str:
    with pytest.raises(PtSessionError) as info:
        fn(**kw)
    return info.value.code


def _one(sql: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchone()


def _remaining(sub) -> int:
    return _one(
        "SELECT remaining_pt_sessions FROM member_subscriptions WHERE subscription_id = %s",
        [sub.pk],
    )[0]


@pytest.fixture
def member(make_user):
    return make_user(RoleName.MEMBER)


@pytest.fixture
def staff(make_user):
    return make_user(RoleName.RECEPTIONIST)


@pytest.fixture
def sub(make_sub, member, today):
    return make_sub(today - 5 * D, today + 20 * D, member, remaining_pt_sessions=2)


def _sell(member, staff, **changes):
    args = {"member_id": member.pk, "sessions": 5, "amount": Decimal("750.00"),
            "payment_method": "Cash", "staff_id": staff.pk} | changes  # fmt: skip
    return args


# --- sell_pt_package ---------------------------------------------------------------------


def test_sale_adds_sessions_and_writes_the_payment(sub, member, staff):
    payment = sell_pt_package(**_sell(member, staff))
    assert _remaining(sub) == 7
    assert _one(
        "SELECT member_id, subscription_id, staff_id, transaction_type, item_description,"
        " amount, payment_method FROM payments_and_pos WHERE transaction_id = %s",
        [payment],
    ) == (member.pk, None, staff.pk, "PT_Package", "PT package", Decimal("750.00"), "Cash")


def test_sale_leaves_the_subscription_status(sub, member, staff):
    """Trigger 4 activates only Membership payments; a PT payment changes nothing else."""
    sell_pt_package(**_sell(member, staff))
    assert _one("SELECT status FROM member_subscriptions WHERE subscription_id = %s", [sub.pk]) == (
        "Active",
    )


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST])
def test_billing_staff_may_sell(sub, member, make_user, role):
    sell_pt_package(**_sell(member, make_user(role)))
    assert _remaining(sub) == 7


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.MEMBER])
def test_others_may_not_sell(sub, member, make_user, role):
    assert _code(sell_pt_package, **_sell(member, make_user(role))) == "staff_not_allowed"
    assert _remaining(sub) == 2


def test_inactive_staff(sub, member, staff):
    staff.is_active = False
    staff.save()
    assert _code(sell_pt_package, **_sell(member, staff)) == "staff_not_allowed"


def test_member_must_be_an_active_member(sub, member, staff, make_user):
    assert _code(sell_pt_package, **_sell(make_user(RoleName.TRAINER), staff)) == (
        "member_not_eligible"
    )
    member.is_active = False
    member.save()
    assert _code(sell_pt_package, **_sell(member, staff)) == "member_not_eligible"
    assert _remaining(sub) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "Pending"},
        {"status": "Expired"},
        {"status": "Cancelled"},
        {"start_offset": 1},  # starts tomorrow
        {"end_offset": -1},  # ended yesterday
    ],
)
def test_needs_a_subscription_active_today(make_sub, member, staff, today, fields):
    start = today + fields.pop("start_offset", -5) * D
    end = today + fields.pop("end_offset", 20) * D
    other = make_sub(start, end, member, **fields)
    assert _code(sell_pt_package, **_sell(member, staff)) == "no_active_subscription"
    assert _remaining(other) == 0
    assert _one("SELECT count(*) FROM payments_and_pos") == (0,)


def test_frozen_today_is_refused(make_sub, member, staff, today, make_user):
    """K12 / user decision: no sale on a frozen subscription."""
    frozen = make_sub(today - 5 * D, today + 30 * D, member, status="Frozen",
                      freeze_start_date=today - D, freeze_planned_end_date=today + 7 * D,
                      freeze_end_date=today + 7 * D,
                      frozen_by=make_user(RoleName.RECEPTIONIST))  # fmt: skip
    assert _code(sell_pt_package, **_sell(member, staff)) == "no_active_subscription"
    assert _remaining(frozen) == 0


def test_a_due_freeze_is_lifted_first(make_sub, member, staff, today, make_user):
    """K11/K33 (10): fn_lazy_unfreeze runs before the subscription is chosen."""
    due = make_sub(today - 20 * D, today + 30 * D, member, status="Frozen",
                   freeze_start_date=today - 10 * D, freeze_planned_end_date=today - D,
                   freeze_end_date=today - D,
                   frozen_by=make_user(RoleName.RECEPTIONIST))  # fmt: skip
    sell_pt_package(**_sell(member, staff, sessions=3))
    assert _one(
        "SELECT status, remaining_pt_sessions FROM member_subscriptions WHERE subscription_id = %s",
        [due.pk],
    ) == ("Active", 3)


def test_only_todays_period_gets_the_sessions(make_sub, member, staff, today, sub):
    """A renewal period (Pending, after today) is not touched (no carry-over, K38 (2))."""
    nxt = make_sub(today + 21 * D, today + 50 * D, member, status="Pending")
    sell_pt_package(**_sell(member, staff))
    assert (_remaining(sub), _remaining(nxt)) == (7, 0)


def test_sessions_must_fit_smallint(make_sub, member, staff, today):
    full = make_sub(today - D, today + D, member, remaining_pt_sessions=32760)
    sell_pt_package(**_sell(member, staff, sessions=7))
    assert _remaining(full) == 32767
    assert _code(sell_pt_package, **_sell(member, staff, sessions=1)) == "too_many_sessions"
    assert _remaining(full) == 32767
    assert _one("SELECT count(*) FROM payments_and_pos") == (1,)


def test_refusal_order(sub, member, staff, make_user):
    """staff → member → subscription."""
    args = _sell(member, staff, member_id=make_user(RoleName.TRAINER).pk,
                 staff_id=make_user(RoleName.MEMBER).pk)  # fmt: skip
    assert _code(sell_pt_package, **args) == "staff_not_allowed"
    args["staff_id"] = staff.pk
    assert _code(sell_pt_package, **args) == "member_not_eligible"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"sessions": 0}, "invalid_sessions"),
        ({"sessions": -1}, "invalid_sessions"),
        ({"sessions": 2**15}, "invalid_sessions"),
        ({"amount": Decimal("0")}, "invalid_amount"),
        ({"amount": Decimal("-1")}, "invalid_amount"),
        ({"amount": Decimal("1.005")}, "invalid_amount"),
        ({"amount": Decimal("100000000")}, "invalid_amount"),
        ({"amount": Decimal("NaN")}, "invalid_amount"),
        ({"payment_method": "Bitcoin"}, "invalid_payment_method"),
        ({"staff_id": BIG}, "staff_not_allowed"),
        ({"member_id": -BIG - 1}, "member_not_eligible"),
    ],
)
def test_sale_refusals_without_a_query(member, staff, changes, code):
    with CaptureQueriesContext(connection) as queries:
        assert _code(sell_pt_package, **_sell(member, staff, **changes)) == code
    assert queries.captured_queries == []


@pytest.mark.parametrize(
    "changes",
    [
        {"member_id": True},
        {"sessions": 5.0},
        {"amount": 750.0},
        {"amount": "750"},
        {"payment_method": None},
        {"staff_id": None},
    ],  # fmt: skip
)
def test_sale_type_errors(member, staff, changes):
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        sell_pt_package(**_sell(member, staff, **changes))
    assert queries.captured_queries == []


def test_sale_accepts_an_int_amount(sub, member, staff):
    sell_pt_package(**_sell(member, staff, amount=600))
    assert _one("SELECT amount FROM payments_and_pos") == (Decimal("600.00"),)


# --- use_pt_session ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "role", [RoleName.TRAINER, RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST]
)
def test_use_takes_one_off(sub, member, make_user, role):
    assert use_pt_session(member_id=member.pk, recorded_by_id=make_user(role).pk) == 1
    assert _remaining(sub) == 1


def test_use_until_none_left(sub, member, staff):
    assert use_pt_session(member_id=member.pk, recorded_by_id=staff.pk) == 1
    assert use_pt_session(member_id=member.pk, recorded_by_id=staff.pk) == 0
    assert _code(use_pt_session, member_id=member.pk,
                 recorded_by_id=staff.pk) == "no_pt_sessions_left"  # fmt: skip
    assert _remaining(sub) == 0


def test_member_may_not_record(sub, member, make_user):
    assert _code(use_pt_session, member_id=member.pk,
                 recorded_by_id=member.pk) == "recorder_not_allowed"  # fmt: skip
    inactive = make_user(RoleName.TRAINER)
    inactive.is_active = False
    inactive.save()
    assert _code(use_pt_session, member_id=member.pk,
                 recorded_by_id=inactive.pk) == "recorder_not_allowed"  # fmt: skip
    assert _remaining(sub) == 2


def test_use_needs_an_active_member_and_subscription(make_sub, member, staff, today, make_user):
    assert _code(use_pt_session, member_id=make_user(RoleName.TRAINER).pk,
                 recorded_by_id=staff.pk) == "member_not_eligible"  # fmt: skip
    make_sub(today - 5 * D, today + 20 * D, member, status="Frozen",
             freeze_start_date=today - D, freeze_planned_end_date=today + 7 * D,
             freeze_end_date=today + 7 * D, frozen_by=staff,
             remaining_pt_sessions=4)  # fmt: skip
    assert _code(use_pt_session, member_id=member.pk,
                 recorded_by_id=staff.pk) == "no_active_subscription"  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"member_id": BIG}, "member_not_eligible"),
        ({"recorded_by_id": -BIG - 1}, "recorder_not_allowed"),
    ],  # fmt: skip
)
def test_use_refusals_without_a_query(member, staff, changes, code):
    args = {"member_id": member.pk, "recorded_by_id": staff.pk} | changes
    with CaptureQueriesContext(connection) as queries:
        assert _code(use_pt_session, **args) == code
    assert queries.captured_queries == []


@pytest.mark.parametrize("changes", [{"member_id": "1"}, {"recorded_by_id": False}])
def test_use_type_errors(member, staff, changes):
    args = {"member_id": member.pk, "recorded_by_id": staff.pk} | changes
    with pytest.raises(TypeError):
        use_pt_session(**args)


@pytest.mark.django_db(
    transaction=True, databases=["default", "audit_log"]
)  # wrapper logs only outermost
def test_audit_log_holds_no_values(sub, member, staff):
    """Verify the operation was logged before checking that its values are absent."""
    start = _last_log_id()
    with audit_cli_execution():
        sell_pt_package(**_sell(member, staff, amount=Decimal("4711.00")))
    logged = _logged_since(start)
    assert "payments_and_pos" in logged  # the sale was really logged
    assert "4711" not in logged


# --- concurrency (≤ 2 extra connections) --------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_two_uses_of_the_last_session(make_sub, make_user, today):
    """The users lock serialises the member: one use wins, the other sees none left."""
    member, staff = make_user(RoleName.MEMBER), make_user(RoleName.RECEPTIONIST)
    last = make_sub(today - D, today + D, member, remaining_pt_sessions=1)

    def use():
        try:
            return use_pt_session(member_id=member.pk, recorded_by_id=staff.pk)
        except PtSessionError as exc:
            return exc.code

    results = run_queued(
        "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE",
        [member.pk],
        [use, use],
        "%FROM users%FOR NO KEY UPDATE%",
    )
    assert sorted(map(str, results)) == ["0", "no_pt_sessions_left"]
    assert _remaining(last) == 0
