"""Workout progress for charts (docs/15 §6, U6/U7): heaviest set per exercise and day from
member_workout_logs, and volume per muscle group from View 3. The caller passes querysets
already scoped by apps/accounts/policies.py (trainer: own members, member: themself)."""

from django.db.models import Count, Max, QuerySet

from apps.training.models import MemberPrAndVolume, MemberWorkoutLog

MAX_EXERCISES = 12  # the most-logged ones; a chart with more lines is unreadable
MAX_POINTS = 60  # latest days per exercise


def progress(logs: QuerySet[MemberWorkoutLog]) -> list[dict]:
    """[{exercise, points: [{date, kg}]}], most-logged exercise first."""
    top = list(
        logs.values("exercise_id", "exercise__exercise_name")
        .annotate(n=Count("pk"))
        .order_by("-n", "exercise__exercise_name")[:MAX_EXERCISES]
    )
    if not top:
        return []
    days = (
        logs.filter(exercise_id__in=[t["exercise_id"] for t in top])
        .values("exercise_id", "performed_date")
        .annotate(kg=Max("weight_kg"))
        .order_by("exercise_id", "performed_date")
    )
    by_exercise: dict[int, list[dict]] = {t["exercise_id"]: [] for t in top}
    for d in days:
        by_exercise[d["exercise_id"]].append(
            {"date": d["performed_date"].isoformat(), "kg": float(d["kg"])}
        )
    return [
        {
            "exercise": t["exercise__exercise_name"],
            "points": by_exercise[t["exercise_id"]][-MAX_POINTS:],
        }
        for t in top
    ]


def muscle_volumes(prs: QuerySet[MemberPrAndVolume]) -> dict[str, float]:
    """{muscle group: kg}. View 3 repeats the group total on every exercise row of the group."""
    out: dict[str, float] = {}
    for group, volume in prs.values_list("target_muscle_group", "muscle_group_volume_kg"):
        if group:
            out[group] = max(out.get(group, 0.0), float(volume or 0))
    return out
