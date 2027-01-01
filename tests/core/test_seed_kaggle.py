"""Card K: `manage.py seed_kaggle_data` (docs/10, docs/04 K31 (3), K33 (4)).

Small hand-made CSVs with the Kaggle headers; the real files are never read by the tests."""

import csv
import json
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone

from apps.accounts.models import RoleName, User
from apps.billing.models import Payment, TransactionType
from apps.core import seed_kaggle
from apps.core.seed_names import FEMALE, MALE, SURNAMES, UNISEX, assign_names, member_email
from apps.facilities.models import AccessMethod, Checkin, CheckinStatus, Room
from apps.memberships.models import MembershipPlan, MemberSubscription, SubscriptionStatus
from apps.scheduling.models import ClassBooking, ClassSchedule
from apps.training.models import Exercise, MemberWorkoutLog, WorkoutProgram

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

USERS = [
    ["user_id", "first_name", "last_name", "age", "gender", "birthdate", "sign_up_date",
     "user_location", "subscription_plan"],
    ["user_1", "Alice", "Smith", "30", "Female", "1993-05-01", "2023-01-01", "Chicago", "Pro"],
    ["user_2", "Bob", "Jones", "41", "Non-binary", "1982-02-03", "2023-01-10", "Chicago", "Basic"],
    ["user_3", "Carol", "Smith", "25", "Male", "1998-07-07", "2023-02-01", "New York", "Student"],
    ["user_10", "Alice", "Smith", "52", "Female", "1971-01-01", "2022-12-01", "New York", "Basic"],
]  # fmt: skip
# Member names are generated (docs/10): the same pure function gives the expected values.
_GENDERS = {"Female": "Female", "Male": "Male"}
NAMES = assign_names((int(r[0].removeprefix("user_")), _GENDERS.get(r[4])) for r in USERS[1:])


def seeded_email(num: int) -> str:
    return member_email(num, *NAMES[num])


PLANS = [
    ["subscription_plan", "price_per_month", "features"],
    ["Basic", "19.99", "Access to gym facilities during standard hours"],
    ["Pro", "49.99", "24/7 access, personal training"],
    ["Student", "9.99", "Discounted access"],
]
LOCATIONS = [
    ["gym_id", "location", "gym_type", "facilities"],
    ["gym_1", "New York", "Premium", "Pool, Sauna"],
    ["gym_2", "Chicago", "Budget", "Basic Equipment"],
]
CHECKINS = [
    ["user_id", "gym_id", "checkin_time", "checkout_time", "workout_type", "calories_burned"],
    ["user_1", "gym_2", "2022-12-20 10:00:00", "2022-12-20 11:00:00", "Yoga", "300"],  # pre-signup
    ["user_1", "gym_2", "2023-01-05 10:00:00", "2023-01-05 11:30:00", "Yoga", "400"],
    ["user_1", "gym_2", "2023-01-05 10:00:00", "2023-01-05 11:00:00", "Cardio", "350"],  # dup
    ["user_1", "gym_1", "2023-01-05 11:00:00", "2023-01-05 12:00:00", "Cardio", "320"],  # overlap
    ["user_1", "gym_1", "2023-03-15 18:00:00", "2023-03-15 19:00:00", "Pilates", "500"],
    ["user_2", "gym_1", "2023-02-01 07:00:00", "2023-02-01 08:00:00", "Swimming", "600"],
]
EXERCISES = [
    ["", "Title", "Desc", "Type", "BodyPart", "Equipment", "Level", "Rating", "RatingDesc"],
    ["0", "Barbell Bench Press", "", "Strength", "Chest", "Barbell", "Intermediate", "", ""],
    ["1", "Barbell Squat", "", "Strength", "Quadriceps", "None", "Beginner", "8.1", "Average"],
    ["2", "Barbell Bench Press", "Lie on a bench.", "Strength", "Chest", "Barbell", "Expert",
     "", ""],
    ["3", "Romanian Deadlift", "Hinge at the hips.", "Strength", "Hamstrings", "Barbell",
     "Intermediate", "", ""],
    ["4", "Pull-up", "Hang and pull.", "Strength", "Lats", "Body Only", "Beginner", "", ""],
]  # fmt: skip
MEMBERS = [
    ["Member_ID", "Name", "Age", "Gender", "Address", "Phone_Number", "Membership_Type",
     "Join_Date", "Last_Visit_Date", "Favorite_Exercise", "Avg_Workout_Duration_Min",
     "Avg_Calories_Burned", "Total_Weight_Lifted_kg", "Visits_Per_Month", "Churn"],
    ["1", "A", "30", "Female", "1 Main St", "555-12345678", "Monthly", "2024-01-10",
     "2024-06-01", "Bench Press", "60", "400", "1200.5", "8", "No"],
    ["2", "B", "41", "Male", "2 Main St", "555-87654321", "Yearly", "", "2024-06-01",
     "Squats", "60", "400", "900", "8", "Yes"],
    ["3", "C", "25", "Male", "3 Main St", "555-11112222", "Quarterly", "2023-02-15",
     "2024-06-01", "Deadlift", "60", "400", "", "8", "No"],
]  # fmt: skip

