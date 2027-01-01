"""L2 trainer portal (docs/04 K40): own classes + attendance, own members + PT sessions,
workout feedback, programs. Object rules come from apps/accounts/policies.py (docs/09
"kendi" / "kendi üyeleri"); someone else's class or member is a 404, never a hint."""

from django import forms
from django.contrib import messages
from django.db.models import OuterRef, Subquery
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.guards import roles
from apps.accounts.models import User
from apps.accounts.policies import (
    is_own_member,
    own_member_ids,
    pr_volume_for,
    roster_for,
    workout_logs_for,
)
from apps.accounts.throttle import MEMBER_LOOKUP
from apps.core.errors import BusinessError
from apps.memberships.models import PERIOD_STATUSES, MemberSubscription
from apps.memberships.pt_sessions import use_pt_session
from apps.scheduling.bookings import mark_attendance
from apps.scheduling.models import ClassBooking, ClassSchedule
from apps.training.models import MemberWorkoutLog, ProgramGoal, WorkoutProgram
from apps.training.services import (
    ExerciseSlot,
    add_trainer_feedback,
    clone_workout_program,
    create_program,
)

from .dates import local_today
from .exercise_picker import ExercisePickField
from .member_activity import _is_htmx
from .messages import explain
from .progress import muscle_volumes, progress

trainer_only = roles("Trainer")


def _own_class(user, schedule_id: int) -> ClassSchedule:
    found = ClassSchedule.objects.filter(pk=schedule_id, trainer=user).first()
    if found is None:
        raise Http404
    return found


def _own_member(user, member_id: int) -> User:
    if not is_own_member(user, member_id):
        raise Http404
    return User.objects.get(pk=member_id)


# --- classes + attendance ---------------------------------------------------------------------


@trainer_only
def classes(request):
    since = local_today().toordinal() - 14
    rows = [r for r in roster_for(request.user) if r.schedule_date.toordinal() >= since]
    return render(request, "portal/trainer/classes.html", {"rows": rows, "title": "My classes"})


def _attendees(cls: ClassSchedule):
    rows = ClassBooking.objects.filter(schedule=cls).exclude(booking_status="Cancelled")
    return rows.select_related("member").order_by("member__last_name", "member__first_name")


@trainer_only
def class_detail(request, schedule_id: int):
    cls = _own_class(request.user, schedule_id)
    return render(request, "portal/trainer/class.html",
                  {"cls": cls, "bookings": _attendees(cls), "title": cls.class_title})  # fmt: skip


@trainer_only
@require_POST
def mark(request, schedule_id: int, member_id: int):
    cls = _own_class(request.user, schedule_id)
    attended = request.POST.get("attended") == "1"
    error = None
    try:
        mark_attendance(cls.pk, member_id, attended, request.user.pk)
    except BusinessError as exc:
        error = explain(exc)
    if not _is_htmx(request):
        if error:
            messages.error(request, error)
        return redirect("trainer_class", schedule_id=cls.pk)
    booking = _attendees(cls).filter(member_id=member_id).first()
    if booking is None:
        raise Http404
    return render(request, "portal/trainer/_attendee_row.html",
                  {"cls": cls, "b": booking, "error": error})  # fmt: skip


# --- members + PT sessions --------------------------------------------------------------------


def _pt_left(today):
    current = MemberSubscription.objects.filter(
        member=OuterRef("pk"), status="Active", start_date__lte=today, end_date__gte=today
    ).values("remaining_pt_sessions")[:1]
    return Subquery(current)


@trainer_only
def members(request):
    people = User.objects.filter(pk__in=own_member_ids(request.user.pk))
    people = people.annotate(pt_left=_pt_left(local_today())).order_by("last_name", "first_name")
    return render(request, "portal/trainer/members.html", {"people": people, "title": "Members"})


@trainer_only
@require_POST
def pt_session(request, member_id: int):
    person = _own_member(request.user, member_id)
    try:
        left = use_pt_session(member_id=person.pk, recorded_by_id=request.user.pk)
    except BusinessError as exc:
        messages.error(request, explain(exc))
    else:
        noun = "session" if left == 1 else "sessions"
        messages.success(request, f"Session recorded for {person.first_name} — {left} {noun} left.")
    return redirect("trainer_members")


