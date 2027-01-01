"""Acceptance tests: PDF requirements (docs/07 §7) and TXN-UC scenarios (docs/11) end to end.

Each test starts from a database filled by `seed_kaggle_data` (card K) from small hand-made
CSVs with the Kaggle headers, in the isolated pytest database, and then works through the
portals over HTTP like a user would. The detailed rules behind each step are tested per card
(docs/07 §8); these tests show the pieces working together. Traceability: docs/07 §9."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.db.models import Sum
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.announcements.models import Announcement
from apps.audit.models import QueryLog
from apps.billing.models import MonthlyRevenue, Payment
from apps.facilities.models import Checkin, Room
from apps.memberships.models import MembershipPlan, MemberSubscription
from apps.portal.messages import CODE_MESSAGES
from apps.scheduling.models import ClassBooking, ClassSchedule, TrainerDailyRoster
from apps.training.models import Exercise, MemberPrAndVolume, MemberWorkoutLog, WorkoutProgram
from tests.core.test_seed_kaggle import CURRENT, _seed, _trigger_enabled, _write, seeded_email
from tests.portal.conftest import get, post
from tests.portal.test_staff_desk import _nonce

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

ALICE = seeded_email(1)  # Pro, Churn=No → a current Active period
BOB = seeded_email(2)  # churned → only Expired history
OWNER, MANAGER = "owner.1@example.test", "manager.1@example.test"
DESK, COACH = "receptionist.1@example.test", "trainer.1@example.test"
PASSWORD = "Acceptance-pass-2026!"  # noqa: S105 - test value


@pytest.fixture(autouse=True)
def gym(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_USER_PASSWORD", raising=False)
    _seed(_write(tmp_path / "kaggle", CURRENT))


def login(email: str) -> Client:
    client = Client()
    client.force_login(User.objects.get(email=email))
    return client


def _user(email: str) -> User:
    return User.objects.get(email=email)


def _active(email: str) -> MemberSubscription:
    return MemberSubscription.objects.get(member__email=email, status="Active")


def _enrolled_invariant() -> None:
    """D2 (docs/03, K14): current_enrolled = bookings that are not Cancelled, in every class."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM class_schedules s WHERE s.current_enrolled <>"
            " (SELECT count(*) FROM class_bookings b WHERE b.schedule_id = s.schedule_id"
            " AND b.booking_status <> 'Cancelled')"
        )
        assert cur.fetchone()[0] == 0


def _logged() -> str:
    return " ".join(QueryLog.objects.values_list("sanitized_sql", flat=True))


# --- NFR-05: sample data ---------------------------------------------------------------------


def test_nfr05_seeded_gym_is_consistent():
    assert MembershipPlan.objects.count() == 3 and Room.objects.count() == 2
    assert Exercise.objects.count() == 4 and Checkin.objects.exists()
    assert _trigger_enabled() == "O"
    _enrolled_invariant()


# --- FR-MEM-02 / TXN-UC-01: online registration -------------------------------------------


def test_fr_mem02_txn_uc01_online_registration_enrols_and_audits():
    client, url = Client(), reverse("register")
    basic = MembershipPlan.objects.get(plan_name="Basic")
    start = QueryLog.objects.order_by("-query_id").values_list("query_id", flat=True).first()
    response = post(client, url, {
        "first_name": "Grace", "last_name": "Hopper", "email": "grace@example.test",
        "password1": PASSWORD, "password2": PASSWORD, "plan": basic.pk,
        "payment_method": "Credit_Card", "form_nonce": _nonce(client, url),
    })  # fmt: skip
    assert (response.status_code, response["Location"]) == (302, reverse("member_home"))
    sub = _active("grace@example.test")  # Trigger 4: Pending → Active by the receipt
    start_date, end_date = MemberSubscription.objects.filter(pk=sub.pk).values_list(
        "start_date", "end_date"
    )[0]
    assert start_date == timezone.localdate()
    assert end_date == start_date + timedelta(days=basic.duration_days)  # K16 formula
    (pay,) = Payment.objects.filter(subscription=sub)
    assert (pay.amount, pay.staff_id) == (Decimal("19.99"), None)
    calls = QueryLog.objects.filter(query_id__gt=start or 0)
    (call,) = calls.filter(sanitized_sql__contains="sp_enroll_or_renew_member")
    assert (call.param_count, call.tx_status, call.executed_by_user_id) == (4, "COMMITTED", None)
    assert "grace" not in _logged().lower() and PASSWORD not in _logged()


# --- TXN-UC-04: desk check-in decided by Trigger 3 ----------------------------------------


