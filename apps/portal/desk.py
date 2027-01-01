"""L3a admin portal — front desk (docs/04 K40 (6)). Owner, Manager and Receptionist share it
(docs/09 hierarchy); writes go through the services with staff_id / verified_by_id = the
signed-in clerk. Money-moving forms carry a one-time nonce (C-SP double-submit note)."""

from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import Count, Max, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.guards import rbac, roles
from apps.accounts.models import PaymentMethod, User
from apps.accounts.policies import can_manage_subscription, checkins_for
from apps.accounts.rbac import grant
from apps.billing.models import Payment
from apps.core.errors import BusinessError
from apps.facilities.models import AccessMethod, CheckinStatus
from apps.facilities.services import check_in
from apps.memberships.enrollment import enroll_or_renew_member, register_member_and_enroll
from apps.memberships.models import PERIOD_STATUSES, MemberSubscription
from apps.memberships.pt_sessions import sell_pt_package
from apps.memberships.services import (
    freeze_subscription,
    lazy_expire,
    lazy_unfreeze,
    unfreeze_subscription_early,
)

from . import member_directory as directory
from .dates import local_today
from .forms import (
    FreezeForm,
    PlanChoice,
    RegistrationForm,
    active_plans,
    consume_nonce,
    issue_nonce,
)
from .member import ALREADY_SENT
from .messages import explain
from .nav import STAFF
from .trainer import MemberEmailField

desk_only = roles(*STAFF)
ALL_METHODS = PaymentMethod.choices
CHECKIN_LABELS = {
    CheckinStatus.APPROVED: "Approved — welcome in",
    CheckinStatus.REJECTED_EXPIRED: "Membership expired",
    CheckinStatus.REJECTED_FROZEN: "Membership frozen",
    CheckinStatus.REJECTED_CANCELLED: "Membership cancelled",
    CheckinStatus.REJECTED_NO_SUB: "No membership for today",
}


def _member(member_id: int) -> User:
    found = User.objects.filter(pk=member_id, role__role_name="Member").first()
    if found is None:
        raise Http404
    return found


# --- members ----------------------------------------------------------------------------------


SEARCH_MAX = 100


class SearchForm(forms.Form):
    """CharField strips and refuses NUL characters (ProhibitNullCharactersValidator)."""

    q = forms.CharField(required=False, max_length=SEARCH_MAX)


def _search_text(request) -> tuple[str, str | None]:
    """(search text, error). A NUL byte or an over-long text is refused."""
    search = SearchForm(request.GET)
    if search.is_valid():
        return search.cleaned_data["q"], None
    errors = " ".join(map(str, (search.errors or {}).get("q", [])))
    return request.GET.get("q", "")[:SEARCH_MAX].replace("\x00", ""), errors


@desk_only
def members(request):
    """Server-rendered list (works without JavaScript) that the MUI Data Grid island replaces;
    both read member_directory.page() (docs/15 §6)."""
    q, error = _search_text(request)
    today = local_today()
    query = directory.parse(request.GET, q)
    data = directory.page(query, today) if error is None else {
        "rows": [], "total": 0, "page": 1, "pages": 1, "size": query.size,
        "query": {"q": q, "state": query.state, "sort": query.sort, "dir": "asc"},
    }  # fmt: skip
    counts = directory.counts(today, q) if error is None else {}
    new_url = reverse("staff_member_new") if grant(request.user, "users", "C") else None
    return render(request, "portal/staff/members.html", {
        "data": data, "q": q, "search_error": error, "title": "Members", "counts": counts,
        "tabs": [(key, label, counts.get(key, 0)) for key, label in directory.STATES.items()],
        "new_url": new_url,
        "island": {"initial": {**data, "counts": counts}, "states": directory.STATES,
                   "pageSizes": directory.PAGE_SIZES, "newUrl": new_url,
                   "endpoint": reverse("staff_members_data"),
                   "memberUrl": reverse("staff_member", args=[0])},
    })  # fmt: skip


@desk_only
@require_GET
def members_data(request):
    """JSON for the Data Grid: the same query as the page (search, state, sort, paging)."""
    q, error = _search_text(request)
    if error is not None:
        return JsonResponse({"error": error}, status=400)
    today = local_today()
    return JsonResponse({
        **directory.page(directory.parse(request.GET, q), today),
        "counts": directory.counts(today, q),
    })  # fmt: skip


