"""Training: exercise catalogue, workout programs (templates and member copies), logged sets
and View 3 (docs/02 §1, docs/04 K36). SP 2 clones a template; services in services.py."""

from decimal import Decimal
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.db.models import F, Func, Q

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


class DifficultyLevel(models.TextChoices):
    BEGINNER = "Beginner"
    INTERMEDIATE = "Intermediate"
    EXPERT = "Expert"


class ProgramGoal(models.TextChoices):
    HYPERTROPHY = "Hypertrophy"
    FAT_LOSS = "Fat_Loss"
    STRENGTH = "Strength"
    MOBILITY = "Mobility"


class LocalToday(Func):
    """SQL `fn_local_today()`: the local business day (K15), for DEFAULT columns."""

    template = "fn_local_today()"
    output_field = models.DateField()  # pyright: ignore[reportAssignmentType]  # stubs: cached_property; class attr is Django's Func pattern


RPE_MIN, RPE_MAX = Decimal("1.0"), Decimal("10.0")


class Exercise(models.Model):
    exercise_id = models.BigAutoField(primary_key=True)
    exercise_name = models.CharField(max_length=120, unique=True)
    target_muscle_group = models.CharField(max_length=40)
    equipment_required = models.CharField(max_length=60, null=True, blank=True)  # noqa: DJ001
    difficulty_level = models.CharField(  # noqa: DJ001 - documented as nullable
        max_length=12, choices=DifficultyLevel.choices, null=True, blank=True
    )
    instructions = models.TextField(null=True, blank=True)  # noqa: DJ001

    objects: models.Manager["Exercise"] = models.Manager()

    class Meta:
        db_table = "exercises"
        constraints = [
            models.CheckConstraint(
                condition=Q(difficulty_level__in=DifficultyLevel.values),
                name="exercises_difficulty_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.exercise_name


class WorkoutProgram(models.Model):
    slots: "RelatedManager[ProgramExercise]"  # reverse FK (related_name)
    program_id = models.BigAutoField(primary_key=True)
    trainer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="authored_programs"
    )
    # NULL = template (is_template mirrors it, CHECK below).
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="workout_programs",
    )
    program_name = models.CharField(max_length=100)
    goal = models.CharField(max_length=12, choices=ProgramGoal.choices)
    is_template = models.BooleanField(default=False, db_default=False)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    trainer_notes = models.TextField(null=True, blank=True)  # noqa: DJ001

    objects: models.Manager["WorkoutProgram"] = models.Manager()

    class Meta:
        db_table = "workout_programs"
        constraints = [
            models.CheckConstraint(
                condition=Q(goal__in=ProgramGoal.values), name="workout_programs_goal_valid"
            ),
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gt=F("start_date")),
                name="workout_programs_end_after_start",
            ),
            models.CheckConstraint(
                condition=Q(is_template=True, member__isnull=True)
                | Q(is_template=False, member__isnull=False),
                name="workout_programs_template_iff_no_member",
            ),
        ]

    def __str__(self) -> str:
        return self.program_name


