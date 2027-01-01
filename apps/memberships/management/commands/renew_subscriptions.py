"""Daily: renew auto-renew subscriptions whose end date has come (docs/04 K19, K32 (6)).

Run between subscriptions_unfreeze and subscriptions_expire (README cron line). Each renewal
is its own audited scope: a failure rolls back only that subscription and is reported on
stderr as `subscription <id>: <code>` (no names or e-mails); any failure makes the command
exit with CommandError so cron notices."""

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.audit.transactions import audit_cli_execution
from apps.memberships.enrollment import due_subscriptions, renew_subscription
from apps.memberships.services import MembershipError


class Command(BaseCommand):
    help = "Renew every due auto-renew subscription via SP 1 (cron, daily)."

    def handle(self, *args, **options) -> None:
        renewed = failed = 0
        with audit_cli_execution():
            for subscription_id, member_id in due_subscriptions():
                try:
                    if renew_subscription(subscription_id, member_id) is not None:
                        renewed += 1
                except (MembershipError, DatabaseError) as exc:
                    failed += 1
                    code = getattr(exc, "code", type(exc).__name__)
                    self.stderr.write(f"subscription {subscription_id}: {code}")
        self.stdout.write(f"{renewed} subscription(s) renewed, {failed} failed.")
        if failed:
            raise CommandError(f"{failed} renewal(s) failed.")
