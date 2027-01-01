"""Card K: load the Kaggle CSVs (docs/10) plus rule-based data into a dev/test database.

Everything runs in one audited_atomic(): a failure leaves no row behind and Trigger 3 enabled
(the DISABLE is rolled back with it). Historical check-ins are loaded with Trigger 3 disabled
in that transaction and get the status Trigger 3's rules give for *their own* day (K33 (4));
Expired periods and their payments are inserted directly (K31 (3)). The current period of a
member is inserted Pending and activated by its payment (Trigger 4). Rows that cannot be
loaded safely are skipped and counted by reason; no value of a row is printed."""

import csv
import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.contrib.auth.hashers import make_password
from django.db import connection
from django.utils import timezone

from apps.accounts.models import (
    Gender,
    PaymentMethod,
    Role,
    RoleName,
    SpecializationArea,
    TrainerSpecialization,
    User,
)
from apps.announcements.models import Announcement, Priority
from apps.audit.transactions import audited_atomic
from apps.billing.models import Payment, TransactionType
from apps.facilities.models import AccessMethod, Checkin, CheckinStatus, Room
from apps.memberships.models import MembershipPlan, MemberSubscription, SubscriptionStatus
from apps.scheduling.models import BookingStatus, ClassBooking, ClassSchedule, ScheduleStatus
from apps.training.models import (
    DifficultyLevel,
    Exercise,
    MemberWorkoutLog,
    ProgramExercise,
    ProgramGoal,
    WorkoutProgram,
)

from .seed_names import assign_names, member_email

# key: (docs/10 name, other accepted names); docs/10 lists the Kaggle names before download.
FILES = {
    "users": ("users.csv", "users_data.csv"),
    "plans": ("subscription_plans.csv",),
    "locations": ("gym_locations.csv", "gym_locations_data.csv"),
    "checkins": ("checkin_checkout_history.csv", "checkin_checkout_history_updated.csv"),
    "exercises": ("megaGymDataset.csv",),
    "members": ("gym_members_dataset.csv",),
}
COLUMNS = {
    "users": ("user_id", "first_name", "last_name", "gender", "birthdate", "sign_up_date",
              "subscription_plan"),
    "plans": ("subscription_plan", "price_per_month"),
    "locations": ("location", "gym_type", "facilities"),
    "checkins": ("user_id", "checkin_time", "checkout_time", "calories_burned"),
    "exercises": ("Title", "Desc", "BodyPart", "Equipment", "Level"),
    "members": ("Member_ID", "Phone_Number", "Join_Date", "Last_Visit_Date",
                "Favorite_Exercise", "Total_Weight_Lifted_kg", "Churn"),
}  # fmt: skip

# Rule-based values (docs/10 "Kural tabanlı"): duration_days, max_classes_per_week, PT.
PLAN_RULES = {"Basic": (30, 2, 0), "Student": (30, 3, 0), "Pro": (30, None, 2)}
PLAN_DEFAULT = (30, 2, 0)
ROOM_CAPACITY = {"Premium": 40, "Standard": 30, "Budget": 20}
ROOM_CAPACITY_DEFAULT = 25
FAVORITE_KEYWORD = {
    "Bench Press": "bench press",
    "Squats": "squat",
    "Deadlift": "deadlift",
    "Pull-ups": "pull-up",
    "Cycling": "cycling",
    "Treadmill": "treadmill",
}
# The exercise a favourite maps to when that exact name exists (megaGym or MIT); otherwise
# the first exercise whose name holds the keyword above.
FAVORITE_EXACT = {
    "bench press": "barbell bench press",
    "squat": "barbell full squat",
    "deadlift": "barbell deadlift",
    "pull-up": "pull-up",
    "cycling": "stationary bike walk",
    "treadmill": "walking on incline treadmill",
}
METHODS = (PaymentMethod.CREDIT_CARD, PaymentMethod.TRANSFER, PaymentMethod.CASH)
TRAINERS = 6
BATCH = 5000
TRIGGER_3 = "trg_validate_checkin_membership"
_USER_ID = re.compile(r"user_(\d+)")
SMALLINT_MAX = 32767


