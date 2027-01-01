"""L3b admin portal — management (docs/04 K40 (7)): plans, rooms, classes, announcements,
revenue; the exercise catalog is in exercise_library.py. Catalog rows without a service (plans,
rooms, exercises) are saved with ModelForms inside audited_atomic(); a GM001 refusal of a
trigger becomes a form error and a 23503 delete becomes "in use" (H1 D1 note). Writes are
@rbac-guarded per docs/09."""

from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db import DatabaseError, IntegrityError
from django.db.models import Count, ProtectedError, Q, RestrictedError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.guards import rbac, roles
from apps.accounts.models import Role, User
from apps.accounts.rbac import grant
from apps.announcements.models import Announcement, Priority
from apps.announcements.services import create_announcement
from apps.audit.transactions import audited_atomic
from apps.billing.models import MonthlyRevenue
from apps.core.errors import BusinessError, business_error_code
from apps.facilities.models import Room, RoomStatus
from apps.memberships.models import PERIOD_STATUSES, MembershipPlan
from apps.scheduling.models import ClassSchedule, TrainerDailyRoster
from apps.scheduling.services import (
    cancel_class,
    cancel_series,
    create_class,
    create_weekly_series,
)

from .dates import local_today
from .messages import CODE_MESSAGES, explain
from .nav import STAFF

desk_only = roles(*STAFF)
# g2: a trainer maintains the catalog (docs/09 exercises: Trainer CRU), so it opens the list too
catalog_keepers = roles(*STAFF, "Trainer")
FK_IN_USE = "23503"
IN_USE = "It is in use and cannot be deleted."
TABLE_ROWS = 240  # revenue table under the chart (the chart gets every month)
MAX_WEEK_JUMP_DAYS = 3660  # ?week= stays within ten years of today
MAX_PLAN_DAYS = 3660  # docs/13 L note: an unbounded duration overflows the date range


def _save(form: forms.ModelForm) -> bool:
    """Save inside an audited scope; a trigger's GM001 refusal becomes a form error."""
    try:
        with audited_atomic():
            form.save()
    except DatabaseError as exc:
        code = business_error_code(exc)
        if code is None:
            raise
        form.add_error(None, CODE_MESSAGES.get(code, "The change was refused."))
        return False
    return True


def _delete(request, obj, done: str) -> None:
    try:
        with audited_atomic():
            obj.delete()
    except (ProtectedError, RestrictedError):  # Django's own PROTECT / RESTRICT check
        messages.error(request, IN_USE)
    except IntegrityError as exc:  # the database FK (23503), e.g. a row Django does not model
        if getattr(exc.__cause__, "sqlstate", None) != FK_IN_USE:
            raise
        messages.error(request, IN_USE)
    else:
        messages.success(request, done)


# --- plans (Owner writes; docs/09 membership_plans) ------------------------------------------


class PlanForm(forms.ModelForm):
    duration_days = forms.IntegerField(min_value=1, max_value=MAX_PLAN_DAYS)
    price = forms.DecimalField(min_value=Decimal("0.01"), max_digits=10, decimal_places=2)
    max_classes_per_week = forms.IntegerField(required=False, min_value=0, max_value=32767,
                                              help_text="Empty = unlimited.")  # fmt: skip
    includes_pt_sessions = forms.IntegerField(min_value=0, max_value=32767, initial=0)

    class Meta:
        model = MembershipPlan
        fields = ["plan_name", "duration_days", "price", "max_classes_per_week",
                  "includes_pt_sessions", "is_active"]  # fmt: skip


@desk_only  # g2: membership_plans R is everyone's (members see prices); this page is staff's
def plans(request):
    today = local_today()
    current = Q(subscriptions__status__in=PERIOD_STATUSES, subscriptions__start_date__lte=today,
                subscriptions__end_date__gte=today)  # fmt: skip
    rows = MembershipPlan.objects.annotate(
        members_now=Count("subscriptions__member", filter=current, distinct=True),
        sold_total=Count("subscriptions", filter=~Q(subscriptions__status="Cancelled")),
    ).order_by("-is_active", "price")
    return render(request, "portal/staff/plans.html", {"plans": rows, "title": "Plans"})


def _plan_form(request, instance=None):
    form = PlanForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid() and _save(form):
        messages.success(request, "Plan saved.")
        return redirect("staff_plans")
    return render(request, "portal/staff/edit.html",
                  {"form": form, "title": "Plan", "back": "staff_plans"})  # fmt: skip


@rbac("membership_plans", "C")
def plan_new(request):
    return _plan_form(request)


