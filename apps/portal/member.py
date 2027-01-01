"""L1a member portal (docs/04 K40): registration, membership, profile.

Policies (apps/accounts/policies.py) run before the services; service refusals become a
message from the BusinessError (never a raw database error)."""

from django.contrib import messages
from django.contrib.auth import login
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.guards import public, roles
from apps.accounts.models import User
from apps.accounts.policies import can_manage_subscription
from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError
from apps.memberships.enrollment import enroll_or_renew_member, register_member_and_enroll
from apps.memberships.models import MemberSubscription
from apps.memberships.services import (
    freeze_subscription,
    lazy_expire,
    lazy_unfreeze,
    unfreeze_subscription_early,
)

from .forms import (
    FreezeForm,
    ProfileForm,
    RegistrationForm,
    RenewForm,
    consume_nonce,
    issue_nonce,
)
from .messages import explain

ALREADY_SENT = (  # g3: a repeat, or a nonce of another form / too old a tab
    "This form was not processed: it was already submitted or is out of date. Reload the page."
)


# --- registration (K18, TXN-UC-01) ---------------------------------------------------------


@public
def register(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = RegistrationForm(request.POST or None)
    if request.method == "POST":
        if not consume_nonce(request, "register", request.POST.get("form_nonce")):
            messages.info(request, ALREADY_SENT)
            return redirect("home")
        if form.is_valid():
            data = form.cleaned_data
            try:
                user_id, _ = register_member_and_enroll(
                    email=data["email"], password=data["password1"],
                    first_name=data["first_name"], last_name=data["last_name"],
                    plan_id=data["plan"].pk, payment_method=data["payment_method"],
                )  # fmt: skip
            except BusinessError as exc:
                if exc.code == "email_taken":
                    form.add_error("email", "This e-mail address is already registered.")
                else:
                    form.add_error(None, explain(exc))
            else:
                user = User.objects.get(pk=user_id)
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                messages.success(request, "Welcome! Your membership is active.")
                return redirect("member_home")
    nonce = issue_nonce(request, "register")
    return render(request, "portal/register.html", {"form": form, "nonce": nonce})


# --- membership ----------------------------------------------------------------------------


@roles("Member")
def membership(request):
    lazy_unfreeze(request.user.pk)  # K11 lazy paths: show today's real state
    lazy_expire(request.user.pk)
    subs = (MemberSubscription.objects.filter(member=request.user)
            .select_related("plan").order_by("-start_date"))  # fmt: skip
    return render(request, "portal/member/membership.html", {
        "subscriptions": subs, "freeze_form": FreezeForm(), "renew_form": RenewForm(),
        "nonce": issue_nonce(request, "renew"), "title": "My membership",
    })  # fmt: skip


def _own_subscription(request, subscription_id: int) -> None:
    if not can_manage_subscription(request.user, subscription_id):
        raise PermissionDenied


@roles("Member")
@require_POST
def freeze(request, subscription_id: int):
    _own_subscription(request, subscription_id)
    form = FreezeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose between 7 and 30 days.")
    else:
        try:
            freeze_subscription(subscription_id, form.cleaned_data["days"], request.user.pk)
            messages.success(request, "Your membership is frozen; the end date moved.")
        except BusinessError as exc:
            messages.error(request, explain(exc))
    return redirect("member_membership")


@roles("Member")
@require_POST
def unfreeze(request, subscription_id: int):
    _own_subscription(request, subscription_id)
    try:
        unfreeze_subscription_early(subscription_id)
        messages.success(request, "Welcome back! The unused days were taken off the end date.")
    except BusinessError as exc:
        messages.error(request, explain(exc))
    return redirect("member_membership")


@roles("Member")
@require_POST
def renew(request):
    if not consume_nonce(request, "renew", request.POST.get("form_nonce")):
        messages.info(request, ALREADY_SENT)
        return redirect("member_membership")
    form = RenewForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a plan and an online payment method.")
        return redirect("member_membership")
    try:
        enroll_or_renew_member(request.user.pk, form.cleaned_data["plan"].pk,
                               form.cleaned_data["payment_method"], None)  # fmt: skip
        messages.success(request, "Renewed. The new period starts after the current one.")
    except BusinessError as exc:
        messages.error(request, explain(exc))
    return redirect("member_membership")


# --- profile (FR-MEM-04) -------------------------------------------------------------------


@roles("Member")
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            with audited_atomic():
                form.save()
        except IntegrityError:  # the users CHECKs stay the last guard
            form.add_error(None, "The profile could not be saved; check the fields.")
        else:
            messages.success(request, "Profile saved.")
            return redirect("member_profile")
    return render(request, "portal/member/profile.html", {"form": form, "title": "My profile"})
