"""SP 2 sp_clone_workout_program (db/sql/sp_clone_workout_program.sql; docs/02 SP 2, C3,
docs/04 K36 (2))."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("training", "0002_identity_and_fk_actions"),
    ]

    operations = [
        run_sql_file(
            "sp_clone_workout_program.sql",
            reverse_sql="DROP PROCEDURE sp_clone_workout_program(bigint, bigint, bigint, date,"
            " text, bigint)",
        ),
    ]
