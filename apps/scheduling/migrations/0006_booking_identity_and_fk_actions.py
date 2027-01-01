"""class_bookings: IDENTITY ALWAYS (K24); schedule CASCADE (docs/02 §3), member RESTRICT."""

from django.db import migrations

from apps.core.db import fk_on_delete, identity_always


class Migration(migrations.Migration):
    dependencies = [
        ("scheduling", "0005_class_bookings"),
    ]

    operations = [
        identity_always("class_bookings", "booking_id"),
        fk_on_delete("class_bookings", "schedule_id", "class_schedules", "schedule_id", "CASCADE"),
        fk_on_delete("class_bookings", "member_id", "users", "user_id", "RESTRICT"),
    ]