CURRENT = {
    "users": "users_data.csv",
    "plans": "subscription_plans.csv",
    "locations": "gym_locations_data.csv",
    "checkins": "checkin_checkout_history_updated.csv",
    "exercises": "megaGymDataset.csv",
    "members": "gym_members_dataset.csv",
}
DOCS = {**CURRENT, "users": "users.csv", "locations": "gym_locations.csv",
        "checkins": "checkin_checkout_history.csv"}  # fmt: skip
ROWS = {"users": USERS, "plans": PLANS, "locations": LOCATIONS, "checkins": CHECKINS,
        "exercises": EXERCISES, "members": MEMBERS}  # fmt: skip


def _write(folder: Path, names: dict[str, str], rows=ROWS) -> Path:
    folder.mkdir(exist_ok=True)
    for key, name in names.items():
        with (folder / name).open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows(rows[key])
    return folder


def _seed(folder: Path, db_name: str | None = None, exercises_json: Path | None = None) -> str:
    out = StringIO()
    extra = {"exercises_json": str(exercises_json)} if exercises_json else {}
    call_command("seed_kaggle_data", data_dir=str(folder),
                 database_name=db_name or connection.settings_dict["NAME"], stdout=out,
                 **extra)  # fmt: skip
    return out.getvalue()


def _trigger_enabled() -> str:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT tgenabled FROM pg_trigger WHERE tgname = 'trg_validate_checkin_membership'"
        )
        return cur.fetchone()[0]


def _nothing_written() -> bool:
    return not (MembershipPlan.objects.exists() or User.objects.exists() or Room.objects.exists())


@pytest.fixture(autouse=True)
def _no_seed_password(monkeypatch):
    monkeypatch.delenv("SEED_USER_PASSWORD", raising=False)


@pytest.fixture
def seeded(tmp_path):
    return _seed(_write(tmp_path / "kaggle", CURRENT))


# --- file names and headers ------------------------------------------------------------


@pytest.mark.parametrize("names", [CURRENT, DOCS], ids=["current-names", "docs10-names"])
def test_both_file_name_sets_are_accepted(tmp_path, names):
    _seed(_write(tmp_path / "k", names))
    assert User.objects.filter(role__role_name=RoleName.MEMBER).count() == 4


def test_a_missing_file_stops_before_writing(tmp_path):
    folder = _write(tmp_path / "k", {k: v for k, v in CURRENT.items() if k != "plans"})
    with pytest.raises(CommandError, match="subscription_plans.csv"):
        _seed(folder)
    assert _nothing_written()


def test_both_names_of_one_file_is_ambiguous(tmp_path):
    folder = _write(tmp_path / "k", CURRENT)
    _write(folder, {"users": "users.csv"})
    with pytest.raises(CommandError, match="users"):
        _seed(folder)
    assert _nothing_written()


def test_a_missing_column_stops_before_writing(tmp_path):
    rows = {**ROWS, "checkins": [[c for c in CHECKINS[0] if c != "calories_burned"]]}
    with pytest.raises(CommandError, match="calories_burned"):
        _seed(_write(tmp_path / "k", CURRENT, rows))
    assert _nothing_written()