class SeedError(ValueError):
    """A precondition failed before anything was written."""


@dataclass
class Period:
    start: date
    end: date
    status: str


@dataclass
class Member:
    num: int
    user: User
    plan: MembershipPlan
    sign_up: date
    days: int  # the plan's duration_days (PLAN_RULES)
    visits: list[tuple[datetime, datetime, int]] = field(default_factory=list)
    periods: list[Period] = field(default_factory=list)
    current: Period | None = None


# --- files ---------------------------------------------------------------------------------


def resolve_files(folder: Path) -> dict[str, Path]:
    """One file per key; the header must hold the mapped columns. Raises SeedError."""
    if not folder.is_dir():
        raise SeedError(f"Data directory not found: {folder}")
    paths: dict[str, Path] = {}
    for key, names in FILES.items():
        found = [folder / n for n in names if (folder / n).is_file()]
        if not found:
            raise SeedError(f"{key}: none of {', '.join(names)} found.")
        if len(found) > 1:
            raise SeedError(f"{key}: both {' and '.join(p.name for p in found)} exist; keep one.")
        with found[0].open(newline="", encoding="utf-8") as fh:
            header = next(csv.reader(fh), [])
        missing = [c for c in COLUMNS[key] if c not in header]
        if missing:
            raise SeedError(f"{found[0].name}: missing column(s): {', '.join(missing)}")
        paths[key] = found[0]
    return paths


