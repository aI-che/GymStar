"""The docs/09 role × table matrix as data (docs/04 K22, K39 (1)–(2)).

MATRIX[table][role] = {op: scope} is the general grant of each docs/09 cell (its first
clause); tests/accounts/test_rbac.py parses docs/09 and asserts equality. Special service
paths after ';' in a cell (SP 1, R5 trainer_feedback) are enforced by the services and
apps/accounts/policies.py. effective() adds the Owner ⊃ Manager ⊃ Receptionist hierarchy.
"""

from enum import StrEnum
from typing import Any


class Scope(StrEnum):
    ALL = "all"
    OWN = "own"  # "kendi": the user's own rows
    OWN_MEMBERS = "own_members"  # "kendi üyeleri": a trainer's members (policies.py)
    TARGETED = "targeted"  # "rolüne yönelik": announcements for the user's role
    FUTURE = "future"  # "gelecek dersler": upcoming classes


OPS = frozenset("CRUD")
ROLE_ORDER = ("Owner", "Manager", "Receptionist", "Trainer", "Member")
# Each role inherits the grants of the next one (docs/09 first line).
_INHERITS = {"Owner": "Manager", "Manager": "Receptionist"}

ALL, OWN, MEMBERS, TARGETED, FUTURE = (
    Scope.ALL, Scope.OWN, Scope.OWN_MEMBERS, Scope.TARGETED, Scope.FUTURE
)  # fmt: skip


def _g(ops: str = "", scope: Scope = ALL) -> dict[str, Scope]:
    return {op: scope for op in ops}


def _row(owner, manager, receptionist, trainer, member) -> dict[str, dict[str, Scope]]:
    return dict(zip(ROLE_ORDER, (owner, manager, receptionist, trainer, member), strict=True))


CRUD = _g("CRUD")
NONE: dict[str, Scope] = {}

MATRIX: dict[str, dict[str, dict[str, Scope]]] = {
    "roles": _row(CRUD, NONE, NONE, NONE, NONE),
    "users": _row(CRUD, _g("CRU"), _g("CRU"), _g("R", MEMBERS), _g("RU", OWN)),
    "trainer_specializations": _row(CRUD, CRUD, _g("R"), _g("RU", OWN), _g("R")),
    "membership_plans": _row(CRUD, _g("R"), _g("R"), NONE, _g("R")),
    "member_subscriptions": _row(CRUD, _g("CRU"), _g("CRU"), _g("R", MEMBERS), _g("R", OWN)),
    "payments_and_pos": _row(CRUD, _g("CR"), _g("CR"), NONE, _g("R", OWN)),
    "rooms_facilities": _row(CRUD, CRUD, _g("R"), _g("R"), NONE),
    "class_schedules": _row(CRUD, CRUD, _g("R"), _g("R", OWN), _g("R")),
    "class_bookings": _row(CRUD, CRUD, _g("CRU"), _g("U", OWN), _g("CRU", OWN)),
    "attendance_checkins": _row(CRUD, _g("CR"), _g("CR"), NONE, _g("R", OWN)),
    "exercises": _row(CRUD, CRUD, _g("R"), _g("CRU"), _g("R")),
    "workout_programs": _row(CRUD, _g("R"), NONE, _g("CRUD", OWN), _g("R", OWN)),
    "program_exercises": _row(CRUD, _g("R"), NONE, _g("CRUD", OWN), _g("R", OWN)),
    "member_workout_logs": _row(CRUD, _g("R"), NONE, _g("R", MEMBERS), _g("CRUD", OWN)),
    "announcements": _row(CRUD, CRUD, _g("R"), _g("R", TARGETED), _g("R", TARGETED)),
    "query_logs": _row(_g("R"), NONE, NONE, NONE, NONE),
    "vw_admin_monthly_revenue": _row(_g("R"), _g("R"), NONE, NONE, NONE),
    "vw_trainer_daily_roster": _row(_g("R"), _g("R"), _g("R"), _g("R", OWN), _g("R", FUTURE)),
    "vw_member_pr_and_volume": _row(_g("R"), _g("R"), NONE, _g("R", MEMBERS), _g("R", OWN)),
}


def effective(role: str, table: str) -> dict[str, Scope]:
    """The role's grants on `table` with inheritance; the broader scope (ALL) wins."""
    grants = dict(MATRIX[table][role])
    lower = _INHERITS.get(role)
    if lower is not None:
        for op, scope in effective(lower, table).items():
            if grants.get(op) != Scope.ALL:
                grants[op] = Scope.ALL if scope == Scope.ALL else grants.get(op, scope)
    return grants


def grant(user: Any, table: str, op: str) -> Scope | None:
    """The scope `user` has for `op` on `table`, or None (anonymous and inactive: None)."""
    if op not in OPS:
        raise ValueError(f"Unknown op {op!r}")
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return None
    return effective(user.role.role_name, table).get(op)
