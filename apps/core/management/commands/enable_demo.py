"""Unlock only the disabled example accounts imported by db/submission."""

import os

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.audit.transactions import audit_cli_execution, audited_atomic


class Command(BaseCommand):
    help = "Set the local password once for accounts with the SQL snapshot marker."

    def handle(self, *args, **options):
        password = os.environ.get("SEED_USER_PASSWORD")
        if not settings.DEBUG or not password:
            raise CommandError("Requires a local DEBUG setup with SEED_USER_PASSWORD.")
        marker = "!demo"  # Unusable password placeholder from the SQL export.
        with audit_cli_execution(), audited_atomic():
            count = User.objects.filter(email__endswith="@example.test", password=marker).update(
                password=make_password(password)
            )
        self.stdout.write(f"Enabled {count} local demo accounts.")