class DeskRegistrationForm(RegistrationForm):
    payment_method = forms.ChoiceField(choices=ALL_METHODS)


@rbac("users", "C")
def member_new(request):
    form = DeskRegistrationForm(request.POST or None)
    if request.method == "POST":
        if not consume_nonce(request, "desk_register", request.POST.get("form_nonce")):
            messages.info(request, ALREADY_SENT)
            return redirect("staff_members")
        if form.is_valid():
            data = form.cleaned_data
            try:
                user_id, _ = register_member_and_enroll(
                    email=data["email"], password=data["password1"],
                    first_name=data["first_name"], last_name=data["last_name"],
                    plan_id=data["plan"].pk, payment_method=data["payment_method"],
                    staff_id=request.user.pk,
                )  # fmt: skip
            except BusinessError as exc:
                field = "email" if exc.code == "email_taken" else None
                form.add_error(field, explain(exc))
            else:
                messages.success(request, "Member registered; the membership is active.")
                return redirect("staff_member", member_id=user_id)
    return render(request, "portal/staff/member_new.html", {
        "form": form, "nonce": issue_nonce(request, "desk_register"), "title": "New member",
    })  # fmt: skip


class DeskRenewForm(forms.Form):
    plan = PlanChoice(queryset=active_plans(), empty_label=None)
    payment_method = forms.ChoiceField(choices=ALL_METHODS)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = active_plans()  # type: ignore[attr-defined]


class PtPackageForm(forms.Form):
    sessions = forms.IntegerField(min_value=1, max_value=32767)
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=10, decimal_places=2)
    payment_method = forms.ChoiceField(choices=ALL_METHODS)


@desk_only
def member_detail(request, member_id: int):
    person = _member(member_id)
    lazy_unfreeze(person.pk)  # K11: show today's real state
    lazy_expire(person.pk)
    subs = (MemberSubscription.objects.filter(member=person).select_related("plan")
            .order_by("-start_date"))  # fmt: skip
    payments = Payment.objects.filter(member=person).order_by("-paid_at")[:20]
    visits = checkins_for(request.user).filter(member=person)
    checkins = visits.order_by("-checkin_time")[:10]
    stats = visits.aggregate(
        total=Count("pk"), approved=Count("pk", filter=Q(checkin_status="Approved")),
        last=Max("checkin_time", filter=Q(checkin_status="Approved")),
    )  # fmt: skip
    today = local_today()
    current = next((s for s in subs if s.start_date <= today <= s.end_date
                    and s.status in PERIOD_STATUSES), None)  # fmt: skip
    return render(request, "portal/staff/member.html", {
        "person": person, "subscriptions": subs, "payments": payments, "checkins": checkins,
        "current": current, "days_left": (current.end_date - today).days if current else None,
        "visit_stats": stats, "refused": stats["total"] - stats["approved"],
        "paid_total": Payment.objects.filter(member=person).aggregate(s=Sum("amount"))["s"],
        "renew_form": DeskRenewForm(), "pt_form": PtPackageForm(), "freeze_form": FreezeForm(),
        "renew_nonce": issue_nonce(request, f"desk_renew:{person.pk}"),
        "pt_nonce": issue_nonce(request, f"desk_pt:{person.pk}"), "labels": CHECKIN_LABELS,
        "title": f"{person.first_name} {person.last_name}",
    })  # fmt: skip


def _money_form(request, person: User, form_class, kind: str):
    """A posted money form, or None after the message for a repeat / invalid post.

    g3: renew and PT package have separate nonces (`kind`), so one page load can do both."""
    if not consume_nonce(request, f"desk_{kind}:{person.pk}", request.POST.get("form_nonce")):
        messages.info(request, ALREADY_SENT)
        return None
    form = form_class(request.POST)
    if not form.is_valid():
        messages.error(request, " ".join(e for errs in form.errors.values() for e in errs))
        return None
    return form.cleaned_data


@rbac("payments_and_pos", "C")
@require_POST
def renew(request, member_id: int):
    person = _member(member_id)
    data = _money_form(request, person, DeskRenewForm, "renew")
    if data is not None:
        try:
            enroll_or_renew_member(person.pk, data["plan"].pk, data["payment_method"],
                                   request.user.pk)  # fmt: skip
        except BusinessError as exc:
            messages.error(request, explain(exc))
        else:
            messages.success(request, "Renewed. The new period starts after the current one.")
    return redirect("staff_member", member_id=person.pk)


