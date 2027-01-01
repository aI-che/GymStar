"""Announcement services (FR-MEM-04; docs/04 K37; docs/09 announcements row).

- create_announcement(): Owner/Manager only (docs/09: CRUD), one INSERT in audited_atomic().
- visible_announcements(): what a user of a given role sees now: targeted at everyone (NULL)
  or at that role, already published, not expired; pinned first, then by priority, newest
  first (K37 (2)).

Input contract (K32 (3)): ids plain ints, texts str, expires_at an aware datetime; else
TypeError before any query.
"""

from datetime import datetime

from django.db import connection
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.db.models.functions import Now

from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError

from .models import PRIORITY_RANK, Announcement, Priority

_BIGINT = range(-(2**63), 2**63)
_TITLE_MAX = 150

_CHECK_AUTHOR = (
    "SELECT EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active AND r.role_name IN ('Owner', 'Manager')),"
    " %s::bigint IS NULL OR EXISTS (SELECT 1 FROM roles WHERE role_id = %s),"
    " %s::timestamptz IS NULL OR %s::timestamptz > now()"
)
_INSERT = (
    "INSERT INTO announcements (author_id, target_role_id, title, body_text, priority_level,"
    " expires_at, is_pinned) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING announcement_id"
)


class AnnouncementError(BusinessError):
    """An announcement request was refused."""


def _is_int(value: object) -> bool:
    return type(value) is int


def create_announcement(
    *,
    author_id: int,
    title: str,
    body_text: str,
    target_role_id: int | None = None,
    priority_level: str = "Normal",
    expires_at: datetime | None = None,
    is_pinned: bool = False,
) -> int:
    """Publish now; returns announcement_id."""
    if not _is_int(author_id) or not (target_role_id is None or _is_int(target_role_id)):
        raise TypeError("author_id must be an int, target_role_id an int or None")
    if type(title) is not str or type(body_text) is not str or type(priority_level) is not str:
        raise TypeError("title, body_text and priority_level must be strs")
    if expires_at is not None and (
        not isinstance(expires_at, datetime) or expires_at.tzinfo is None
    ):
        raise TypeError("expires_at must be an aware datetime or None")
    if type(is_pinned) is not bool:
        raise TypeError("is_pinned must be a bool")

    if not title.strip() or len(title) > _TITLE_MAX:
        raise AnnouncementError("invalid_title", "A title is required (up to 150).")
    if not body_text.strip():
        raise AnnouncementError("body_required", "The announcement needs a text.")
    if priority_level not in Priority.values:
        raise AnnouncementError("invalid_priority", "Unknown priority.")
    if author_id not in _BIGINT:
        raise AnnouncementError("author_not_allowed", "Only an active Owner or Manager.")
    if target_role_id is not None and target_role_id not in _BIGINT:
        raise AnnouncementError("role_not_found", "No such role.")

    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_CHECK_AUTHOR, [author_id, target_role_id, target_role_id, expires_at,
                                    expires_at])  # fmt: skip
        author_ok, role_ok, expiry_ok = cur.fetchone()
        if not author_ok:
            raise AnnouncementError("author_not_allowed", "Only an active Owner or Manager.")
        if not role_ok:
            raise AnnouncementError("role_not_found", "No such role.")
        if not expiry_ok:
            raise AnnouncementError("expiry_in_past", "The expiry must be in the future.")
        cur.execute(_INSERT, [author_id, target_role_id, title, body_text, priority_level,
                              expires_at, is_pinned])  # fmt: skip
        return cur.fetchone()[0]


def visible_announcements(role_id: int) -> QuerySet[Announcement]:
    """Announcements a user with `role_id` sees now (read-only; no transaction needed)."""
    if not _is_int(role_id):
        raise TypeError("role_id must be an int")
    rank = Case(
        *(When(priority_level=p, then=Value(r)) for p, r in PRIORITY_RANK.items()),
        output_field=IntegerField(),
    )
    return (
        Announcement.objects.filter(Q(target_role__isnull=True) | Q(target_role_id=role_id))
        .filter(published_at__lte=Now())
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=Now()))
        .annotate(priority_rank=rank)
        .order_by("-is_pinned", "priority_rank", "-published_at", "-announcement_id")
    )