def _rows(path: Path) -> Iterator[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        yield from csv.DictReader(fh)


def _date(value: str) -> date | None:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _local(value: str) -> datetime | None:
    try:
        return timezone.make_aware(datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


# --- steps ---------------------------------------------------------------------------------


def _ensure_empty() -> None:
    if (
        MembershipPlan.objects.exists()
        or Room.objects.exists()
        or Exercise.objects.exists()
        or User.objects.filter(role__role_name=RoleName.MEMBER).exists()
    ):
        raise SeedError("The database is already seeded (plans, rooms, exercises or members).")


def seed_plans(path: Path, skipped: Counter) -> dict[str, MembershipPlan]:
    plans: list[MembershipPlan] = []
    for row in _rows(path):
        name = row["subscription_plan"].strip()
        try:
            price = Decimal(row["price_per_month"].strip()).quantize(Decimal("0.01"))
        except InvalidOperation:
            price = Decimal(0)
        if not name or len(name) > 60 or price <= 0 or any(p.plan_name == name for p in plans):
            skipped["plan_bad_row"] += 1
            continue
        days, weekly, pt = PLAN_RULES.get(name, PLAN_DEFAULT)
        plans.append(
            MembershipPlan(
                plan_name=name,
                duration_days=days,
                price=price,
                max_classes_per_week=weekly,
                includes_pt_sessions=pt,
            )
        )
    return {p.plan_name: p for p in MembershipPlan.objects.bulk_create(plans)}


def seed_rooms(path: Path, skipped: Counter) -> list[Room]:
    rooms: list[Room] = []
    for row in _rows(path):
        name = row["location"].strip()
        if not name or len(name) > 60 or any(r.room_name == name for r in rooms):
            skipped["room_bad_row"] += 1
            continue
        rooms.append(Room(room_name=name, floor_zone=f"Zone {len(rooms) + 1}",
                          max_capacity=ROOM_CAPACITY.get(row["gym_type"].strip(),
                                                         ROOM_CAPACITY_DEFAULT),
                          equipment_summary=row["facilities"].strip() or None))  # fmt: skip
    return Room.objects.bulk_create(rooms)


def seed_staff(roles: dict[str, Role], password: str) -> dict[str, list[User]]:
    layout = [(RoleName.OWNER, 1), (RoleName.MANAGER, 1), (RoleName.RECEPTIONIST, 2),
              (RoleName.TRAINER, TRAINERS)]  # fmt: skip
    staff = [
        User(role=roles[role], first_name=str(role), last_name=f"Seed {n}", password=password,
             email=f"{str(role).lower()}.{n}@example.test")
        for role, count in layout for n in range(1, count + 1)
    ]  # fmt: skip
    by_role: dict[str, list[User]] = defaultdict(list)
    for user in User.objects.bulk_create(staff):
        by_role[user.role.role_name].append(user)
    areas = list(SpecializationArea)
    TrainerSpecialization.objects.bulk_create(
        TrainerSpecialization(trainer=t, specialization_area=areas[i % len(areas)],
                              certification_title=f"{areas[i % len(areas)].label} Coach",
                              hourly_pt_rate=Decimal(40 + 5 * i))
        for i, t in enumerate(by_role[RoleName.TRAINER])
    )  # fmt: skip
    return by_role


def _gender(value: str) -> str | None:
    value = value.strip()
    if value in (Gender.MALE, Gender.FEMALE):
        return value
    return Gender.OTHER if value else None  # Non-binary and others → Other (users CHECK)


def seed_members(path: Path, extra: dict[int, dict[str, str]], plans: dict[str, MembershipPlan],
                 role: Role, password: str, skipped: Counter) -> dict[int, Member]:  # fmt: skip
    today = timezone.localdate()
    pending: dict[int, Member] = {}
    for row in _rows(path):
        match = _USER_ID.fullmatch(row["user_id"].strip())
        birth, sign_up = _date(row["birthdate"]), _date(row["sign_up_date"])
        plan_name = row["subscription_plan"].strip()
        plan = plans.get(plan_name)
        first, last = row["first_name"].strip(), row["last_name"].strip()
        if not (match and sign_up and plan and first and last) or sign_up > today:
            skipped["user_bad_row"] += 1
            continue
        if len(first) > 60 or len(last) > 60:
            skipped["user_bad_row"] += 1
            continue
        num = int(match.group(1))
        if num in pending:
            skipped["user_duplicate_id"] += 1
            continue
        phone = (extra.get(num, {}).get("Phone_Number") or "").strip()
        # Names are set below: the source repeats 145 names over 5000 members (docs/10).
        user = User(role=role, password=password, gender=_gender(row["gender"]),
                    birth_date=birth if birth and birth < today else None,
                    phone=phone if 0 < len(phone) <= 20 else None,
                    joined_at=timezone.make_aware(datetime.combine(sign_up, time())))  # fmt: skip
        pending[num] = Member(num, user, plan, sign_up, PLAN_RULES.get(plan_name, PLAN_DEFAULT)[0])
    names = assign_names((num, m.user.gender) for num, m in pending.items())
    for num, m in pending.items():
        m.user.first_name, m.user.last_name = names[num]
        m.user.email = member_email(num, *names[num])
    User.objects.bulk_create([m.user for m in pending.values()], batch_size=BATCH)
    return pending


def read_visits(path: Path, members: dict[int, Member], skipped: Counter) -> None:
    raw: dict[int, list[tuple[datetime, int, datetime, int]]] = defaultdict(list)
    for idx, row in enumerate(_rows(path)):
        match = _USER_ID.fullmatch(row["user_id"].strip())
        member = members.get(int(match.group(1))) if match else None
        if member is None:
            skipped["checkin_unknown_user"] += 1
            continue
        start, end = _local(row["checkin_time"]), _local(row["checkout_time"])
        try:
            calories = int(Decimal(row["calories_burned"].strip()))
        except (InvalidOperation, ValueError):
            calories = -1
        if not (start and end and end > start and 0 <= calories <= SMALLINT_MAX):
            skipped["checkin_bad_row"] += 1
            continue
        if timezone.localtime(start).date() < member.sign_up:
            skipped["pre_signup"] += 1
            continue
        raw[member.num].append((start, idx, end, calories))
    for num, visits in raw.items():
        kept: list[tuple[datetime, datetime, int]] = []
        for start, _idx, end, calories in sorted(visits):  # equal start: earlier source row
            if kept and start == kept[-1][0]:
                skipped["duplicate"] += 1
            elif kept and start < kept[-1][1]:
                skipped["overlap"] += 1
            else:
                kept.append((start, end, calories))
        members[num].visits = kept


def plan_periods(members: dict[int, Member], extra: dict[int, dict[str, str]],
                 skipped: Counter) -> None:  # fmt: skip
    today = timezone.localdate()
    for member in members.values():
        days = member.days
        last = max([timezone.localtime(v[0]).date() for v in member.visits] or [member.sign_up])
        start = member.sign_up
        while start <= last:
            end = start + timedelta(days=days - 1)
            if end >= today:  # never a history period that covers today
                break
            member.periods.append(Period(start, end, SubscriptionStatus.EXPIRED))
            start = end + timedelta(days=1)
        row = extra.get(member.num)
        if row is None:
            continue
        joined = _date(row["Join_Date"])
        chain_end = member.periods[-1].end if member.periods else member.sign_up - timedelta(1)
        if joined is None:
            skipped["join_date_missing"] += 1
        elif joined <= chain_end or joined < member.sign_up:
            skipped["join_overlaps_history"] += 1
        elif joined + timedelta(days=days - 1) >= today:
            skipped["join_period_not_past"] += 1
        else:
            member.periods.append(Period(joined, joined + timedelta(days=days - 1),
                                         SubscriptionStatus.EXPIRED))  # fmt: skip
        if row["Churn"].strip().lower() == "no":
            start = today - timedelta(days=20 + member.num % 8)
            if member.periods and start <= member.periods[-1].end:
                skipped["current_overlaps_history"] += 1
            else:
                member.current = Period(start, start + timedelta(days=days - 1),
                                        SubscriptionStatus.PENDING)  # fmt: skip


def seed_subscriptions(members: dict[int, Member], receptionists: list[User]) -> list[User]:
    """Insert the periods and one Membership payment each; returns the active members."""
    subs: list[MemberSubscription] = []
    for m in members.values():
        for p in [*m.periods, *([m.current] if m.current else [])]:
            pt = m.plan.includes_pt_sessions if p.status == SubscriptionStatus.PENDING else 0
            subs.append(MemberSubscription(member=m.user, plan=m.plan, start_date=p.start,
                                           end_date=p.end, status=p.status,
                                           remaining_pt_sessions=pt))  # fmt: skip
    MemberSubscription.objects.bulk_create(subs, batch_size=BATCH)
    payments = []
    for i, sub in enumerate(subs):
        method = METHODS[i % len(METHODS)]
        desk = receptionists[i % len(receptionists)] if method == PaymentMethod.CASH else None
        paid_at = timezone.make_aware(datetime.combine(sub.start_date, time(9)))
        payments.append(Payment(member=sub.member, subscription=sub, amount=sub.plan.price,
                                transaction_type=TransactionType.MEMBERSHIP,
                                payment_method=method, staff=desk, paid_at=paid_at))  # fmt: skip
    Payment.objects.bulk_create(payments, batch_size=BATCH)  # Trigger 4: Pending → Active
    return [m.user for m in members.values() if m.current]


def _status_on(day: date, periods: list[Period]) -> str:
    """Trigger 3's decision (K33 (5)) for a past day; seeded history has no Frozen/Cancelled."""
    if any(p.start <= day <= p.end for p in periods):
        return CheckinStatus.APPROVED
    started = [p for p in periods if p.start <= day]
    return CheckinStatus.REJECTED_EXPIRED if started else CheckinStatus.REJECTED_NO_SUB


def _checkins(members: dict[int, Member], desk: list[User]) -> Iterator[Checkin]:
    i = 0
    for m in members.values():
        for start, end, calories in m.visits:
            slot = i % 10
            if slot < 7:
                method = AccessMethod.QR_PASS
            elif slot < 9:
                method = AccessMethod.RFID_CARD
            else:
                method = AccessMethod.RECEPTION_DESK
            verifier = desk[i % len(desk)] if method == AccessMethod.RECEPTION_DESK else None
            status = _status_on(timezone.localtime(start).date(), m.periods)
            yield Checkin(member=m.user, checkin_time=start, checkout_time=end,
                          access_method=method, calories_estimated=calories,
                          verified_by=verifier, checkin_status=status)  # fmt: skip
            i += 1


def seed_checkins(members: dict[int, Member], desk: list[User]) -> int:
    """K33 (4): Trigger 3 is disabled only inside this transaction."""
    count = 0
    with connection.cursor() as cur:
        cur.execute(f"ALTER TABLE attendance_checkins DISABLE TRIGGER {TRIGGER_3}")
        batch: list[Checkin] = []
        for row in _checkins(members, desk):
            batch.append(row)
            if len(batch) == BATCH:
                count += len(Checkin.objects.bulk_create(batch))
                batch = []
        count += len(Checkin.objects.bulk_create(batch))
        # ALTER TABLE refuses while the new rows' deferred FK checks are pending: run them now.
        # Every deferrable constraint of the schema is INITIALLY DEFERRED, so DEFERRED restores
        # the transaction's state.
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cur.execute("SET CONSTRAINTS ALL DEFERRED")
        cur.execute(f"ALTER TABLE attendance_checkins ENABLE TRIGGER {TRIGGER_3}")
    return count


def seed_exercises(path: Path, skipped: Counter) -> list[Exercise]:
    """One row per Title: a row with a description wins, then the earlier source row."""
    best: dict[str, tuple[int, int, dict[str, str]]] = {}
    for idx, row in enumerate(_rows(path)):
        title, part = row["Title"].strip(), row["BodyPart"].strip()
        if not title or len(title) > 120 or not part or len(part) > 40:
            skipped["exercise_bad_row"] += 1
            continue
        rank = (0 if row["Desc"].strip() else 1, idx)
        if title in best:
            skipped["exercise_duplicate_title"] += 1
            if rank >= best[title][:2]:
                continue
        best[title] = (*rank, row)
    exercises = []
    for title, (_has, _idx, row) in sorted(best.items(), key=lambda kv: kv[1][1]):
        equipment, level = row["Equipment"].strip(), row["Level"].strip()
        if not equipment or equipment == "None" or len(equipment) > 60:
            equipment = None
        exercises.append(Exercise(exercise_name=title, target_muscle_group=row["BodyPart"].strip(),
                                  equipment_required=equipment,
                                  difficulty_level=level if level in DifficultyLevel.values
                                  else None,
                                  instructions=row["Desc"].strip() or None))  # fmt: skip
    return Exercise.objects.bulk_create(exercises, batch_size=BATCH)


def _words(value: str) -> str:
    """Upper-case each word's first letter, keep the rest ("3/4 sit-up" -> "3/4 Sit-up")."""
    return " ".join(w[:1].upper() + w[1:] for w in value.split())


def read_exercise_json(path: Path) -> list[dict]:
    """hasaneyldrm/exercises-dataset `data/exercises.json` (MIT, docs/10). Raises SeedError."""
    if not path.is_file():
        raise SeedError(f"Exercise file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise SeedError(f"{path.name}: not valid JSON.") from exc
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise SeedError(f"{path.name}: expected a JSON array of objects.")
    missing = [k for k in ("name", "target", "equipment", "instruction_steps")
               if data and k not in data[0]]  # fmt: skip
    if missing:
        raise SeedError(f"{path.name}: missing field(s): {', '.join(missing)}")
    return data


# MIT vocabulary -> the megaGym words already in the table, so one filter finds both sources
# (docs/10). Only plain synonyms are mapped; anything else keeps its own name, title-cased.
MIT_TARGET = {
    "abs": "Abdominals", "pectorals": "Chest", "delts": "Shoulders", "upper back": "Middle Back",
    "quads": "Quadriceps", "spine": "Lower Back", "levator scapulae": "Neck",
    "cardiovascular system": "Cardio",
}  # fmt: skip
MIT_EQUIPMENT = {
    "body weight": "Body Only", "olympic barbell": "Barbell", "band": "Bands",
    "resistance band": "Bands", "kettlebell": "Kettlebells", "stability ball": "Exercise Ball",
    "ez barbell": "E-Z Curl Bar", "roller": "Foam Roll", "leverage machine": "Machine",
    "smith machine": "Machine", "sled machine": "Machine",
}  # fmt: skip


def exercise_key(name: str) -> str:
    """Spelling-insensitive name ("3/4 Sit-up" and "3/4 sit up" are one exercise)."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())


def _mit_row(item: dict) -> Exercise | None:
    raw = str(item.get("name") or "").strip()
    target = str(item.get("target") or "").strip().lower()
    target = MIT_TARGET.get(target) or _words(target)
    if not raw or len(raw) > 120 or not target or len(target) > 40:
        return None
    equipment = str(item.get("equipment") or "").strip().lower()
    equipment = (MIT_EQUIPMENT.get(equipment) or _words(equipment)) or None
    if equipment and len(equipment) > 60:
        equipment = None
    steps = (item.get("instruction_steps") or {}).get("en") or []
    text = "\n".join(f"{n}. {str(s).strip()}" for n, s in enumerate(steps, 1) if str(s).strip())
    # No difficulty: the MIT data has none and none is invented (NFR-05).
    return Exercise(exercise_name=_words(raw), target_muscle_group=target,
                    equipment_required=equipment, instructions=text or None)  # fmt: skip


def merge_exercises_json(items: list[dict], skipped: Counter) -> Counter:
    """Add-only (docs/04 K43 (4)): an exercise already in the table (same `exercise_key`) is
    kept as it is, except that empty instructions take the MIT steps; every other MIT exercise
    is inserted. Running it again changes nothing. Returns added / filled / already_present."""
    existing: dict[str, Exercise] = {}
    for ex in Exercise.objects.order_by("exercise_id").only("exercise_name", "instructions"):
        existing.setdefault(exercise_key(ex.exercise_name), ex)
    result: Counter = Counter()
    new: dict[str, Exercise] = {}
    fill: dict[int, Exercise] = {}
    for item in items:
        row = _mit_row(item)
        if row is None:
            skipped["exercise_bad_row"] += 1
            continue
        key = exercise_key(row.exercise_name)
        if key in new:
            skipped["exercise_duplicate_title"] += 1
            continue
        current = existing.get(key)
        if current is None:
            new[key] = row
            continue
        result["already_present"] += 1
        if row.instructions and not (current.instructions or "").strip():
            current.instructions = row.instructions
            fill[current.pk] = current
        existing[key] = current  # a second MIT spelling of it is just "present" again
    Exercise.objects.bulk_create(new.values(), batch_size=BATCH)
    Exercise.objects.bulk_update(fill.values(), ["instructions"], batch_size=BATCH)
    result.update(added=len(new), filled=len(fill))
    return result


def import_exercises(path: Path) -> tuple[Counter, Counter]:
    """`manage.py import_exercises`: the merge above on its own, in one audited transaction.
    The file is read and checked before anything is written. Caller audits the command."""
    items = read_exercise_json(path)
    skipped: Counter = Counter()
    with audited_atomic():
        result = merge_exercises_json(items, skipped)
    return result, skipped


def _favorite(keyword: str | None, exercises: list[Exercise]) -> Exercise | None:
    if not keyword:
        return None
    exact = FAVORITE_EXACT.get(keyword)
    by_name = {e.exercise_name.lower(): e for e in exercises}
    if exact and exact in by_name:
        return by_name[exact]
    return next((e for e in exercises if keyword in e.exercise_name.lower()), None)


def seed_programs(trainers: list[User], exercises: list[Exercise]) -> None:
    goals = list(ProgramGoal)
    picks = exercises[:4]
    for i, trainer in enumerate(trainers):
        program = WorkoutProgram.objects.create(trainer=trainer, is_template=True,
                                                program_name=f"Starter template {i + 1}",
                                                goal=goals[i % len(goals)])  # fmt: skip
        ProgramExercise.objects.bulk_create(
            ProgramExercise(program=program, exercise=ex, day_of_week=1, order_index=n + 1,
                            target_sets=3, target_reps=10, target_rpe=Decimal("7.5"),
                            rest_seconds=90)
            for n, ex in enumerate(picks)
        )  # fmt: skip


def seed_workout_logs(members: dict[int, Member], extra: dict[int, dict[str, str]],
                      exercises: list[Exercise], skipped: Counter) -> int:  # fmt: skip
    """Favorite_Exercise and Total_Weight_Lifted_kg only shape the logs (docs/10)."""
    today = timezone.localdate()
    logs = []
    for num, row in extra.items():
        member = members.get(num)
        exercise = _favorite(FAVORITE_KEYWORD.get(row["Favorite_Exercise"].strip()), exercises)
        last = _date(row["Last_Visit_Date"])
        try:
            total = Decimal(row["Total_Weight_Lifted_kg"].strip())
        except InvalidOperation:
            total = None
        if member is None or exercise is None or last is None or last > today or not total:
            skipped["workout_log_source_incomplete"] += 1
            continue
        step = Decimal("2.5")
        base = min(max((total / 100 / step).to_integral_value() * step, Decimal(5)), Decimal(250))
        for k in range(4):
            logs.append(MemberWorkoutLog(member=member.user, exercise=exercise,
                                         performed_date=last - timedelta(weeks=3 - k),
                                         sets_completed=3, reps_completed=10,
                                         weight_kg=base + step * k,
                                         rpe=Decimal("7.0") + Decimal("0.5") * k))  # fmt: skip
    return len(MemberWorkoutLog.objects.bulk_create(logs, batch_size=BATCH))


def seed_classes(trainers: list[User], rooms: list[Room], active: list[User]) -> int:
    """Weekly classes 4 weeks back and 1 ahead; t and t+5 differ in hour, so no overlaps."""
    now = timezone.localtime()
    monday = now.date() - timedelta(days=now.weekday())
    areas = {s.trainer_id: s.specialization_area for s in
             TrainerSpecialization.objects.filter(trainer__in=trainers)}  # fmt: skip
    classes = []
    for week in range(-4, 2):
        for t, trainer in enumerate(trainers):
            room = rooms[t % len(rooms)]
            day = monday + timedelta(weeks=week, days=t % 5)
            start, end = time(17 + t // 5), time(18 + t // 5)
            done = timezone.make_aware(datetime.combine(day, end)) <= now
            classes.append(ClassSchedule(
                trainer=trainer, room=room, class_title=f"{areas[trainer.pk]} Class",
                category=areas[trainer.pk], schedule_date=day, start_time=start, end_time=end,
                recurrence_rule="NONE", max_participants=min(20, room.max_capacity),
                status=ScheduleStatus.COMPLETED if done else ScheduleStatus.SCHEDULED))  # fmt: skip
    ClassSchedule.objects.bulk_create(classes)
    starts = {s.member_id: s.start_date for s in MemberSubscription.objects.filter(
        member__in=active, status=SubscriptionStatus.ACTIVE)}  # fmt: skip
    bookings = []
    for cls in classes:
        if cls.status != ScheduleStatus.COMPLETED:
            continue
        who = [u for u in active
               if u.pk in starts and starts[u.pk] <= cls.schedule_date
               and (u.pk + cls.pk) % 3 == 0][: cls.max_participants]  # fmt: skip
        for user in who:
            attended = (user.pk + cls.pk) % 5 != 0
            started = timezone.make_aware(datetime.combine(cls.schedule_date, cls.start_time))
            bookings.append(
                ClassBooking(
                    schedule=cls,
                    member=user,
                    checked_in_at=started if attended else None,
                    booking_status=BookingStatus.ATTENDED if attended else BookingStatus.NO_SHOW,
                )
            )
    return len(ClassBooking.objects.bulk_create(bookings, batch_size=BATCH))  # Trigger 2 counts


def seed_announcements(owner: User, roles: dict[str, Role]) -> None:
    now = timezone.now()
    Announcement.objects.bulk_create([
        Announcement(author=owner, title="Welcome to GymMng", is_pinned=True,
                     body_text="Opening hours and class times are on the portal.",
                     priority_level=Priority.NORMAL),
        Announcement(author=owner, title="Trainer meeting", target_role=roles[RoleName.TRAINER],
                     body_text="Monthly trainer meeting on Friday at 10:00.",
                     priority_level=Priority.HIGH, expires_at=now + timedelta(days=14)),
        Announcement(author=owner, title="Pool maintenance",
                     body_text="The pool area is closed for maintenance this weekend.",
                     priority_level=Priority.LOW, expires_at=now + timedelta(days=7)),
    ])  # fmt: skip


# --- entry point ---------------------------------------------------------------------------


def run(folder: Path, exercises_json: Path | None = None) -> tuple[Counter, Counter]:
    """(loaded counts, skipped counts). Caller wraps it in audit_cli_execution().
    With `exercises_json` the MIT exercises are merged into the megaGym ones (docs/04 K43 (4))."""
    paths = resolve_files(folder)
    items = read_exercise_json(exercises_json) if exercises_json is not None else None
    raw_password = os.environ.get("SEED_USER_PASSWORD") or None  # dev only (docs/10)
    password = make_password(raw_password)
    loaded, skipped = Counter(), Counter()
    with audited_atomic():
        _ensure_empty()
        roles = {r.role_name: r for r in Role.objects.all()}
        extra: dict[int, dict[str, str]] = {}
        for row in _rows(paths["members"]):
            if row["Member_ID"].strip().isdigit():
                extra[int(row["Member_ID"])] = row
            else:
                skipped["member_bad_row"] += 1
        plans = seed_plans(paths["plans"], skipped)
        rooms = seed_rooms(paths["locations"], skipped)
        if not plans or not rooms:
            raise SeedError("No usable plan or location row.")
        staff = seed_staff(roles, password)
        members = seed_members(paths["users"], extra, plans, roles[RoleName.MEMBER], password,
                               skipped)  # fmt: skip
        read_visits(paths["checkins"], members, skipped)
        plan_periods(members, extra, skipped)
        active = seed_subscriptions(members, staff[RoleName.RECEPTIONIST])
        loaded["checkins"] = seed_checkins(members, staff[RoleName.RECEPTIONIST])
        exercises = seed_exercises(paths["exercises"], skipped)
        if items is not None:  # megaGym first, then the MIT exercises it lacks (K43 (4))
            loaded.update({f"exercises_json_{k}": v
                           for k, v in merge_exercises_json(items, skipped).items()})  # fmt: skip
            exercises = list(Exercise.objects.order_by("exercise_id"))
        seed_programs(staff[RoleName.TRAINER], exercises)
        loaded["workout_logs"] = seed_workout_logs(members, extra, exercises, skipped)
        loaded["bookings"] = seed_classes(staff[RoleName.TRAINER], rooms, active)
        seed_announcements(staff[RoleName.OWNER][0], roles)
        loaded.update(plans=len(plans), rooms=len(rooms), members=len(members),
                      active_members=len(active), exercises=len(exercises),
                      subscriptions=MemberSubscription.objects.count())  # fmt: skip
    return loaded, skipped
