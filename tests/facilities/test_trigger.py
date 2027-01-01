"""Trigger 3 trg_validate_checkin_membership (docs/02 §3, docs/04 K17, K33 (4)–(5)).

BEFORE INSERT on attendance_checkins: lazy unfreeze → lazy expiry → inactive member →
Active covering today → Frozen covering today → the latest-started non-Pending row. It never
raises, and it always overwrites checkin_status. Raw SQL on purpose (the trigger is the
rule, the service only calls it)."""

from datetime import date, timedelta

import pytest
from django.db import IntegrityError, connection

from apps.accounts.models import RoleName
from apps.memberships.models import MemberSubscription
from apps.memberships.services import unfreeze_subscription_early
from tests._clock import local_clock
from tests.accounts._db import rejected, savepoint
from tests.audit._audit import in_thread

from ._db import scan

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def status_of(sub) -> str:
    return MemberSubscription.objects.get(pk=sub.pk).status


def _checkin_rows(member_id: int) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT checkin_status, access_method FROM attendance_checkins"
            " WHERE member_id = %s ORDER BY checkin_id",
            [member_id],
        )
        return cur.fetchall()


# --- catalog ------------------------------------------------------------------------------


def test_trigger_definition():
    with connection.cursor() as cur:
        cur.execute(
            """SELECT pg_get_triggerdef(oid) FROM pg_trigger
               WHERE tgname = 'trg_validate_checkin_membership'
                 AND tgrelid = 'attendance_checkins'::regclass"""
        )
        [(definition,)] = cur.fetchall()
    assert "BEFORE INSERT ON public.attendance_checkins FOR EACH ROW" in definition
    assert definition.endswith("EXECUTE FUNCTION fn_validate_checkin_membership()")


def test_trigger_function_is_security_invoker():
    with connection.cursor() as cur:
        cur.execute(
            "SELECT prosecdef, prorettype::regtype::text FROM pg_proc"
            " WHERE oid = 'fn_validate_checkin_membership()'::regprocedure"
        )
        assert cur.fetchall() == [(False, "trigger")]


# --- one test per state (TXN-UC-04) -----------------------------------------------------


@pytest.mark.parametrize(("start", "end"), [(0, 30), (-30, 0), (-10, 10)])  # first/last/mid
def test_active_subscription_covering_today_is_approved(make_sub, today, start, end):
    sub = make_sub(today + start * D, today + end * D)
    assert scan(sub.member_id) == "Approved"  # end_date inclusive (K16)
    assert status_of(sub) == "Active"


def test_expired_subscription_is_expired_and_rejected(make_sub, today):
    sub = make_sub(today - 30 * D, today - D)  # still Active, ended yesterday
    assert scan(sub.member_id) == "Rejected_Expired"
    assert status_of(sub) == "Expired"  # lazy expiry (PDF Trigger 3)


def test_stored_expired_subscription_is_rejected(make_sub, today):
    sub = make_sub(today - 30 * D, today - D, status="Expired")
    assert scan(sub.member_id) == "Rejected_Expired"


def test_running_freeze_is_rejected(make_sub, frozen, today):
    sub = make_sub(today - 10 * D, today + 30 * D, **frozen(-2, 5))
    assert scan(sub.member_id) == "Rejected_Frozen"  # CON-BR-03, K12
    assert status_of(sub) == "Frozen"


def test_freeze_end_day_unfreezes_and_approves(make_sub, frozen, today):
    """K11: the real end day is Active again (lazy unfreeze inside the trigger)."""
    sub = make_sub(today - 10 * D, today + 30 * D, **frozen(-7, 0))
    assert scan(sub.member_id) == "Approved"
    assert status_of(sub) == "Active"


def test_same_day_early_unfreeze_then_check_in_is_approved(make_sub, frozen, today):
    sub = make_sub(today - 10 * D, today + 30 * D, **frozen(-2, 5))
    unfreeze_subscription_early(sub.pk)
    assert scan(sub.member_id) == "Approved"


def test_cancelled_subscription_is_rejected(make_sub, today):
    sub = make_sub(today - 10 * D, today + 20 * D, status="Cancelled")
    assert scan(sub.member_id) == "Rejected_Cancelled"


