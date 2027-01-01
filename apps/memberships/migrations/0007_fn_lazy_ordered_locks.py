"""fn_lazy_unfreeze / fn_lazy_expire lock due rows in subscription_id order
(db/sql/fn_lazy_ordered_locks.sql; docs/04 K33 (10), job E-LK).

Reverse: the previous definitions from their original files (CREATE OR REPLACE)."""

from django.db import migrations

from apps.core.db import SQL_DIR, run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("memberships", "0006_sp_enroll_or_renew_member"),
    ]

    operations = [
        run_sql_file(
            "fn_lazy_ordered_locks.sql",
            reverse_sql=[
                (SQL_DIR / "fn_lazy_unfreeze.sql").read_text(encoding="utf-8"),
                (SQL_DIR / "fn_lazy_expire.sql").read_text(encoding="utf-8"),
            ],
        ),
    ]
