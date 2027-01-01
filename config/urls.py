"""URL configuration. The Django admin site is intentionally not installed (docs/04 K22).

Every view is marked @rbac(table, op) or @public (docs/04 K39 (3));
tests/rbac/test_routes.py fails for an unmarked one."""

from django.contrib.auth import views as auth_views
from django.urls import URLPattern, URLResolver, include, path

from apps.accounts import password_reset as reset
from apps.accounts.guards import public
from apps.audit import views as audit_views

urlpatterns: list[URLPattern | URLResolver] = [
    path("accounts/login/", public(reset.LoginView.as_view()), name="login"),
    path("accounts/logout/", public(auth_views.LogoutView.as_view()), name="logout"),
    # R-2 password reset; every page is a 404 while PASSWORD_RESET_ENABLED is off.
    path(
        "accounts/password-reset/", public(reset.ResetRequestView.as_view()), name="password_reset"
    ),
    path(
        "accounts/password-reset/sent/",
        public(reset.ResetDoneView.as_view()),
        name="password_reset_done",
    ),
    path(
        "accounts/reset/<uidb64>/<token>/",
        public(reset.ResetConfirmView.as_view()),
        name="password_reset_confirm",
    ),
    path(
        "accounts/reset/done/",
        public(reset.ResetCompleteView.as_view()),
        name="password_reset_complete",
    ),
    path("audit/query-logs/", audit_views.query_logs, name="audit_query_logs"),
    path("audit/api/query-logs/", audit_views.query_logs_data, name="audit_query_logs_data"),
    path("", include("apps.portal.urls")),
]