def test_txn_uc04_desk_checkin_approves_and_rejects():
    desk = login(DESK)
    for email in (ALICE, BOB):
        post(desk, reverse("staff_checkin"), {"member_email": email})
    alice = Checkin.objects.filter(member__email=ALICE).latest("checkin_id")
    bob = Checkin.objects.filter(member__email=BOB).latest("checkin_id")
    assert (alice.checkin_status, alice.access_method) == ("Approved", "Reception_Desk")
    assert alice.verified_by == _user(DESK)
    assert bob.checkin_status == "Rejected_Expired"


# --- FR-ADM-01 / TXN-UC-05: freeze ---------------------------------------------------------


def test_fr_adm01_txn_uc05_freeze_blocks_entry_and_booking():
    sub = _active(ALICE)
    member = login(ALICE)
    post(member, reverse("member_freeze", args=[sub.pk]), {"days": 10})
    sub.refresh_from_db()
    assert sub.status == "Frozen" and sub.freeze_start_date == timezone.localdate()
    post(login(DESK), reverse("staff_checkin"), {"member_email": ALICE})
    entry = Checkin.objects.filter(member__email=ALICE).latest("checkin_id")
    assert entry.checkin_status == "Rejected_Frozen"
    upcoming = ClassSchedule.objects.filter(status="Scheduled").first()
    assert upcoming is not None
    refused = post(member, reverse("member_book", args=[upcoming.pk]), follow=True)
    assert CODE_MESSAGES["no_active_subscription"] in refused.content.decode()  # K12
    assert not ClassBooking.objects.filter(schedule=upcoming, member__email=ALICE).exists()


# --- FR-ADM-03 + FR-MEM-01 / TXN-UC-02: classes and bookings ------------------------------


def _class_form(trainer: User, room: Room, **changes) -> dict:
    day = timezone.localdate() + timedelta(days=1)
    return {"trainer": trainer.pk, "room": room.pk, "class_title": "Evening HIIT",
            "category": "HIIT", "schedule_date": day.isoformat(), "start_time": "20:00",
            "end_time": "21:00", "max_participants": 12, "weeks": 1} | changes  # fmt: skip


def test_fr_adm03_fr_mem01_txn_uc02_schedule_book_cancel_rebook():
    manager, room = login(MANAGER), Room.objects.get(room_name="Chicago")
    post(manager, reverse("staff_class_new"), _class_form(_user(COACH), room))
    clash = _class_form(_user("trainer.2@example.test"), room, class_title="Clash")
    post(manager, reverse("staff_class_new"), clash)  # same room, same time
    assert not ClassSchedule.objects.filter(class_title="Clash").exists()
    cls = ClassSchedule.objects.get(class_title="Evening HIIT")

    member = login(ALICE)
    counts = []
    for name in ("member_book", "member_cancel", "member_book"):
        post(member, reverse(name, args=[cls.pk]))
        cls.refresh_from_db()
        counts.append(cls.current_enrolled)
    assert counts == [1, 0, 1]
    (booking,) = ClassBooking.objects.filter(schedule=cls, member__email=ALICE)
    assert booking.booking_status == "Booked"  # the cancelled row came back (CON-BR-04)
    _enrolled_invariant()


# --- FR-ADM-02: plans and prices ------------------------------------------------------------


def test_fr_adm02_only_the_owner_changes_a_price():
    basic = MembershipPlan.objects.get(plan_name="Basic")
    form = {"plan_name": "Basic", "duration_days": 30, "price": "24.99",
            "max_classes_per_week": 2, "includes_pt_sessions": 0, "is_active": "on"}  # fmt: skip
    url = reverse("staff_plan", args=[basic.pk])
    assert post(login(MANAGER), url, form).status_code == 403
    assert post(login(OWNER), url, form).status_code == 302
    basic.refresh_from_db()
    assert basic.price == Decimal("24.99")


# --- FR-ADM-04: revenue ---------------------------------------------------------------------


def test_fr_adm04_revenue_view_matches_the_ledger():
    assert get(login(OWNER), reverse("staff_revenue")).status_code == 200
    view_total = MonthlyRevenue.objects.aggregate(t=Sum("total_amount"))["t"]
    assert view_total == Payment.objects.aggregate(t=Sum("amount"))["t"]


# --- FR-ADM-05: roles ----------------------------------------------------------------------


@pytest.mark.parametrize(("email", "name"), [
    (ALICE, "staff_members"), (ALICE, "trainer_classes"), (COACH, "staff_plan_new"),
    (DESK, "staff_plan_new"), (DESK, "audit_query_logs"), (COACH, "member_workouts"),
])  # fmt: skip
def test_fr_adm05_roles_are_enforced(email, name):
    assert get(login(email), reverse(name)).status_code == 403


def test_fr_adm05_anonymous_is_sent_to_login():
    response = get(Client(), reverse("member_home"))
    assert response.status_code == 302 and reverse("login") in response["Location"]


# --- FR-ADM-06: SQL audit panel -----------------------------------------------------------