def test_the_database_name_must_be_confirmed(tmp_path):
    with pytest.raises(CommandError, match="database"):
        _seed(_write(tmp_path / "k", CURRENT), db_name="gymmng_other")
    assert _nothing_written()


def test_a_second_run_is_refused(seeded, tmp_path):
    users = User.objects.count()
    with pytest.raises(CommandError, match="already"):
        _seed(_write(tmp_path / "again", CURRENT))
    assert User.objects.count() == users


# --- mapping ------------------------------------------------------------------------------


def test_users_mapping_and_non_binary_becomes_other(seeded):
    bob = User.objects.get(email=seeded_email(2))
    assert (bob.first_name, bob.last_name, bob.gender) == (*NAMES[2], "Other")
    assert bob.first_name in UNISEX  # Non-binary source → unisex first name
    assert bob.birth_date == date(1982, 2, 3)
    assert timezone.localtime(bob.joined_at).date() == date(2023, 1, 10)
    assert bob.role.role_name == RoleName.MEMBER
    # the source repeats "Alice Smith"; seeded members get distinct names and e-mails
    members = User.objects.filter(role__role_name=RoleName.MEMBER)
    assert len({(u.first_name, u.last_name) for u in members}) == members.count() == 4
    assert User.objects.get(email=seeded_email(3)).first_name in MALE
    assert User.objects.get(email=seeded_email(10)).first_name in FEMALE


def test_passwords_are_unusable_without_the_env_variable(seeded):
    assert not any(u.has_usable_password() for u in User.objects.all())


def test_plans_and_rooms(seeded):
    pro = MembershipPlan.objects.get(plan_name="Pro")
    assert pro.price == Decimal("49.99") and pro.duration_days == 30
    room = Room.objects.get(room_name="New York")
    assert room.equipment_summary == "Pool, Sauna" and room.max_capacity == 40
    assert Room.objects.get(room_name="Chicago").max_capacity == 20


def test_exercises_are_deduplicated_preferring_a_description(seeded):
    assert Exercise.objects.filter(exercise_name="Barbell Bench Press").count() == 1
    bench = Exercise.objects.get(exercise_name="Barbell Bench Press")
    assert (bench.instructions, bench.difficulty_level) == ("Lie on a bench.", "Expert")
    squat = Exercise.objects.get(exercise_name="Barbell Squat")
    assert squat.equipment_required is None and squat.instructions is None
    assert Exercise.objects.get(exercise_name="Pull-up").equipment_required == "Body Only"
    assert Exercise.objects.count() == 4


# --- check-ins (K33 (4)) ------------------------------------------------------------------


def test_checkins_skip_pre_signup_duplicates_and_overlaps(seeded):
    alice = User.objects.get(email=seeded_email(1))
    rows = list(Checkin.objects.filter(member=alice).order_by("checkin_time"))
    local = [timezone.localtime(r.checkin_time).strftime("%Y-%m-%d %H:%M") for r in rows]
    assert local == ["2023-01-05 10:00", "2023-03-15 18:00"]
    assert rows[0].calories_estimated == 400
    assert timezone.localtime(rows[0].checkout_time).strftime("%H:%M") == "11:30"
    assert "pre_signup=1" in seeded and "duplicate=1" in seeded and "overlap=1" in seeded


def test_historical_checkins_get_the_status_of_their_own_day(seeded):
    assert set(Checkin.objects.values_list("checkin_status", flat=True)) == {CheckinStatus.APPROVED}
    desk = Checkin.objects.filter(access_method=AccessMethod.RECEPTION_DESK)
    assert all(c.verified_by_id for c in desk)
    assert (
        not Checkin.objects.exclude(access_method=AccessMethod.RECEPTION_DESK)
        .exclude(verified_by=None)
        .exists()
    )


def test_trigger_3_is_enabled_after_the_seed(seeded):
    assert _trigger_enabled() == "O"