@rbac("membership_plans", "U")
def plan_edit(request, plan_id: int):
    return _plan_form(request, get_object_or_404(MembershipPlan, pk=plan_id))


# --- rooms ------------------------------------------------------------------------------------


class RoomForm(forms.ModelForm):
    max_capacity = forms.IntegerField(min_value=1, max_value=32767)
    status = forms.ChoiceField(choices=RoomStatus.choices)

    class Meta:
        model = Room
        fields = ["room_name", "floor_zone", "max_capacity", "status", "equipment_summary"]


def _upcoming(**where):
    rows = TrainerDailyRoster.objects.filter(status="Scheduled", schedule_date__gte=local_today())
    return rows.filter(**where).order_by("schedule_date", "start_time")


@desk_only
def rooms(request):
    today = local_today()
    week = Q(classes__status="Scheduled", classes__schedule_date__gte=today,
             classes__schedule_date__lt=today + timedelta(days=7))  # fmt: skip
    rows = Room.objects.annotate(next_week=Count("classes", filter=week)).order_by("room_name")
    return render(request, "portal/staff/rooms.html", {
        "rooms": rows, "title": "Rooms",
        "can_edit": grant(request.user, "rooms_facilities", "U") is not None,
    })  # fmt: skip


def _room_form(request, instance=None):
    form = RoomForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid() and _save(form):
        room = form.instance
        ahead = list(_upcoming(room_id=room.pk)[:20])
        if room.status != RoomStatus.OPEN and ahead:  # F note: warn and list them
            names = ", ".join(f"{c.class_title} ({c.schedule_date:%d %b})" for c in ahead)
            noun = "class" if len(ahead) == 1 else "classes"
            messages.warning(request, f"{room.room_name} still has {len(ahead)} upcoming "
                                      f"{noun}: {names}. Move or cancel them.")  # fmt: skip
        messages.success(request, "Room saved.")
        return redirect("staff_rooms")
    return render(request, "portal/staff/edit.html",
                  {"form": form, "title": "Room", "back": "staff_rooms"})  # fmt: skip


@rbac("rooms_facilities", "C")
def room_new(request):
    return _room_form(request)


@rbac("rooms_facilities", "U")
def room_edit(request, room_id: int):
    return _room_form(request, get_object_or_404(Room, pk=room_id))


# --- classes ----------------------------------------------------------------------------------


class TrainerChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj) -> str:
        return f"{obj.first_name} {obj.last_name}"


class RoomChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj) -> str:
        return f"{obj.room_name} (max {obj.max_capacity})"


class ClassForm(forms.Form):
    trainer = TrainerChoice(queryset=User.objects.none())
    room = RoomChoice(queryset=Room.objects.none())
    class_title = forms.CharField(max_length=100)
    category = forms.CharField(max_length=30)
    schedule_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    start_time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}))
    end_time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}))
    max_participants = forms.IntegerField(min_value=1, max_value=32767)
    weeks = forms.IntegerField(min_value=1, max_value=26, initial=1,
                               help_text="1 = a single class; 2–26 = a weekly series.")  # fmt: skip

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["trainer"].queryset = User.objects.filter(  # type: ignore[attr-defined]
            role__role_name="Trainer", is_active=True
        ).order_by("last_name")
        self.fields["room"].queryset = Room.objects.filter(  # type: ignore[attr-defined]
            status=RoomStatus.OPEN
        ).order_by("room_name")


def _week_start(request, today: date) -> date:
    """Monday of ?week=YYYY-MM-DD, or of this week; a bad value falls back to this week."""
    try:
        day = date.fromisoformat(request.GET.get("week", ""))
    except ValueError:
        day = today
    if abs((day - today).days) > MAX_WEEK_JUMP_DAYS:
        day = today
    return day - timedelta(days=day.weekday())


@desk_only
def classes(request):
    """Week calendar (docs/15 §6 U5): seven day columns on wide screens, a day list on phones.
    Reads vw_trainer_daily_roster; cancelled classes are left out, completed ones shown."""
    today = local_today()
    monday = _week_start(request, today)
    days = [monday + timedelta(days=n) for n in range(7)]
    rows = (
        TrainerDailyRoster.objects.filter(schedule_date__range=(days[0], days[-1]))
        .exclude(status="Cancelled")
        .order_by("schedule_date", "start_time", "schedule_id")
    )
    by_day: dict[date, list[dict]] = {d: [] for d in days}
    for r in rows:
        fill = round(100 * r.current_enrolled / r.max_participants) if r.max_participants else 0
        by_day[r.schedule_date].append({"c": r, "fill": fill})
    found = [item["c"] for d in days for item in by_day[d]]
    seats = sum(r.max_participants for r in found)
    return render(request, "portal/staff/classes.html", {
        "title": "Classes", "today": today, "monday": monday, "sunday": days[-1],
        "can_manage": grant(request.user, "class_schedules", "C") is not None,
        "days": [{"date": d, "rows": by_day[d], "is_today": d == today, "past": d < today}
                 for d in days],
        "prev": monday - timedelta(days=7), "next": monday + timedelta(days=7),
        "this_week": today - timedelta(days=today.weekday()),
        "summary": {"classes": len(found), "booked": sum(r.current_enrolled for r in found),
                    "fill": round(100 * sum(r.current_enrolled for r in found) / seats)
                    if seats else None},
    })  # fmt: skip


