"""Object-level rules of docs/09 ("kendi", "kendi üyeleri") for the view layer (docs/04 K39
(4)). Lock-free reads; a view calls the predicate before the service. The services keep their
own refusals (mark_attendance, add_trainer_feedback check the actor themselves).

"Own members" of a trainer: members with one of the trainer's programs, or with an Attended
booking in one of the trainer's classes (docs/09 footnote, consistent with R5).
"""

from typing import Any

from django.db import connection
from django.db.models import BooleanField, QuerySet
from django.db.models.expressions import RawSQL

from apps.facilities.models import Checkin
from apps.scheduling.models import TrainerDailyRoster
from apps.training.models import MemberPrAndVolume, MemberWorkoutLog

from .rbac import Scope, grant

DESK = frozenset({"Owner", "Manager", "Receptionist"})

_OWN_MEMBERS = (
    "SELECT member_id FROM workout_programs WHERE trainer_id = %s AND member_id IS NOT NULL"
    " UNION SELECT b.member_id FROM class_bookings b"
    " JOIN class_schedules c ON c.schedule_id = b.schedule_id"
    " WHERE c.trainer_id = %s AND b.booking_status = 'Attended'"
)
_SUBSCRIPTION_MEMBER = "SELECT member_id FROM member_subscriptions WHERE subscription_id = %s"
_FUTURE = "schedule_date + start_time > fn_local_now()"


def _active(user: Any) -> bool:
    return bool(getattr(user, "is_authenticated", False) and getattr(user, "is_active", False))


def _role(user: Any) -> str | None:
    return user.role.role_name if _active(user) else None


def _is_desk(user: Any) -> bool:
    return _role(user) in DESK


def _is_self_member(user: Any, member_id: int) -> bool:
    return _role(user) == "Member" and user.pk == member_id


def own_member_ids(trainer_id: int) -> list[int]:
    with connection.cursor() as cur:
        cur.execute(_OWN_MEMBERS, [trainer_id, trainer_id])
        return [row[0] for row in cur.fetchall()]


def is_own_member(user: Any, member_id: int) -> bool:
    """True when `user` is an active Trainer and `member_id` one of their members."""
    return _role(user) == "Trainer" and member_id in own_member_ids(user.pk)


def _own_members_sql(user: Any) -> RawSQL:
    return RawSQL(_OWN_MEMBERS, [user.pk, user.pk])  # noqa: S611 - constant SQL, bound params


# --- predicates ---------------------------------------------------------------------------


def can_act_for_member(user: Any, member_id: int) -> bool:
    """Book / cancel a class, view own bookings: the member, or front-desk staff."""
    return _is_self_member(user, member_id) or _is_desk(user)


def can_manage_subscription(user: Any, subscription_id: int) -> bool:
    """Freeze / unfreeze early (K11): front-desk staff, or the Member who owns it."""
    if _is_desk(user):
        with connection.cursor() as cur:
            cur.execute(_SUBSCRIPTION_MEMBER, [subscription_id])
            return cur.fetchone() is not None
    if _role(user) != "Member":
        return False
    with connection.cursor() as cur:
        cur.execute(_SUBSCRIPTION_MEMBER, [subscription_id])
        row = cur.fetchone()
    return row is not None and row[0] == user.pk


def can_log_workout(user: Any, member_id: int) -> bool:
    """log_workout: only the member themself (docs/09 member_workout_logs: CRUD kendi)."""
    return _is_self_member(user, member_id)


def can_use_pt_session(user: Any, member_id: int) -> bool:
    """R7 use_pt_session (K38 (6)): front-desk staff, or a trainer of the member."""
    return _is_desk(user) or is_own_member(user, member_id)


def can_view_member(user: Any, member_id: int) -> bool:
    """users R: oneself, front-desk staff, or a trainer of the member."""
    return (
        (_active(user) and user.pk == member_id) or _is_desk(user) or is_own_member(user, member_id)
    )


# --- scoped reads -------------------------------------------------------------------------


def _scoped(user: Any, table: str, qs: QuerySet, member_field: str = "member_id") -> QuerySet:
    scope = grant(user, table, "R")
    if scope == Scope.ALL:
        return qs
    if scope == Scope.OWN:
        return qs.filter(**{member_field: user.pk})
    if scope == Scope.OWN_MEMBERS:
        return qs.filter(**{f"{member_field}__in": _own_members_sql(user)})
    return qs.none()


def roster_for(user: Any) -> QuerySet[TrainerDailyRoster]:
    """View 2: staff all, trainer own classes, member upcoming Scheduled classes."""
    qs = TrainerDailyRoster.objects.all()
    scope = grant(user, "vw_trainer_daily_roster", "R")
    if scope == Scope.OWN:
        return qs.filter(trainer_id=user.pk)
    if scope == Scope.FUTURE:
        future = RawSQL(_FUTURE, [], output_field=BooleanField())  # noqa: S611
        return qs.alias(upcoming=future).filter(upcoming=True, status="Scheduled")
    return qs if scope == Scope.ALL else qs.none()


def pr_volume_for(user: Any) -> QuerySet[MemberPrAndVolume]:
    """View 3: Owner/Manager all, trainer own members, member themself."""
    return _scoped(user, "vw_member_pr_and_volume", MemberPrAndVolume.objects.all())


def workout_logs_for(user: Any) -> QuerySet[MemberWorkoutLog]:
    return _scoped(user, "member_workout_logs", MemberWorkoutLog.objects.all())


def checkins_for(user: Any) -> QuerySet[Checkin]:
    return _scoped(user, "attendance_checkins", Checkin.objects.all())