@trainer_only
def member_detail(request, member_id: int):
    person = _own_member(request.user, member_id)
    logs = list(workout_logs_for(request.user).filter(member_id=person.pk)
                .select_related("exercise", "program")
                .order_by("-performed_date", "-log_id")[:30])  # fmt: skip
    # R5 (H2): feedback only on logs of the trainer's programs, or for a member who attended
    # one of the trainer's classes; the form is shown only where the service would accept it.
    attended = ClassBooking.objects.filter(member=person, schedule__trainer=request.user,
                                           booking_status="Attended").exists()  # fmt: skip
    for log in logs:
        log.can_feedback = attended or (  # type: ignore[attr-defined]
            log.program is not None and log.program.trainer_id == request.user.pk
        )
    prs = pr_volume_for(request.user).filter(member_id=person.pk).order_by("exercise_name")
    programs = WorkoutProgram.objects.filter(trainer=request.user, member=person)
    scoped = workout_logs_for(request.user).filter(member_id=person.pk)
    return render(request, "portal/trainer/member.html", {
        "person": person, "logs": logs, "prs": prs, "programs": programs,
        "progress": {"series": progress(scoped)}, "volumes": muscle_volumes(prs),
        "title": f"{person.first_name} {person.last_name}",
    })  # fmt: skip


FEEDBACK_MAX = 2000  # the form's maxlength; trainer_feedback is TEXT


class FeedbackForm(forms.Form):
    """CharField refuses NUL characters (ProhibitNullCharactersValidator) and strips."""

    feedback = forms.CharField(
        max_length=FEEDBACK_MAX, error_messages={"required": "Write some feedback first."}
    )


@trainer_only
@require_POST
def feedback(request, log_id: int):
    member_id = MemberWorkoutLog.objects.filter(pk=log_id).values_list("member_id", flat=True)
    owner = member_id.first()
    form = FeedbackForm(request.POST)
    if not form.is_valid():  # NUL byte, too long or empty: never reaches the database
        messages.error(request, " ".join(map(str, (form.errors or {}).get("feedback", []))))
    else:
        try:
            add_trainer_feedback(log_id=log_id, trainer_id=request.user.pk,
                                 feedback=form.cleaned_data["feedback"])  # fmt: skip
        except BusinessError as exc:
            messages.error(request, explain(exc))
        else:
            messages.success(request, "Feedback saved.")
    if owner is not None and is_own_member(request.user, owner):
        return redirect("trainer_member", member_id=owner)
    return redirect("trainer_members")


# --- programs ---------------------------------------------------------------------------------


LOOKUP_LOCKED = "Too many failed member lookups. Try again in 15 minutes."


class MemberEmailField(forms.EmailField):
    """An active Member by e-mail (case-insensitive, like the login). The desk check-in uses
    it as is: staff see every member (docs/09), and Trigger 3 records a rejected entry."""

    refusal = "No active member has that email."

    def members(self):
        return User.objects.filter(is_active=True, role__role_name="Member")

    def clean(self, value):
        email = super().clean(value)
        if not email:
            return None
        found = self.members().filter(email__iexact=email).first()
        if found is None:
            raise forms.ValidationError(self.refusal)
        return found


class TrainerMemberEmailField(MemberEmailField):
    """R-3 (docs/07 §9, K41 (2)): a trainer finds only a member with a current membership
    (Active or Frozen today); every refusal reads the same, and MEMBER_LOOKUP failed lookups
    per trainer stop further lookups for the window."""

    trainer_id: int | None = None

    def members(self):
        today = local_today()
        current = MemberSubscription.objects.filter(
            status__in=PERIOD_STATUSES, start_date__lte=today, end_date__gte=today
        )
        return super().members().filter(subscriptions__in=current).distinct()

    def clean(self, value):
        who = str(self.trainer_id)
        if value and self.trainer_id is not None and MEMBER_LOOKUP.blocked(who):
            raise forms.ValidationError(LOOKUP_LOCKED)
        try:
            return super().clean(value)
        except forms.ValidationError:
            if value and self.trainer_id is not None:
                MEMBER_LOOKUP.hit(who)
            raise