@rbac("class_schedules", "C")
def class_new(request):
    form = ClassForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        args = (d["trainer"].pk, d["room"].pk, d["class_title"], d["category"], d["schedule_date"],
                d["start_time"], d["end_time"], d["max_participants"])  # fmt: skip
        try:
            if d["weeks"] == 1:
                create_class(*args)
            else:
                create_weekly_series(*args, weeks=d["weeks"])
        except BusinessError as exc:
            day = getattr(exc, "conflict_date", None)
            form.add_error(None, explain(exc) + (f" (week of {day:%d %b %Y})" if day else ""))
        else:
            messages.success(request, "Class scheduled.")
            return redirect("staff_classes")
    return render(request, "portal/staff/edit.html",
                  {"form": form, "title": "New class", "back": "staff_classes"})  # fmt: skip


@rbac("class_schedules", "U")
@require_POST
def class_cancel(request, schedule_id: int):
    if not ClassSchedule.objects.filter(pk=schedule_id).exists():
        raise Http404
    try:
        if request.POST.get("series") == "1":
            count = cancel_series(schedule_id)
            messages.success(request, f"Series cancelled ({count} classes).")
        else:
            cancel_class(schedule_id)
            messages.success(request, "Class cancelled; booked members see it as cancelled.")
    except BusinessError as exc:
        messages.error(request, explain(exc))
    return redirect("staff_classes")


# --- announcements ----------------------------------------------------------------------------


class AnnouncementForm(forms.Form):
    title = forms.CharField(max_length=150)
    body_text = forms.CharField(label="Text", max_length=5000)
    priority_level = forms.ChoiceField(label="Priority", choices=Priority.choices,
                                       initial=Priority.NORMAL)  # fmt: skip
    target_role = forms.ModelChoiceField(queryset=Role.objects.order_by("role_id"),
                                         required=False, empty_label="Everyone")  # fmt: skip
    expires_at = forms.DateTimeField(
        label="Expires (optional)", required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )  # fmt: skip
    is_pinned = forms.BooleanField(label="Pinned", required=False)


@rbac("announcements", "C")
def announcements(request):
    form = AnnouncementForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            create_announcement(author_id=request.user.pk, title=d["title"],
                                body_text=d["body_text"], priority_level=d["priority_level"],
                                target_role_id=d["target_role"] and d["target_role"].pk,
                                expires_at=d["expires_at"], is_pinned=d["is_pinned"])  # fmt: skip
        except BusinessError as exc:
            form.add_error(None, explain(exc))
        else:
            messages.success(request, "Announcement published.")
            return redirect("staff_announcements")
    rows = Announcement.objects.select_related("author", "target_role").order_by("-published_at")
    return render(request, "portal/staff/announcements.html", {
        "form": form, "rows": rows[:50], "title": "Announcements",
    })  # fmt: skip


@rbac("announcements", "D")
@require_POST
def announcement_delete(request, announcement_id: int):
    _delete(request, get_object_or_404(Announcement, pk=announcement_id), "Announcement deleted.")
    return redirect("staff_announcements")


# --- revenue (View 1) -------------------------------------------------------------------------


@rbac("vw_admin_monthly_revenue", "R")
def revenue(request):
    """View 1 as an @ant-design/plots island (stacked by type or method) over a plain table."""
    rows = list(MonthlyRevenue.objects.order_by("-revenue_month", "transaction_type",
                                                "payment_method"))  # fmt: skip
    chart = [{"month": f"{r.revenue_month:%Y-%m}", "label": f"{r.revenue_month:%b %Y}",
              "type": r.transaction_type, "method": r.payment_method,
              "amount": float(r.total_amount), "count": r.transaction_count}
             for r in rows]  # fmt: skip
    return render(request, "portal/staff/revenue.html", {
        "rows": rows[:TABLE_ROWS], "more": max(0, len(rows) - TABLE_ROWS),
        "island": {"rows": chart}, "title": "Revenue",
    })  # fmt: skip
