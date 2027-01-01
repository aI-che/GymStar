"""Password reset by e-mail (final security review R-2, docs/07 §9).

Django's built-in flow: stateless HMAC tokens over user id + password hash + last login +
timestamp (no table; docs/02 keeps 16). A link works once (the hash changes) and expires after
PASSWORD_RESET_TIMEOUT. The request page answers the same for unknown, inactive and real
accounts. Requests are capped per e-mail (any address, so nobody can flood a mailbox) and per
client address, with the R-1 counters; a capped request is dropped silently.

Off until e-mail delivery is configured (PASSWORD_RESET_ENABLED): every page is a 404 and the
sign-in page shows no link, so users never meet a "forgot password" that cannot send mail."""

from django.conf import settings
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import PasswordResetForm
from django.http import Http404

from .throttle import Throttle, ThrottledAuthenticationForm, _account, client_ip

RESET_EMAIL = Throttle("reset-email", 3)  # requests per e-mail, any client address
RESET_ADDRESS = Throttle("reset-address", 20)  # requests per client address, any e-mail


def reset_enabled() -> bool:
    return bool(getattr(settings, "PASSWORD_RESET_ENABLED", False))


class ThrottledPasswordResetForm(PasswordResetForm):
    def save(self, *args, request=None, **kwargs) -> None:  # type: ignore[override]
        email, ip = _account(self.cleaned_data.get("email")), client_ip(request)
        if RESET_EMAIL.blocked(email) or RESET_ADDRESS.blocked(ip):
            return  # same redirect as a real request: nothing tells the caller
        RESET_EMAIL.hit(email)
        RESET_ADDRESS.hit(ip)
        super().save(*args, request=request, **kwargs)


class _Gated:
    def dispatch(self, request, *args, **kwargs):
        if not reset_enabled():
            raise Http404
        return super().dispatch(request, *args, **kwargs)  # type: ignore[misc]


class ResetRequestView(_Gated, auth_views.PasswordResetView):
    form_class = ThrottledPasswordResetForm


class ResetDoneView(_Gated, auth_views.PasswordResetDoneView):
    pass


class ResetConfirmView(_Gated, auth_views.PasswordResetConfirmView):
    pass


class ResetCompleteView(_Gated, auth_views.PasswordResetCompleteView):
    pass


class LoginView(auth_views.LoginView):
    authentication_form = ThrottledAuthenticationForm

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "password_reset_enabled": reset_enabled()}
