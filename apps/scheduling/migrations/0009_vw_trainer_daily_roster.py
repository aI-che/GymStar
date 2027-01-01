"""View 2 vw_trainer_daily_roster (db/sql/vw_trainer_daily_roster.sql; docs/02 View 2,
docs/04 K35 (5)). Read through the managed=False model TrainerDailyRoster."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("scheduling", "0008_trigger_sync_enrolled_count"),
    ]

    operations = [
        run_sql_file("vw_trainer_daily_roster.sql", reverse_sql="DROP VIEW vw_trainer_daily_roster"),
    ]