def test_fr_adm06_owner_reads_the_audit_panel_without_values():
    assert get(login(MANAGER), reverse("audit_query_logs")).status_code == 403
    body = get(login(OWNER), reverse("audit_query_logs")).content.decode()
    assert "INSERT" in body or "SELECT" in body
    assert ALICE not in body and "555-12345678" not in body


# --- FR-TRN-01 / FR-TRN-02: roster and attendance ------------------------------------------


def test_fr_trn01_trainer_roster():
    coach = _user(COACH)
    assert get(login(COACH), reverse("trainer_classes")).status_code == 200
    rows = TrainerDailyRoster.objects.filter(trainer=coach)
    assert rows.exists()
    assert all(r.remaining_capacity == r.max_participants - r.current_enrolled for r in rows)


def test_fr_trn02_marking_attendance_keeps_the_counter():
    booking = (
        ClassBooking.objects.filter(booking_status="Attended").select_related("schedule").first()
    )
    assert booking is not None, "the seed books the active member into past classes"
    cls = booking.schedule
    before = cls.current_enrolled
    trainer = User.objects.get(pk=cls.trainer_id)
    post(login(trainer.email), reverse("trainer_mark", args=[cls.pk, booking.member_id]),
         {"attended": "0"})  # fmt: skip
    booking.refresh_from_db()
    cls.refresh_from_db()
    assert booking.booking_status == "No_Show" and cls.current_enrolled == before
    _enrolled_invariant()


# --- FR-TRN-03 / FR-MEM-03 / FR-TRN-04 / TXN-UC-03: programs, logs, PR, feedback -------------


def test_fr_trn03_fr_mem03_fr_trn04_txn_uc03_program_log_pr_and_feedback():
    coach, alice = _user(COACH), _user(ALICE)
    template = WorkoutProgram.objects.get(trainer=coach, is_template=True)
    post(login(COACH), reverse("trainer_programs"), {
        "template": template.pk, "member_email": ALICE,
        "start_date": timezone.localdate().isoformat(), "notes": "Week 1",
    })  # fmt: skip
    program = WorkoutProgram.objects.get(member=alice, trainer=coach)
    assert program.slots.count() == template.slots.count() and program.trainer_notes == "Week 1"

    bench = Exercise.objects.get(exercise_name="Barbell Bench Press")
    post(login(ALICE), reverse("member_workouts"), {
        "exercise": bench.pk, "sets_completed": 1, "reps_completed": 8, "weight_kg": "105.0",
        "program": program.pk,
    })  # fmt: skip
    pr = MemberPrAndVolume.objects.get(member=alice, exercise=bench)
    assert (pr.personal_record_kg, pr.estimated_1rm_kg) == (Decimal("105.00"), Decimal("133.00"))

    log = MemberWorkoutLog.objects.get(member=alice, program=program)
    attended = set(ClassBooking.objects.filter(member=alice, booking_status="Attended")
                   .values_list("schedule__trainer_id", flat=True))  # fmt: skip
    stranger = User.objects.filter(role__role_name="Trainer").exclude(pk__in={coach.pk, *attended})
    other = stranger.first()
    assert other is not None
    post(login(other.email), reverse("trainer_feedback", args=[log.pk]),
         {"feedback": "Not my member"})  # fmt: skip
    log.refresh_from_db()
    assert log.trainer_feedback is None  # R5
    post(login(COACH), reverse("trainer_feedback", args=[log.pk]), {"feedback": "Sit deeper"})
    log.refresh_from_db()
    assert log.trainer_feedback == "Sit deeper"


# --- FR-MEM-04: profile and announcements -------------------------------------------------


def test_fr_mem04_profile_and_role_targeted_announcements():
    member = login(ALICE)
    post(member, reverse("member_profile"), {
        "phone": "+90 555 000 0000", "emergency_contact_name": "Bob Smith",
        "emergency_contact_phone": "555-1234567", "preferred_payment_method": "Transfer",
    })  # fmt: skip
    alice = _user(ALICE)
    assert (alice.emergency_contact_name, alice.preferred_payment_method) == (
        "Bob Smith", "Transfer")  # fmt: skip
    assert Announcement.objects.count() == 3
    home = get(member, reverse("member_home")).content.decode()
    assert "Welcome to GymMng" in home and "Trainer meeting" not in home
    assert "Trainer meeting" in get(login(COACH), reverse("trainer_home")).content.decode()


# --- NFR-02 / NFR-06: audit log after the whole journey ---------------------------------------


def test_nfr02_nfr06_journey_leaves_only_templates_in_the_log():
    test_fr_mem02_txn_uc01_online_registration_enrols_and_audits()
    post(login(DESK), reverse("staff_checkin"), {"member_email": ALICE})
    assert not QueryLog.objects.filter(tx_status="PENDING_TX").exists()
    text = _logged()
    for value in (ALICE, "555-12345678", PASSWORD, "Grace", "Hopper"):
        assert value not in text
