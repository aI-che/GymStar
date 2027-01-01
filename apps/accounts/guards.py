"""Route protection (docs/04 K39 (3)). Every view is decorated with @rbac(table, op) or
@public; tests/rbac/test_routes.py fails for an unmarked URL and checks the role × URL matrix.

@rbac: anonymous → redirect to LOGIN_URL; no grant (or inactive) → 403; else the view runs
with `request.rbac_scope` set (the caller then narrows rows with apps/accounts/policies.py).
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from .rbac import MATRIX, OPS, ROLE_ORDER, grant

PUBLIC = "public"


def rbac(table: str, op: str) -> Callable:
    if table not in MATRIX or op not in OPS:
        raise ValueError(f"Unknown RBAC target {table!r}/{op!r}")

    def decorate(view: Callable) -> Callable:
        @wraps(view)
        def guarded(request, *args: Any, **kwargs: Any):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            scope = grant(request.user, table, op)
            if scope is None:
                raise PermissionDenied
            request.rbac_scope = scope
            return view(request, *args, **kwargs)

        guarded.rbac = (table, op)  # type: ignore[attr-defined]
        return guarded

    return decorate


def public(view: Callable) -> Callable:
    """Mark a view as open to everyone (login, self-registration)."""
    view.rbac = PUBLIC  # type: ignore[attr-defined]
    return view


ROLES = "roles"


def roles(*names: str) -> Callable:
    """Portal pages: only active users of the listed roles (docs/04 K40 (3)).

    Marker: ("roles", names). Anonymous → login; other roles → 403."""
    unknown = set(names) - set(ROLE_ORDER)
    if not names or unknown:
        raise ValueError(f"Unknown roles {sorted(unknown)}")

    def decorate(view: Callable) -> Callable:
        @wraps(view)
        def guarded(request, *args: Any, **kwargs: Any):
            user = request.user
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not user.is_active or user.role.role_name not in names:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        guarded.rbac = (ROLES, tuple(names))  # type: ignore[attr-defined]
        return guarded

    return decorate
