"""announcements exactly as docs/02 §1 (FR-MEM-04 role-targeted notices; docs/04 K37).

target_role NULL = everyone. Migration 0002 adds IDENTITY ALWAYS and the documented ON DELETE
actions (author RESTRICT, target_role CASCADE: one of the 6 cascade FKs, docs/02 §3).
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.db import SqlNow


class Priority(models.TextChoices):
    LOW = "Low"
    NORMAL = "Normal"
    HIGH = "High"
    URGENT = "Urgent"


# Display rank, most urgent first (K37 (2)); the column itself stays VARCHAR + CHECK.
PRIORITY_RANK = {Priority.URGENT: 0, Priority.HIGH: 1, Priority.NORMAL: 2, Priority.LOW: 3}


class Announcement(models.Model):
    announcement_id = models.BigAutoField(primary_key=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="announcements"
    )
    target_role = models.ForeignKey(
        "accounts.Role",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="announcements",
    )
    title = models.CharField(max_length=150)
    body_text = models.TextField()
    priority_level = models.CharField(
        max_length=8, choices=Priority.choices, default=Priority.NORMAL, db_default="Normal"
    )
    published_at = models.DateTimeField(db_default=SqlNow())
    expires_at = models.DateTimeField(null=True, blank=True)
    is_pinned = models.BooleanField(default=False, db_default=False)

    objects: models.Manager["Announcement"] = models.Manager()

    class Meta:
        db_table = "announcements"
        constraints = [
            models.CheckConstraint(
                condition=Q(priority_level__in=Priority.values),
                name="announcements_priority_valid",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=F("published_at")),
                name="announcements_expiry_after_publish",
            ),
        ]

    def __str__(self) -> str:
        return self.title