@rbac("payments_and_pos", "C")
@require_POST
def pt_package(request, member_id: int):
    person = _member(member_id)
    data = _money_form(request, person, PtPackageForm, "pt")
    if data is not None:
        try:
            sell_pt_package(member_id=person.pk, sessions=data["sessions"],
                            amount=data["amount"], payment_method=data["payment_method"],
                            staff_id=request.user.pk)  # fmt: skip
        except BusinessError as exc:
            messages.error(request, explain(exc))
        else:
            messages.success(request, f"{data['sessions']} PT sessions added.")
    return redirect("staff_member", member_id=person.pk)


def _desk_subscription(request, subscription_id: int) -> MemberSubscription:
    sub = MemberSubscription.objects.filter(pk=subscription_id).first()
    if sub is None or not can_manage_subscription(request.user, subscription_id):
        raise Http404
    return sub


@rbac("member_subscriptions", "U")
@require_POST
def freeze(request, subscription_id: int):
    sub = _desk_subscription(request, subscription_id)
    form = FreezeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose between 7 and 30 days.")
    else:
        try:
            freeze_subscription(sub.pk, form.cleaned_data["days"], request.user.pk)
        except BusinessError as exc:
            messages.error(request, explain(exc))
        else:
            messages.success(request, "Membership frozen; the end date moved.")
    return redirect("staff_member", member_id=sub.member_id)


@rbac("member_subscriptions", "U")
@require_POST
def unfreeze(request, subscription_id: int):
    sub = _desk_subscription(request, subscription_id)
    try:
        unfreeze_subscription_early(sub.pk)
    except BusinessError as exc:
        messages.error(request, explain(exc))
    else:
        messages.success(request, "Unfrozen; the unused days were taken off the end date.")
    return redirect("staff_member", member_id=sub.member_id)


# --- check-in desk ----------------------------------------------------------------------------


class CheckinForm(forms.Form):
    member_email = MemberEmailField(label="Member email")


DESK_RESULT = "desk_checkin_result"  # session key: the last decision, shown once
CHECKIN_HINTS = {
    CheckinStatus.REJECTED_EXPIRED: "Their last membership has ended. Renew it on their page.",
    CheckinStatus.REJECTED_FROZEN: "The membership is frozen. Unfreeze it early on their page.",
    CheckinStatus.REJECTED_CANCELLED: "The membership was cancelled.",
    CheckinStatus.REJECTED_NO_SUB: "No membership covers today. Sell one on their page.",
}


@rbac("attendance_checkins", "C")
def checkin(request):
    """Reception_Desk check-in (TXN-UC-04); Trigger 3 decides, the clerk is verified_by.
    Always the outermost scope (Kart E note): no surrounding atomic block here.
    GET ?q= finds members (HTMX swaps only the matches); each match posts its e-mail."""
    form = CheckinForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        person = form.cleaned_data["member_email"]
        try:
            result = check_in(person.pk, AccessMethod.RECEPTION_DESK.value, request.user.pk)
        except BusinessError as exc:
            messages.error(request, explain(exc))
        else:
            status = CheckinStatus(result.status)
            request.session[DESK_RESULT] = {
                "member_id": person.pk, "name": f"{person.first_name} {person.last_name}",
                "approved": bool(result.approved), "label": CHECKIN_LABELS[status],
                "hint": CHECKIN_HINTS.get(status, ""),
            }  # fmt: skip
        return redirect("staff_checkin")
    q, error = _search_text(request)
    today = local_today()
    matches = directory.find(q, today) if error is None else []
    context = {"form": form, "q": q, "search_error": error, "matches": matches}
    if request.headers.get("HX-Request") == "true":
        response = render(request, "portal/staff/_checkin_matches.html", context)
        patch_vary_headers(response, ["HX-Request"])
        return response
    visible = checkins_for(request.user)
    recent = visible.select_related("member").order_by("-checkin_time")[:25]
    todays = visible.filter(checkin_time__date=today).aggregate(
        approved=Count("pk", filter=Q(checkin_status=CheckinStatus.APPROVED)), total=Count("pk")
    )  # fmt: skip
    response = render(request, "portal/staff/checkin.html", {
        **context, "recent": recent, "today": todays, "title": "Check-in desk",
        "result": request.session.pop(DESK_RESULT, None),
    })  # fmt: skip
    patch_vary_headers(response, ["HX-Request"])
    return response
