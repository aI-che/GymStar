"""Infrastructure checks: PostgreSQL only, correct least-privilege roles per alias."""

import environ
import psycopg
import pytest
from django.conf import settings
from django.db import connections

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])


def _one(alias: str, sql: str):
    with connections[alias].cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def test_every_alias_is_postgresql_16():
    for alias in settings.DATABASES:
        assert settings.DATABASES[alias]["ENGINE"] == "django.db.backends.postgresql"
        assert connections[alias].vendor == "postgresql"
        assert getattr(connections[alias], "pg_version") // 10000 == 16  # noqa: B009 - backend attr


def test_runs_against_throwaway_test_database():
    assert _one("default", "SELECT current_database()").startswith("test_")


def test_default_alias_uses_non_superuser_test_role():
    assert _one("default", "SELECT current_user") == settings.DATABASES["default"]["USER"]
    assert _one("default", "SHOW is_superuser") == "off"


def test_audit_alias_uses_audit_role_without_superuser():
    assert _one("audit_log", "SELECT current_user") == settings.DATABASES["audit_log"]["USER"]
    assert _one("audit_log", "SHOW is_superuser") == "off"


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_audit_alias_is_autocommit_outside_test_transactions():
    # Normal tests run inside a wrapping transaction; transaction=True shows real behaviour.
    connections["audit_log"].ensure_connection()
    assert connections["audit_log"].get_autocommit() is True


def test_admin_role_is_not_configured_anywhere():
    admin = environ.Env()("POSTGRES_USER")
    assert all(db["USER"] != admin for db in settings.DATABASES.values())


def test_btree_gist_available_in_test_database():
    assert _one("default", "SELECT count(*) FROM pg_extension WHERE extname = 'btree_gist'") == 1


def test_audit_role_cannot_create_objects():
    with (
        connections["audit_log"].cursor() as cur,
        pytest.raises(Exception, match="permission denied"),
    ):
        cur.execute("CREATE TABLE audit_should_fail (i int)")


def test_test_role_cannot_reach_real_database():
    db = settings.DATABASES["default"]
    real_name = db["NAME"].removeprefix("test_")
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        psycopg.connect(
            dbname=real_name,
            user=db["USER"],
            password=db["PASSWORD"],
            host=db["HOST"],
            port=db["PORT"],
            connect_timeout=5,
        ).close()


def test_migrations_never_target_audit_alias():
    from config.db_routers import AuditLogRouter

    assert AuditLogRouter().allow_migrate("audit_log", "auth") is False
    assert AuditLogRouter().allow_migrate("default", "auth") is None
