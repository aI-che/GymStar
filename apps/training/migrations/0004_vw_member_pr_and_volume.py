"""View 3 vw_member_pr_and_volume (db/sql/vw_member_pr_and_volume.sql; docs/02 View 3,
docs/04 K36 (3)). Read through the managed=False model MemberPrAndVolume."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("training", "0003_sp_clone_workout_program"),
    ]

    operations = [
        run_sql_file("vw_member_pr_and_volume.sql", reverse_sql="DROP VIEW vw_member_pr_and_volume"),
    ]