class _LookupForm(forms.Form):
    def __init__(self, *args, trainer_id: int, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["member_email"]
        assert isinstance(field, TrainerMemberEmailField)
        field.trainer_id = trainer_id


class CloneForm(_LookupForm):
    template = forms.ModelChoiceField(
        queryset=WorkoutProgram.objects.filter(is_template=True).order_by("program_name")
    )
    member_email = TrainerMemberEmailField(label="Member email")
    start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(required=False, max_length=2000)


class ProgramForm(_LookupForm):
    program_name = forms.CharField(max_length=100)
    goal = forms.ChoiceField(choices=ProgramGoal.choices)
    member_email = TrainerMemberEmailField(label="Member email (empty = template)", required=False)
    start_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    end_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    trainer_notes = forms.CharField(label="Notes", required=False, max_length=2000)


class SlotForm(forms.Form):
    exercise = ExercisePickField(label="Exercise")
    day_of_week = forms.IntegerField(label="Day (1–7)", min_value=1, max_value=7)
    order_index = forms.IntegerField(label="Order", min_value=1, max_value=32767)
    target_sets = forms.IntegerField(label="Sets", min_value=1, max_value=32767)
    target_reps = forms.IntegerField(label="Reps", min_value=1, max_value=32767)
    target_rpe = forms.DecimalField(label="RPE", required=False, min_value=1, max_value=10,
                                    max_digits=3, decimal_places=1)  # fmt: skip
    rest_seconds = forms.IntegerField(label="Rest (s)", required=False, min_value=0,
                                      max_value=32767)  # fmt: skip


SlotFormSet = forms.formset_factory(SlotForm, extra=6, max_num=200, absolute_max=200)


@trainer_only
def programs(request):
    form = CloneForm(request.POST or None, trainer_id=request.user.pk)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            clone_workout_program(request.user.pk, data["member_email"].pk, data["template"].pk,
                                  data["start_date"], data["notes"] or None)  # fmt: skip
        except BusinessError as exc:
            form.add_error(None, explain(exc))
        else:
            messages.success(request, f"Program copied for {data['member_email'].first_name}.")
            return redirect("trainer_programs")
    mine = (WorkoutProgram.objects.filter(trainer=request.user).select_related("member")
            .prefetch_related("slots").order_by("-program_id"))  # fmt: skip
    templates = (WorkoutProgram.objects.filter(is_template=True).select_related("trainer")
                 .prefetch_related("slots").order_by("program_name"))  # fmt: skip
    return render(request, "portal/trainer/programs.html", {
        "form": form, "mine": mine, "templates": templates, "title": "Programs",
    })  # fmt: skip


@trainer_only
def program_new(request):
    form = ProgramForm(request.POST or None, trainer_id=request.user.pk)
    slots = SlotFormSet(request.POST or None, prefix="slots")
    if request.method == "POST" and form.is_valid() and slots.is_valid():
        data = form.cleaned_data
        rows = [ExerciseSlot(exercise_id=s["exercise"].pk, day_of_week=s["day_of_week"],
                             order_index=s["order_index"], target_sets=s["target_sets"],
                             target_reps=s["target_reps"], target_rpe=s["target_rpe"],
                             rest_seconds=s["rest_seconds"])
                for s in slots.cleaned_data if s]  # fmt: skip
        member = data["member_email"]
        try:
            create_program(trainer_id=request.user.pk, member_id=member and member.pk,
                           program_name=data["program_name"], goal=data["goal"], exercises=rows,
                           start_date=data["start_date"], end_date=data["end_date"],
                           trainer_notes=data["trainer_notes"] or None)  # fmt: skip
        except BusinessError as exc:
            form.add_error(None, explain(exc))
        else:
            messages.success(request, "Program saved.")
            return redirect("trainer_programs")
    return render(request, "portal/trainer/program_new.html",
                  {"form": form, "slots": slots, "title": "New program"})  # fmt: skip