def test_trigger_3_is_enabled_and_nothing_kept_after_a_failure(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(seed_kaggle, "seed_exercises", boom)
    with pytest.raises(RuntimeError):
        _seed(_write(tmp_path / "k", CURRENT))
    assert _trigger_enabled() == "O"
    assert _nothing_written() and not Checkin.objects.exists()


# --- subscriptions and payments (K31 (3)) ---------------------------------------------------


def _periods(user: User) -> list[MemberSubscription]:
    return list(MemberSubscription.objects.filter(member=user).order_by("start_date"))


def test_history_is_a_contiguous_chain_covering_every_visit(seeded):
    alice = User.objects.get(email=seeded_email(1))
    subs = _periods(alice)
    assert subs[0].start_date == date(2023, 1, 1)
    history = [s for s in subs if s.start_date < date(2024, 1, 1)]
    spans = list(
        MemberSubscription.objects.filter(pk__in=[s.pk for s in history])
        .order_by("start_date")
        .values_list("start_date", "end_date")
    )
    for (_s1, end), (start, _e2) in zip(spans, spans[1:], strict=False):
        assert start == end + timedelta(days=1)
    assert history[-1].end_date >= date(2023, 3, 15)
    assert all(s.status == SubscriptionStatus.EXPIRED for s in history)
    plans = MemberSubscription.objects.filter(member=alice).values_list(
        "plan__plan_name", flat=True
    )
    assert set(plans) == {"Pro"}


def test_join_date_period_and_current_period(seeded):
    alice = User.objects.get(email=seeded_email(1))
    assert alice.phone == "555-12345678"
    subs = _periods(alice)
    assert any(s.start_date == date(2024, 1, 10) and s.status == "Expired" for s in subs)
    today = timezone.localdate()
    (active,) = [s for s in subs if s.status == SubscriptionStatus.ACTIVE]
    assert active.start_date <= today <= active.end_date
    pro = MembershipPlan.objects.get(plan_name="Pro")
    assert active.remaining_pt_sessions == pro.includes_pt_sessions == 2


def test_missing_and_overlapping_join_dates_are_skipped(seeded):
    bob, carol = (User.objects.get(email=e) for e in
                  (seeded_email(2), seeded_email(3)))  # fmt: skip
    assert not MemberSubscription.objects.filter(member=bob, status="Active").exists()  # churned
    assert not MemberSubscription.objects.filter(member=carol, start_date=date(2023, 2, 15))
    assert "join_date_missing=1" in seeded and "join_overlaps_history=1" in seeded


def test_every_subscription_has_one_membership_payment(seeded):
    for sub in MemberSubscription.objects.select_related("plan"):
        (pay,) = Payment.objects.filter(subscription=sub)
        assert pay.transaction_type == TransactionType.MEMBERSHIP
        assert pay.amount == sub.plan.price and pay.member_id == sub.member_id


# --- rule-based data -----------------------------------------------------------------------


def test_staff_trainers_programs_and_logs(seeded):
    for role in (RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST, RoleName.TRAINER):
        assert User.objects.filter(role__role_name=role).exists()
    assert WorkoutProgram.objects.filter(is_template=True).exists()
    alice = User.objects.get(email=seeded_email(1))
    logs = MemberWorkoutLog.objects.filter(member=alice)
    assert logs and {log.exercise.exercise_name for log in logs} == {"Barbell Bench Press"}
    carol = User.objects.get(email=seeded_email(3))  # no Total_Weight_Lifted_kg
    assert not MemberWorkoutLog.objects.filter(member=carol).exists()


def test_classes_and_bookings_are_consistent(seeded):
    assert ClassSchedule.objects.filter(status="Completed").exists()
    assert ClassSchedule.objects.filter(status="Scheduled").exists()
    for cls in ClassSchedule.objects.all():
        live = ClassBooking.objects.filter(schedule=cls).exclude(booking_status="Cancelled")
        assert cls.current_enrolled == live.count()


# --- audit (query_logs keeps templates only) ------------------------------------------------


def test_query_logs_hold_templates_not_values(seeded):
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql FROM query_logs")
        logged = " ".join(r[0] for r in cur.fetchall())
    assert "attendance_checkins" in logged and "users" in logged
    for value in ("example.test", "555-12345678", "Non-binary", "Lie on a bench", NAMES[1][0]):
        assert value not in logged


# --- generated names (no database) ---------------------------------------------------------


def test_generated_names_are_unique_and_follow_gender():
    genders = ["Male"] * 2400 + ["Female"] * 2200 + ["Other"] * 490 + [None] * 10
    members = list(enumerate(genders, start=1))
    names = assign_names(members)
    assert len(set(names.values())) == len(members)  # no full name repeats
    assert len({member_email(n, *names[n]) for n, _ in members}) == len(members)
    pools = {"Male": MALE, "Female": FEMALE, "Other": UNISEX, None: UNISEX}
    assert all(names[n][0] in pools[g] and names[n][1] in SURNAMES for n, g in members)
    assert assign_names(reversed(members)) == names  # depends on the input, not its order


def test_generated_names_refuse_more_members_than_pairs():
    with pytest.raises(ValueError, match="unique names"):
        assign_names((n, "Other") for n in range(len(UNISEX) * len(SURNAMES) + 1))


def test_turkish_letters_are_folded_in_e_mails():
    assert member_email(7, "Gökçe", "Ilıcak") == "gokce.ilicak.7@example.test"
    assert member_email(8, "İrem", "Şahin") == "irem.sahin.8@example.test"


# --- MIT exercise source (docs/04 K43 (4), docs/10) -----------------------------------------

EXERCISE_JSON = [
    # megaGym has "Barbell Bench Press" with a description: kept as it is
    {"name": "barbell bench press", "target": "pectorals", "equipment": "barbell",
     "instruction_steps": {"en": ["Lie down.", "Press."]}},
    # megaGym has "Barbell Squat" without one: its instructions are filled
    {"name": "barbell squat", "target": "quads", "equipment": "barbell",
     "instruction_steps": {"en": ["Stand under the bar.", " Squat. "], "tr": ["Çömel."]}},
    {"name": "Barbell-Squat", "target": "quads", "equipment": "barbell",
     "instruction_steps": {"en": ["Second spelling of the same exercise."]}},
    # new to the catalogue
    {"name": "3/4 sit-up", "target": "abs", "equipment": "body weight",
     "instruction_steps": {"en": []}},
    {"name": "barbell full squat", "target": "glutes", "equipment": "smith machine",
     "instruction_steps": {"en": ["Squat deep."]}},
    {"name": "3/4 Sit Up", "target": "abs", "equipment": "", "instruction_steps": {}},
    {"name": "x" * 121, "target": "abs", "equipment": "", "instruction_steps": {}},
]  # fmt: skip


def _json(folder: Path, items=EXERCISE_JSON) -> Path:
    folder.mkdir(exist_ok=True)
    path = folder / "exercises.json"
    path.write_text(json.dumps(items), encoding="utf-8")
    return path


def _import(path: Path, db_name: str | None = None) -> str:
    out = StringIO()
    call_command("import_exercises", json=str(path),
                 database_name=db_name or connection.settings_dict["NAME"], stdout=out)  # fmt: skip
    return out.getvalue()


def test_exercise_key_ignores_case_and_punctuation():
    key = seed_kaggle.exercise_key
    assert key("3/4 Sit-up") == key("3/4 sit up") == key(" 3 / 4  SIT-UP ") == "3 4 sit up"
    assert key("Pull-up") != key("Pull-ups")


def test_the_seed_keeps_megagym_and_adds_the_mit_exercises(tmp_path):
    out = _seed(_write(tmp_path / "k", CURRENT), exercises_json=_json(tmp_path / "j"))
    names = set(Exercise.objects.values_list("exercise_name", flat=True))
    assert names == {"Barbell Bench Press", "Barbell Squat", "Romanian Deadlift", "Pull-up",
                     "3/4 Sit-up", "Barbell Full Squat"}  # fmt: skip
    bench = Exercise.objects.get(exercise_name="Barbell Bench Press")
    assert (bench.instructions, bench.difficulty_level) == ("Lie on a bench.", "Expert")
    squat = Exercise.objects.get(exercise_name="Barbell Squat")
    assert squat.instructions == "1. Stand under the bar.\n2. Squat."
    assert (squat.target_muscle_group, squat.difficulty_level) == ("Quadriceps", "Beginner")
    full = Exercise.objects.get(exercise_name="Barbell Full Squat")
    assert (full.target_muscle_group, full.equipment_required) == ("Glutes", "Machine")
    assert full.difficulty_level is None  # the MIT data has no level; none is invented
    situp = Exercise.objects.get(exercise_name="3/4 Sit-up")
    assert (situp.target_muscle_group, situp.equipment_required) == ("Abdominals", "Body Only")
    assert situp.instructions is None
    assert "exercises=6" in out and "exercises_json_added=2" in out
    # one duplicate title in megaGym, one second MIT spelling ("3/4 Sit Up")
    assert "exercises_json_filled=1" in out and "exercise_duplicate_title=2" in out
    assert "exercise_bad_row=1" in out


def test_mit_json_favourite_logs_use_the_exact_name(tmp_path):
    _seed(_write(tmp_path / "k", CURRENT), exercises_json=_json(tmp_path / "j"))
    alice = User.objects.get(email=seeded_email(1))
    logs = MemberWorkoutLog.objects.filter(member=alice)
    assert logs and {log.exercise.exercise_name for log in logs} == {"Barbell Bench Press"}


def test_import_adds_to_a_seeded_database_and_is_idempotent(tmp_path):
    _seed(_write(tmp_path / "k", CURRENT))
    before = {e.pk: e.exercise_name for e in Exercise.objects.all()}
    logs = MemberWorkoutLog.objects.count()
    out = _import(_json(tmp_path / "j"))
    assert "exercises: added=2, filled=1, already_present=3" in out
    after = {e.pk: e.exercise_name for e in Exercise.objects.all()}
    assert {pk: after[pk] for pk in before} == before  # nothing renamed or removed
    assert len(after) == len(before) + 2 and MemberWorkoutLog.objects.count() == logs
    again = _import(_json(tmp_path / "j"))
    # now both MIT spellings of the sit-up find it in the table
    assert "exercises: added=0, filled=0, already_present=6" in again
    assert Exercise.objects.count() == len(after)


def test_import_never_overwrites_written_instructions(tmp_path):
    Exercise.objects.create(exercise_name="Barbell Squat", target_muscle_group="Quadriceps",
                            instructions="Our own coaching note.")  # fmt: skip
    _import(_json(tmp_path / "j"))
    squat = Exercise.objects.get(exercise_name="Barbell Squat")
    assert squat.instructions == "Our own coaching note."


def test_import_works_on_an_empty_catalogue(tmp_path):
    out = _import(_json(tmp_path / "j"))
    assert "added=4" in out
    assert Exercise.objects.get(exercise_name="Barbell Squat").instructions.startswith("1. ")


def test_import_checks_the_database_name(tmp_path):
    with pytest.raises(CommandError, match="does not match"):
        _import(_json(tmp_path / "j"), db_name="other")
    assert not Exercise.objects.exists()


@pytest.mark.parametrize("content", ["not json", "{}", "[1, 2]", '[{"name": "a"}]'])
def test_import_rejects_a_bad_file_before_writing(tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CommandError):
        _import(path)
    with pytest.raises(CommandError, match="not found"):
        _import(tmp_path / "none.json")
    assert not Exercise.objects.exists()


@pytest.mark.parametrize("content", ["not json", "{}", "[1, 2]", '[{"name": "a"}]'])
def test_a_bad_exercise_json_stops_before_writing(tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CommandError):
        _seed(_write(tmp_path / "k", CURRENT), exercises_json=path)
    assert _nothing_written()


def test_a_missing_exercise_json_stops_before_writing(tmp_path):
    with pytest.raises(CommandError, match="not found"):
        _seed(_write(tmp_path / "k", CURRENT), exercises_json=tmp_path / "none.json")
    assert _nothing_written()