def test_member_without_subscription_is_rejected(make_user):
    assert scan(make_user().pk) == "Rejected_No_Sub"


@pytest.mark.parametrize(
    ("start", "end", "status"),
    [(0, 30, "Pending"), (-5, 25, "Pending"), (1, 31, "Active"), (5, 35, "Cancelled")],
)
def test_pending_or_not_yet_started_is_no_subscription(make_sub, today, start, end, status):
    sub = make_sub(today + start * D, today + end * D, status=status)
    assert scan(sub.member_id) == "Rejected_No_Sub"


def test_inactive_member_is_rejected_even_with_an_active_subscription(make_sub, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    sub.member.is_active = False
    sub.member.save()
    assert scan(sub.member_id) == "Rejected_No_Sub"  # R6


def test_inactive_member_is_still_expired_lazily(make_sub, today):
    """The lazy functions run before the inactive check (K33 (5))."""
    sub = make_sub(today - 30 * D, today - D)
    sub.member.is_active = False
    sub.member.save()
    assert scan(sub.member_id) == "Rejected_No_Sub"
    assert status_of(sub) == "Expired"


@pytest.mark.parametrize("role", [RoleName.RECEPTIONIST, RoleName.TRAINER, RoleName.OWNER])
def test_non_member_user_has_no_subscription(make_user, role):
    assert scan(make_user(role).pk) == "Rejected_No_Sub"


# --- P1: a period-holding row covering today decides first (K33 (5) d1/d2/e) -------------


@pytest.mark.parametrize("later", ["Cancelled", "Expired"])
def test_later_cancelled_or_expired_does_not_hide_an_older_active(
    make_sub, make_user, today, later
):
    member = make_user()
    make_sub(today - 20 * D, today + 10 * D, member)  # Active, covers today
    make_sub(today - 5 * D, today + 25 * D, member, status=later)  # started later
    assert scan(member.pk) == "Approved"


@pytest.mark.parametrize("later", ["Cancelled", "Expired"])
def test_later_cancelled_or_expired_does_not_hide_an_older_freeze(
    make_sub, make_user, frozen, today, later
):
    member = make_user()
    make_sub(today - 20 * D, today + 10 * D, member, **frozen(-2, 5))
    make_sub(today - 5 * D, today + 25 * D, member, status=later)
    assert scan(member.pk) == "Rejected_Frozen"


def test_older_active_that_just_ended_is_expired_and_the_latest_decides(make_sub, make_user, today):
    member = make_user()
    old = make_sub(today - 30 * D, today - D, member)  # Active, ended yesterday
    make_sub(today - 5 * D, today + 25 * D, member, status="Cancelled")
    assert scan(member.pk) == "Rejected_Cancelled"
    assert status_of(old) == "Expired"


def test_latest_expired_decides_when_nothing_covers_today(make_sub, make_user, today):
    member = make_user()
    make_sub(today - 60 * D, today - 40 * D, member, status="Cancelled")
    make_sub(today - 30 * D, today - D, member, status="Expired")
    assert scan(member.pk) == "Rejected_Expired"


def test_expired_then_later_started_cancelled(make_sub, make_user, today):
    member = make_user()
    make_sub(today - 60 * D, today - 31 * D, member, status="Expired")
    make_sub(today - 30 * D, today - D, member, status="Cancelled")
    assert scan(member.pk) == "Rejected_Cancelled"


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [("Expired", "Cancelled", "Rejected_Cancelled"), ("Cancelled", "Expired", "Rejected_Expired")],
)
def test_same_start_date_tie_goes_to_the_newer_row(
    make_sub, make_user, today, first, second, expected
):
    member = make_user()
    make_sub(today - 30 * D, today - D, member, status=first)
    make_sub(today - 30 * D, today - 2 * D, member, status=second)  # higher subscription_id
    assert scan(member.pk) == expected


@pytest.mark.parametrize("renewal", ["Active", "Pending"])
def test_future_renewal_does_not_shadow_today(make_sub, make_user, today, renewal):
    """K17 / TXN-UC-04: a renewal bought in advance starts later; today is still valid."""
    member = make_user()
    make_sub(today - 20 * D, today + 10 * D, member)
    make_sub(today + 11 * D, today + 41 * D, member, status=renewal)
    assert scan(member.pk) == "Approved"


