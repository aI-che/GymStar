class AuditLogRouter:
    """Keeps schema changes off the autocommit `audit_log` alias (docs/01 §5).

    Migrations run only through `default` (the application role owns the schema).
    Reads/writes are routed explicitly by the audit subsystem, so no defaults here.
    """

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == "audit_log":
            return False
        return None