class ProgramExercise(models.Model):
    # FK id attributes for the type checker (django-stubs without the mypy plugin)
    program_id: int
    exercise_id: int
    prog_exercise_id = models.BigAutoField(primary_key=True)
    program = models.ForeignKey(WorkoutProgram, on_delete=models.CASCADE, related_name="slots")
    exercise = models.ForeignKey(Exercise, on_delete=models.PROTECT, related_name="+")
    day_of_week = models.SmallIntegerField()
    order_index = models.SmallIntegerField()
    target_sets = models.SmallIntegerField()
    target_reps = models.SmallIntegerField()
    target_rpe = models.DecimalField(max_digits=3, decimal_places=1, null=True, blank=True)
    rest_seconds = models.SmallIntegerField(null=True, blank=True)

    objects: models.Manager["ProgramExercise"] = models.Manager()

    class Meta:
        db_table = "program_exercises"
        constraints = [
            models.CheckConstraint(
                condition=Q(("day_of_week__gte", 1), ("day_of_week__lte", 7)),
                name="program_exercises_day_of_week_range",
            ),
            models.CheckConstraint(
                condition=Q(order_index__gt=0), name="program_exercises_order_index_positive"
            ),
            models.CheckConstraint(
                condition=Q(target_sets__gt=0), name="program_exercises_target_sets_positive"
            ),
            models.CheckConstraint(
                condition=Q(target_reps__gt=0), name="program_exercises_target_reps_positive"
            ),
            models.CheckConstraint(
                condition=Q(("target_rpe__gte", RPE_MIN), ("target_rpe__lte", RPE_MAX)),
                name="program_exercises_target_rpe_range",
            ),
            models.CheckConstraint(
                condition=Q(rest_seconds__gte=0),
                name="program_exercises_rest_seconds_non_negative",
            ),
            models.UniqueConstraint(
                fields=["program", "day_of_week", "order_index"], name="program_exercises_slot_key"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.program_id} d{self.day_of_week}#{self.order_index}"


class MemberWorkoutLog(models.Model):
    """One row = sets_completed × reps_completed at one weight (S4)."""

    log_id = models.BigAutoField(primary_key=True)
    # RESTRICT: a log is history (K9, K36 (1)).
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="workout_logs"
    )
    exercise = models.ForeignKey(Exercise, on_delete=models.PROTECT, related_name="+")
    program = models.ForeignKey(
        WorkoutProgram, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs"
    )
    performed_date = models.DateField(db_default=LocalToday())
    sets_completed = models.SmallIntegerField()
    reps_completed = models.SmallIntegerField()
    weight_kg = models.DecimalField(max_digits=6, decimal_places=2)
    rpe = models.DecimalField(max_digits=3, decimal_places=1, null=True, blank=True)
    member_comment = models.TextField(null=True, blank=True)  # noqa: DJ001
    trainer_feedback = models.TextField(null=True, blank=True)  # noqa: DJ001 - R5, card H2

    objects: models.Manager["MemberWorkoutLog"] = models.Manager()

    class Meta:
        db_table = "member_workout_logs"
        constraints = [
            models.CheckConstraint(
                condition=Q(sets_completed__gt=0), name="workout_logs_sets_positive"
            ),
            models.CheckConstraint(
                condition=Q(reps_completed__gt=0), name="workout_logs_reps_positive"
            ),
            models.CheckConstraint(
                condition=Q(weight_kg__gte=0), name="workout_logs_weight_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(("rpe__gte", RPE_MIN), ("rpe__lte", RPE_MAX)),
                name="workout_logs_rpe_range",
            ),
        ]
        indexes = [
            models.Index(
                fields=["member", "exercise", "performed_date"],
                name="workout_logs_member_ex_date",
            ),
        ]

    def __str__(self) -> str:
        return f"Log {self.log_id}"


class MemberPrAndVolume(models.Model):
    """View 3 vw_member_pr_and_volume (db/sql/vw_member_pr_and_volume.sql), read-only."""

    pk = models.CompositePrimaryKey("member", "exercise")
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.DO_NOTHING, related_name="+"
    )
    exercise = models.ForeignKey(Exercise, on_delete=models.DO_NOTHING, related_name="+")
    exercise_name = models.CharField(max_length=120)
    target_muscle_group = models.CharField(max_length=40)
    personal_record_kg = models.DecimalField(max_digits=6, decimal_places=2)
    estimated_1rm_kg = models.DecimalField(max_digits=12, decimal_places=2)
    total_volume_kg = models.DecimalField(max_digits=24, decimal_places=2)
    muscle_group_volume_kg = models.DecimalField(max_digits=24, decimal_places=2)
    log_count = models.BigIntegerField()
    last_performed_date = models.DateField()

    objects: models.Manager["MemberPrAndVolume"] = models.Manager()

    class Meta:
        managed = False
        db_table = "vw_member_pr_and_volume"

    def __str__(self) -> str:
        return f"{self.member_id}:{self.exercise_id}"  # type: ignore[attr-defined]
