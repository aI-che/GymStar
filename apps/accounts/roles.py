"""The 5 reference roles and their flags (docs/04 K23, docs/09 "Rol bayrakları").

Migration 0003 keeps a frozen copy of ROLES (migrations must stay deterministic); a test
asserts the two are equal. `ensure_roles()` re-inserts missing rows, e.g. after Django flushes
the tables at the end of a transactional test."""

from typing import Any

# role_name: (description, can_manage_billing, can_manage_classes, can_assign_workouts)
ROLES: dict[str, tuple[str, bool, bool, bool]] = {
    "Owner": (
        "Gym owner; full access. The only role that edits roles and plan prices "
        "and reads audit logs (read-only).",
        True,
        True,
        True,
    ),
    "Manager": ("Manages members, classes and billing.", True, True, False),
    "Receptionist": ("Front desk: registrations, payments and check-ins.", True, False, False),
    "Trainer": ("Runs classes and assigns workout programs to members.", False, False, True),
    "Member": ("Gym member.", False, False, False),
}


def ensure_roles(role_model: Any, using: str = "default") -> None:
    """Insert every missing role without an explicit PK (role_id is IDENTITY ALWAYS, K24)."""
    existing = set(role_model.objects.using(using).values_list("role_name", flat=True))
    role_model.objects.using(using).bulk_create(
        role_model(
            role_name=name,
            description=description,
            can_manage_billing=billing,
            can_manage_classes=classes,
            can_assign_workouts=workouts,
        )
        for name, (description, billing, classes, workouts) in ROLES.items()
        if name not in existing
    )
