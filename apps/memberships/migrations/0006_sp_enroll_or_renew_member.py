"""SP 1 sp_enroll_or_renew_member (db/sql/sp_enroll_or_renew_member.sql; K30, K32).

PL/pgSQL binds table names late, so the procedure would install even without payments; the
billing dependency is explicit so a partial migrate never leaves a broken SP 1 behind."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("memberships", "0005_fn_lazy_expire"),
        ("billing", "0003_trigger_activate_sub"),
    ]

    operations = [
        run_sql_file(
            "sp_enroll_or_renew_member.sql",
            reverse_sql=(
                "DROP PROCEDURE sp_enroll_or_renew_member"
                "(bigint, bigint, character varying, bigint, bigint)"
            ),
        ),
    ]
