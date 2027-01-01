"""L0 portal pages (docs/04 K40): role routing and the three portal homes."""

from datetime import timedelta

from django.contrib.auth.views import redirect_to_login
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from apps.accounts.guards import public, rbac, roles
from apps.accounts.policies import own_member_ids, roster_for
from apps.accounts.rbac import grant
from apps.announcements.services import visible_announcements
from apps.memberships.models import MemberSubscription
from apps.memberships.services import lazy_expire, lazy_unfreeze
from apps.scheduling.models import ClassBooking
from apps.training.models import MemberWorkoutLog

from . import analytics
from .dates import local_today
from .nav import PORTAL_HOME, STAFF


@public
def home(request):
    """`/`: anonymous → login; everyone else → their portal."""
    user = request.user
    if not user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    return redirect(PORTAL_HOME[user.role.role_name])


HOME_TEMPLATES = {
    "Member portal": "portal/member/home.html",
    "Trainer portal": "portal/trainer/home.html",
}


def _home(request, title: str, **extra):
    news = visible_announcements(request.user.role_id)[:10]
    template = HOME_TEMPLATES.get(title, "portal/home.html")
    return render(request, template, {"title": title, "announcements": news, **extra})


@roles(*STAFF)
def staff_home(request):
    """Owner/Manager get the analytics overview (View 1 readers, docs/15 §6); the
    Receptionist keeps the quick links."""
    if not grant(request.user, "vw_admin_monthly_revenue", "R"):
        return _home(request, "Admin portal")
    news = visible_announcements(request.user.role_id)[:5]
    return render(request, "portal/staff/home.html", {
        "title": "Overview", "announcements": news,
        "overview": {"initial": analytics.overview(None),
                     "endpoint": reverse("staff_overview_data")},
    })  # fmt: skip


@rbac("vw_admin_monthly_revenue", "R")
@require_GET
def staff_overview_data(request):
    """JSON for the overview island's period switch; read-only, audited like any page."""
    return JsonResponse(analytics.overview(request.GET.get("range")))


@roles("Trainer")
def trainer_home(request):
    """Today's classes as a timeline, the next 7 days, and the trainer's numbers (View 2)."""
    today = local_today()
    mine = roster_for(request.user).exclude(status="Cancelled")  # today's Completed ones too
    week = list(mine.filter(schedule_date__range=(today, today + timedelta(days=7)))
                .order_by("schedule_date", "start_time"))  # fmt: skip
    todays = [c for c in week if c.schedule_date == today]
    stats = {
        "today": len(todays),
        "booked": sum(c.current_enrolled for c in todays),
        "week": len(week),
        "members": len(own_member_ids(request.user.pk)),
    }
    coming = [c for c in week if c.schedule_date > today and c.status == "Scheduled"]
    return _home(request, "Trainer portal", today=today, todays=todays, coming=coming, stats=stats)


@roles("Member")
def member_home(request):
    lazy_unfreeze(request.user.pk)  # K11 lazy paths: show today's real state
    lazy_expire(request.user.pk)
    today = local_today()
    current = (MemberSubscription.objects.filter(member=request.user, start_date__lte=today,
                                                 end_date__gte=today)
               .exclude(status="Cancelled").select_related("plan").first())  # fmt: skip
    monday = today - timedelta(days=today.weekday())
    mine = ClassBooking.objects.filter(member=request.user).exclude(schedule__status="Cancelled")
    # The weekly quota counts like Trigger (class booking eligibility): Booked or Attended
    # bookings of non-cancelled classes in the same Monday-to-Sunday week.
    week_used = mine.filter(
        booking_status__in=("Booked", "Attended"),
        schedule__schedule_date__range=(monday, monday + timedelta(days=6)),
    )
    upcoming = (mine.filter(booking_status="Booked", schedule__schedule_date__gte=today)
                .select_related("schedule", "schedule__room", "schedule__trainer")
                .order_by("schedule__schedule_date", "schedule__start_time"))  # fmt: skip
    return _home(request, "Member portal", current=current, today=today,
                 days_left=(current.end_date - today).days if current else None,
                 week_used=week_used.count(), next_class=upcoming.first(),
                 workouts_30d=MemberWorkoutLog.objects.filter(
                     member=request.user, performed_date__gte=today - timedelta(days=30)
                 ).values("performed_date").distinct().count())  # fmt: skip