def test_renewal_starting_today_after_yesterdays_end(make_sub, make_user, today):
    member = make_user()
    old = make_sub(today - 30 * D, today - D, member)
    make_sub(today, today + 30 * D, member)
    assert scan(member.pk) == "Approved"
    assert status_of(old) == "Expired"


# --- the status is always the trigger's (K33 (4)) ------------------------------------------


@pytest.mark.parametrize("given", ["Approved", "Rejected_Frozen", "not-a-status"])
def test_given_checkin_status_is_overwritten(make_user, given):
    assert scan(make_user().pk, checkin_status=given) == "Rejected_No_Sub"


def test_given_status_cannot_reject_a_valid_member(make_sub, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    assert scan(sub.member_id, checkin_status="Rejected_Cancelled") == "Approved"


def test_checkin_time_is_not_touched(make_user):
    member = make_user()
    scan(member.pk, checkin_time="2026-03-01 08:15:00+00")
    with connection.cursor() as cur:
        cur.execute(
            "SELECT checkin_time = '2026-03-01 08:15:00+00'::timestamptz"
            " FROM attendance_checkins WHERE member_id = %s",
            [member.pk],
        )
        assert cur.fetchone() == (True,)


# --- scope and edge cases --------------------------------------------------------------


def test_other_members_are_untouched(make_sub, make_user, frozen, today):
    expired_other = make_sub(today - 30 * D, today - D)
    frozen_other = make_sub(today - 10 * D, today + 30 * D, **frozen(-7, 0))
    scan(make_user().pk)
    assert status_of(expired_other) == "Active"
    assert status_of(frozen_other) == "Frozen"


def test_null_member_is_rejected_by_not_null():
    with rejected('null value in column "member_id"'):
        scan(None)


def test_unknown_member_is_rejected_by_the_foreign_key(make_user):
    """The trigger does not raise; the (deferred) FK is the guard."""
    missing = make_user().pk + 10_000
    with pytest.raises(IntegrityError, match="attendance_checkins_member_id"), savepoint():
        scan(missing)
        with connection.cursor() as cur:
            cur.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_multi_row_insert_decides_each_row(make_sub, make_user, frozen, today):
    approved = make_sub(today - 5 * D, today + 25 * D).member_id
    expired = make_sub(today - 30 * D, today - D).member_id
    frozen_member = make_sub(today - 10 * D, today + 30 * D, **frozen(-2, 5)).member_id
    nobody = make_user().pk
    with connection.cursor() as cur:
        cur.execute(
            """INSERT INTO attendance_checkins (member_id, access_method)
               SELECT m, 'RFID_Card' FROM unnest(%s::bigint[]) AS m
               RETURNING member_id, checkin_status""",
            [[approved, expired, frozen_member, nobody]],
        )
        assert dict(cur.fetchall()) == {
            approved: "Approved",
            expired: "Rejected_Expired",
            frozen_member: "Rejected_Frozen",
            nobody: "Rejected_No_Sub",
        }


def test_every_scan_is_its_own_row(make_sub, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    scan(sub.member_id)
    scan(sub.member_id, access_method="RFID_Card")
    assert _checkin_rows(sub.member_id) == [("Approved", "QR_Pass"), ("Approved", "RFID_Card")]


@pytest.mark.django_db(transaction=True)
def test_rejected_row_and_expiry_are_committed(make_sub, today):
    """No RAISE: in autocommit the rejected check-in and the Expired update both persist."""
    sub = make_sub(today - 30 * D, today - D)
    assert scan(sub.member_id) == "Rejected_Expired"

    def seen_elsewhere() -> tuple:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT (SELECT status FROM member_subscriptions WHERE subscription_id = %s),"
                " (SELECT array_agg(checkin_status) FROM attendance_checkins"
                "  WHERE member_id = %s)",
                [sub.pk, sub.member_id],
            )
            return cur.fetchone()

    assert in_thread(seen_elsewhere) == ("Expired", ["Rejected_Expired"])


# --- 00:30 Istanbul = 21:30 UTC of the previous day (K15, TXN-UC-04) ---------------------

AT_0030 = "2026-01-31 21:30:00+00"  # 1 Feb 2026 00:30 Europe/Istanbul
FEB_1, JAN_31 = date(2026, 2, 1), date(2026, 1, 31)


def test_the_clock_helper_moves_the_local_day():
    with local_clock(AT_0030), connection.cursor() as cur:
        cur.execute("SELECT fn_local_today(), now()::date")
        assert cur.fetchone() == (FEB_1, JAN_31)  # the session itself is UTC


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 1, 2), FEB_1, "Approved"),  # end_date day, though UTC is still 31 Jan
        (FEB_1, date(2026, 3, 3), "Approved"),  # starts today, UTC would call it future
        (date(2026, 1, 1), JAN_31, "Rejected_Expired"),  # ended "yesterday" locally
    ],
)
def test_today_is_the_local_day_at_0030(make_sub, start, end, expected):
    sub = make_sub(start, end)
    with local_clock(AT_0030):
        assert scan(sub.member_id) == expected
    assert status_of(sub) == ("Expired" if expected == "Rejected_Expired" else "Active")


