"""Portal menus (docs/04 K40 (3)): one entry list per portal, filtered by grant()/role."""

from dataclasses import dataclass
from typing import Any

from django.urls import reverse

from apps.accounts.rbac import grant

STAFF = ("Owner", "Manager", "Receptionist")
PORTAL_HOME = {"Owner": "staff_home", "Manager": "staff_home", "Receptionist": "staff_home",
               "Trainer": "trainer_home", "Member": "member_home"}  # fmt: skip


@dataclass(frozen=True)
class Item:
    label: str
    url_name: str
    table: str | None = None  # shown only with grant(user, table, op)
    op: str = "R"
    hint: str = ""  # one line on the overview page's quick links
    icon: str = "dashboard"  # apps/core/templatetags/icons.py (docs/15 §4)
    group: str = ""  # sidebar section heading (docs/15 §4); "" = top of the menu


# Later slices (L1–L3) append their pages here.
MENUS: dict[str, list[Item]] = {
    "staff_home": [
        Item("Overview", "staff_home"),
        Item(
            "Members",
            "staff_members",
            hint="Find, register and renew members",
            icon="group",
            group="Front desk",
        ),
        Item(
            "Check-in",
            "staff_checkin",
            "attendance_checkins",
            "C",
            hint="Check members in at the front desk",
            icon="login",
            group="Front desk",
        ),
        Item(
            "Classes",
            "staff_classes",
            hint="Upcoming classes and scheduling",
            icon="event",
            group="Schedule",
        ),
        Item(
            "Rooms", "staff_rooms", hint="Rooms, capacity and status", icon="door", group="Schedule"
        ),
        Item(
            "Plans",
            "staff_plans",
            "membership_plans",
            hint="Membership plans and prices",
            icon="card",
            group="Catalogue",
        ),
        Item(
            "Exercises",
            "staff_exercises",
            hint="The exercise catalog",
            icon="fitness",
            group="Catalogue",
        ),
        Item(
            "Announcements",
            "staff_announcements",
            "announcements",
            "C",
            hint="Publish news for each role",
            icon="campaign",
            group="Business",
        ),
        Item(
            "Revenue",
            "staff_revenue",
            "vw_admin_monthly_revenue",
            hint="Monthly revenue by type and method",
            icon="chart",
            group="Business",
        ),
        Item(
            "SQL audit log",
            "audit_query_logs",
            "query_logs",
            hint="Recent SQL templates and their status",
            icon="storage",
            group="System",
        ),
    ],  # fmt: skip
    "trainer_home": [
        Item("Overview", "trainer_home"),
        Item(
            "Classes",
            "trainer_classes",
            hint="Your classes, rosters and attendance",
            icon="event",
            group="Coaching",
        ),
        Item(
            "Members",
            "trainer_members",
            hint="The members you coach",
            icon="group",
            group="Coaching",
        ),
        Item(
            "Programs",
            "trainer_programs",
            hint="Workout programs and templates",
            icon="assignment",
            group="Coaching",
        ),
        # g2: docs/09 exercises Trainer CRU
        Item(
            "Exercises",
            "staff_exercises",
            hint="The exercise catalog",
            icon="fitness",
            group="Catalogue",
        ),
    ],
    "member_home": [
        Item("Overview", "member_home"),
        Item("Membership", "member_membership", icon="card"),
        Item("Classes", "member_classes", icon="event"),
        Item("Workouts", "member_workouts", icon="fitness"),
        Item("Profile", "member_profile", icon="person"),
    ],
}


def menu_for(user: Any) -> list[dict[str, str]]:
    """Visible items in menu order; "group" starts a new sidebar section when it changes."""
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return []
    home = PORTAL_HOME[user.role.role_name]
    return [
        {
            "label": item.label,
            "url": reverse(item.url_name),
            "hint": item.hint,
            "icon": item.icon,
            "group": item.group,
        }  # fmt: skip
        for item in MENUS[home]
        if item.table is None or grant(user, item.table, item.op) is not None
    ]


def nav(request) -> dict[str, Any]:
    """Context processor: the menu of the current user's portal."""
    return {"portal_menu": menu_for(request.user)}
