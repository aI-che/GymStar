"""L1b member portal (docs/04 K40): classes (book / cancel, HTMX partials) and workouts."""

from django import forms
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.guards import roles
from apps.accounts.policies import pr_volume_for, roster_for, workout_logs_for
from apps.core.errors import BusinessError
from apps.scheduling.bookings import book_class, cancel_booking
from apps.scheduling.models import ClassBooking, TrainerDailyRoster
from apps.training.models import WorkoutProgram
from apps.training.services import log_workout

from .dates import local_today
from .exercise_picker import ExercisePickField
from .messages import explain
from .progress import muscle_volumes, progress


def _is_htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _statuses(user, schedule_ids) -> dict[int, str]:
    rows = ClassBooking.objects.filter(member=user, schedule_id__in=list(schedule_ids))
    return dict(rows.values_list("schedule_id", "booking_status"))


def _mine(user):
    rows = ClassBooking.objects.filter(member=user).select_related("schedule")
    return rows.order_by("-schedule__schedule_date", "-schedule__start_time")[:30]


@roles("Member")
def classes(request):
    upcoming = list(roster_for(request.user)[:100])
    status = _statuses(request.user, (c.schedule_id for c in upcoming))
    rows = [{"c": c, "status": status.get(c.schedule_id)} for c in upcoming]
    return render(request, "portal/member/classes.html",
                  {"rows": rows, "mine": _mine(request.user), "title": "Classes"})  # fmt: skip


def _booking_action(request, schedule_id: int, action, done: str):
    error = None
    try:
        action(request.user.pk, schedule_id)
    except BusinessError as exc:
        error = explain(exc)
    if not _is_htmx(request):
        (messages.error if error else messages.success)(request, error or done)
        return redirect("member_classes")
    row = TrainerDailyRoster.objects.filter(schedule_id=schedule_id).first()
    if row is None:  # No class to redraw (the row partial would 500)
        raise Http404
    status = _statuses(request.user, [schedule_id]).get(schedule_id)
    # The row, plus "My bookings" swapped out of band so the side list stays current.
    return render(request, "portal/member/_booking_response.html", {
        "row": {"c": row, "status": status}, "error": error, "done": None if error else done,
        "mine": _mine(request.user), "oob": True,
    })  # fmt: skip


@roles("Member")
@require_POST
def book(request, schedule_id: int):
    return _booking_action(request, schedule_id, book_class, "You are booked.")


@roles("Member")
@require_POST
def cancel(request, schedule_id: int):
    return _booking_action(request, schedule_id, cancel_booking, "Your place was cancelled.")


# --- workouts --------------------------------------------------------------------------------


class LogForm(forms.Form):
    exercise = ExercisePickField(label="Exercise")
    sets_completed = forms.IntegerField(label="Sets", min_value=1, max_value=32767)
    reps_completed = forms.IntegerField(label="Reps", min_value=1, max_value=32767)
    weight_kg = forms.DecimalField(label="Weight (kg)", min_value=0, max_digits=6,
                                   decimal_places=2)  # fmt: skip
    rpe = forms.DecimalField(label="RPE (1–10)", min_value=1, max_value=10, max_digits=3,
                             decimal_places=1, required=False)  # fmt: skip
    program = forms.ModelChoiceField(queryset=WorkoutProgram.objects.none(), required=False,
                                     empty_label="No program")  # fmt: skip
    performed_date = forms.DateField(label="Date (empty = today)", required=False,
                                     widget=forms.DateInput(attrs={"type": "date"}))  # fmt: skip
    member_comment = forms.CharField(label="Comment", required=False, max_length=500)

    def __init__(self, member, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["program"].queryset = WorkoutProgram.objects.filter(  # type: ignore[attr-defined]
            member=member, is_template=False
        ).order_by("-program_id")

    def clean_performed_date(self):
        value = self.cleaned_data.get("performed_date")
        if value is not None and value > local_today():
            raise forms.ValidationError("The date cannot be in the future.")
        return value


@roles("Member")
def workouts(request):
    form = LogForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            log_workout(
                member_id=request.user.pk, exercise_id=data["exercise"].pk,
                sets_completed=data["sets_completed"], reps_completed=data["reps_completed"],
                weight_kg=data["weight_kg"], rpe=data["rpe"],
                program_id=data["program"].pk if data["program"] else None,
                performed_date=data["performed_date"],
                member_comment=data["member_comment"] or None,
            )  # fmt: skip
        except BusinessError as exc:
            form.add_error(None, explain(exc))
        else:
            messages.success(request, "Workout logged.")
            return redirect("member_workouts")
    programs = (WorkoutProgram.objects.filter(member=request.user)
                .prefetch_related("slots").order_by("-program_id"))  # fmt: skip
    logs = (workout_logs_for(request.user).select_related("exercise")
            .order_by("-performed_date", "-log_id")[:20])  # fmt: skip
    prs = pr_volume_for(request.user).order_by("exercise_name")
    return render(request, "portal/member/workouts.html", {
        "form": form, "programs": programs, "logs": logs, "prs": prs, "title": "Workouts",
        "progress": {"series": progress(workout_logs_for(request.user))},
        "volumes": muscle_volumes(prs),
    })  # fmt: skip
