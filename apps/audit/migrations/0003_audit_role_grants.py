"""Column-level grants for the audit role exactly as docs/05 (reverse: REVOKE)."""

from django.db import migrations

from apps.audit.grants import grant_audit_privileges, revoke_audit_privileges


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0002_identity_always"),
    ]

    operations = [
        migrations.RunPython(grant_audit_privileges, revoke_audit_privileges),
    ]
