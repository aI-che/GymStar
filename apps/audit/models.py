"""query_logs exactly as docs/02 §1 + §4 (K7: param_count is its own column).

No FK on executed_by_user_id by design (docs/01 §5). The primary key is switched to
GENERATED ALWAYS AS IDENTITY by migration 0002; audit role grants are migration 0003.
"""

from django.db import models
from django.db.models import Q

from apps.core.db import SqlNow


class QueryType(models.TextChoices):
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    CALL = "CALL"
    OTHER = "OTHER"


class TxStatus(models.TextChoices):
    PENDING_TX = "PENDING_TX"
    COMMITTED = "COMMITTED"
    ROLLED_BACK = "ROLLED_BACK"
    ERROR = "ERROR"
    UNTRACKED_TX = "UNTRACKED_TX"
    UNKNOWN_INTERRUPTED = "UNKNOWN_INTERRUPTED"


class QueryLog(models.Model):
    query_id = models.BigAutoField(primary_key=True)
    tx_batch_uuid = models.UUIDField(null=True, blank=True)
    executed_by_user_id = models.BigIntegerField(null=True, blank=True)
    sanitized_sql = models.TextField()
    param_count = models.SmallIntegerField()
    query_type = models.CharField(max_length=6, choices=QueryType.choices)
    tx_status = models.CharField(max_length=20, choices=TxStatus.choices)
    execution_ms = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    executed_at = models.DateTimeField(db_default=SqlNow())

    objects: models.Manager["QueryLog"] = models.Manager()

    class Meta:
        db_table = "query_logs"
        constraints = [
            models.CheckConstraint(
                condition=Q(param_count__gte=0), name="query_logs_param_count_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(query_type__in=QueryType.values), name="query_logs_query_type_valid"
            ),
            models.CheckConstraint(
                condition=Q(tx_status__in=TxStatus.values), name="query_logs_tx_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(execution_ms__gte=0), name="query_logs_execution_ms_non_negative"
            ),
        ]
        indexes = [
            models.Index(fields=["tx_status", "executed_at"], name="query_logs_status_at_idx"),
            models.Index(fields=["tx_batch_uuid"], name="query_logs_batch_uuid_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.query_type} {self.tx_status}"