def test_freeze_ending_on_the_local_day_is_approved_at_0030(make_sub, make_user):
    sub = make_sub(
        date(2026, 1, 1),
        date(2026, 3, 1),
        status="Frozen",
        freeze_start_date=date(2026, 1, 20),
        freeze_planned_end_date=FEB_1,
        freeze_end_date=FEB_1,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    with local_clock(AT_0030):
        assert scan(sub.member_id) == "Approved"
    assert status_of(sub) == "Active"


# --- decision boundaries ---------------------------------------------------


def test_frozen_since_its_first_day_is_rejected_frozen(make_sub, frozen, today):
    """T1: d2 includes start_date = today (subscribed and frozen the same day)."""
    sub = make_sub(today, today + 30 * D, **frozen(0, 7))
    assert scan(sub.member_id) == "Rejected_Frozen"


def test_frozen_on_its_last_day_beats_a_later_cancelled(make_sub, make_user, frozen, today):
    """T1: d2 includes end_date = today (raw data: the freeze still runs past end_date)."""
    member = make_user()
    make_sub(today - 10 * D, today, member, **frozen(-2, 5))
    make_sub(today - D, today + 29 * D, member, status="Cancelled")
    assert scan(member.pk) == "Rejected_Frozen"


@pytest.mark.parametrize(
    ("old", "expected"), [("Expired", "Rejected_Expired"), ("Cancelled", "Rejected_Cancelled")]
)
@pytest.mark.parametrize("pending_start", [0, -5])
def test_pending_does_not_shadow_the_reason(
    make_sub, make_user, today, old, expected, pending_start
):
    """T2: a Pending row that started today or earlier is skipped in step (e)."""
    member = make_user()
    make_sub(today - 30 * D, today - 6 * D, member, status=old)
    make_sub(today + pending_start * D, today + 30 * D, member, status="Pending")
    assert scan(member.pk) == expected


def test_cancelled_starting_today_is_rejected_cancelled(make_sub, today):
    """T3: step (e) includes start_date = today."""
    sub = make_sub(today, today + 30 * D, status="Cancelled")
    assert scan(sub.member_id) == "Rejected_Cancelled"


def test_lazy_unfreeze_runs_before_lazy_expiry(make_sub, make_user, today):
    """T4 (K17 order): a due freeze on a row that has also ended is unfrozen, then expired
    in the same check-in (the other order would leave it Active and say Rejected_No_Sub)."""
    sub = make_sub(
        today - 40 * D,
        today - D,
        status="Frozen",
        freeze_start_date=today - 20 * D,
        freeze_planned_end_date=today - 10 * D,
        freeze_end_date=today - 10 * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )
    assert scan(sub.member_id) == "Rejected_Expired"
    assert status_of(sub) == "Expired"


def test_inactive_member_cannot_bring_its_own_status(make_sub, today):
    """T5: R6 holds against a raw INSERT that sends 'Approved' (early-return paths too)."""
    sub = make_sub(today - 5 * D, today + 25 * D)
    sub.member.is_active = False
    sub.member.save()
    assert scan(sub.member_id, checkin_status="Approved") == "Rejected_No_Sub"
