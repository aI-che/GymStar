"""announcements (Kart J; docs/02 §1, docs/04 K37, docs/09): schema, constraints, FK actions,
the Owner/Manager-only service and the role filter of visible_announcements()."""

from datetime import UTC, datetime, timedelta

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import Role, RoleName
from apps.announcements.services import (
    AnnouncementError,
    create_announcement,
    visible_announcements,
)
from apps.audit.transactions import audit_cli_execution
from tests.accounts._db import savepoint


def _logged_since(start: int) -> str:
    """SQL templates the audit wrapper wrote after query_id `start`."""
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql FROM query_logs WHERE query_id > %s", [start])
        return " ".join(row[0] for row in cur.fetchall())


def _last_log_id() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT coalesce(max(query_id), 0) FROM query_logs")
        return cur.fetchone()[0]


pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

BIG = 2**63
H = timedelta(hours=1)


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _role(name: str) -> int:
    return Role.objects.get(role_name=name).pk


def _raw(author_id: int, **values) -> int:
    values = {"author_id": author_id, "title": "T", "body_text": "B"} | values
    cols, marks = ", ".join(values), ", ".join(["%s"] * len(values))
    return _rows(
        f"INSERT INTO announcements ({cols}) VALUES ({marks}) RETURNING announcement_id",  # noqa: S608
        list(values.values()),
    )[0][0]


@pytest.fixture
def manager(make_user):
    return make_user(RoleName.MANAGER)


# --- schema -----------------------------------------------------------------------------


def test_columns_match_docs():
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable,
                  column_default FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = 'announcements'"""
    )
    got = {name: tuple(rest) for name, *rest in rows}
    assert {k: v[:3] for k, v in got.items()} == {
        "announcement_id": ("bigint", None, "NO"),
        "author_id": ("bigint", None, "NO"),
        "target_role_id": ("bigint", None, "YES"),
        "title": ("character varying", 150, "NO"),
        "body_text": ("text", None, "NO"),
        "priority_level": ("character varying", 8, "NO"),
        "published_at": ("timestamp with time zone", None, "NO"),
        "expires_at": ("timestamp with time zone", None, "YES"),
        "is_pinned": ("boolean", None, "NO"),
    }
    assert got["priority_level"][3] == "'Normal'::character varying"
    assert got["published_at"][3] == "now()"
    assert got["is_pinned"][3] == "false"


def test_primary_key_is_identity_always():
    assert _rows(
        "SELECT identity_generation FROM information_schema.columns"
        " WHERE table_name = 'announcements' AND column_name = 'announcement_id'"
    ) == [("ALWAYS",)]


def test_foreign_key_actions():
    rows = _rows(
        """SELECT a.attname, c.confdeltype FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
           WHERE c.contype = 'f' AND c.conrelid = 'announcements'::regclass"""
    )
    assert dict(rows) == {"author_id": "r", "target_role_id": "c"}


def test_checks(manager):
    for values in (
        {"priority_level": "Critical"},
        {
            "published_at": datetime(2026, 1, 2, tzinfo=UTC),
            "expires_at": datetime(2026, 1, 2, tzinfo=UTC),
        },  # fmt: skip
    ):
        with pytest.raises(IntegrityError), savepoint():
            _raw(manager.pk, **values)


def test_role_deletion_cascades_and_author_is_restricted(manager, make_user):
    role = _role(RoleName.RECEPTIONIST)  # no user has it in this test
    _raw(manager.pk, target_role_id=role)
    _rows("DELETE FROM roles WHERE role_id = %s RETURNING role_id", [role])
    assert _rows("SELECT count(*) FROM announcements") == [(0,)]
    _raw(manager.pk)
    with pytest.raises(IntegrityError), savepoint(), connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", [manager.pk])


@pytest.mark.django_db(transaction=True)
def test_migrations_reverse_and_reapply():
    call_command("migrate", "announcements", "0001", database="default", verbosity=0)
    try:
        assert _rows(
            "SELECT identity_generation FROM information_schema.columns"
            " WHERE table_name = 'announcements' AND column_name = 'announcement_id'"
        ) == [("BY DEFAULT",)]
        call_command("migrate", "announcements", "zero", database="default", verbosity=0)
        assert _rows("SELECT to_regclass('announcements') IS NULL") == [(True,)]
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _rows(
        "SELECT identity_generation FROM information_schema.columns"
        " WHERE table_name = 'announcements' AND column_name = 'announcement_id'"
    ) == [("ALWAYS",)]


# --- create_announcement ------------------------------------------------------------------


def _code(**kw) -> str:
    with pytest.raises(AnnouncementError) as info:
        create_announcement(**kw)
    return info.value.code


def test_create_with_defaults(manager):
    aid = create_announcement(author_id=manager.pk, title="Pool closed", body_text="Monday")
    assert _rows(
        "SELECT author_id, target_role_id, title, body_text, priority_level, expires_at,"
        " is_pinned, published_at <= now() FROM announcements WHERE announcement_id = %s",
        [aid],
    ) == [(manager.pk, None, "Pool closed", "Monday", "Normal", None, False, True)]


def test_create_targeted(make_user):
    owner = make_user(RoleName.OWNER)
    expires = datetime.now(UTC) + 24 * H
    aid = create_announcement(author_id=owner.pk, title="T", body_text="B",
                              target_role_id=_role(RoleName.TRAINER), priority_level="Urgent",
                              expires_at=expires, is_pinned=True)  # fmt: skip
    assert _rows(
        "SELECT target_role_id, priority_level, expires_at, is_pinned FROM announcements"
        " WHERE announcement_id = %s",
        [aid],
    ) == [(_role(RoleName.TRAINER), "Urgent", expires, True)]


@pytest.mark.parametrize(
    "role", [RoleName.RECEPTIONIST, RoleName.TRAINER, RoleName.MEMBER]
)  # fmt: skip
def test_only_owner_or_manager(make_user, role):
    author = make_user(role).pk
    assert _code(author_id=author, title="T", body_text="B") == "author_not_allowed"


def test_inactive_manager(manager):
    manager.is_active = False
    manager.save()
    assert _code(author_id=manager.pk, title="T", body_text="B") == "author_not_allowed"


def test_unknown_role_and_past_expiry(manager):
    assert _code(author_id=manager.pk, title="T", body_text="B",
                 target_role_id=10**12) == "role_not_found"  # fmt: skip
    past = datetime.now(UTC) - H
    assert _code(author_id=manager.pk, title="T", body_text="B",
                 expires_at=past) == "expiry_in_past"  # fmt: skip
    assert _rows("SELECT count(*) FROM announcements") == [(0,)]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"title": ""}, "invalid_title"),
        ({"title": "  "}, "invalid_title"),
        ({"title": "x" * 151}, "invalid_title"),
        ({"body_text": " "}, "body_required"),
        ({"priority_level": "Critical"}, "invalid_priority"),
        ({"author_id": BIG}, "author_not_allowed"),
        ({"target_role_id": -BIG - 1}, "role_not_found"),
    ],
)
def test_refusals_without_a_query(manager, changes, code):
    args = {"author_id": manager.pk, "title": "T", "body_text": "B"} | changes
    with CaptureQueriesContext(connection) as queries:
        assert _code(**args) == code
    assert queries.captured_queries == []


@pytest.mark.parametrize(
    "changes",
    [
        {"author_id": True},
        {"author_id": "1"},
        {"title": None},
        {"target_role_id": 1.0},
        {"expires_at": datetime(2030, 1, 1)},
        {"is_pinned": 1},
    ],  # fmt: skip
)
def test_type_errors(manager, changes):
    args = {"author_id": manager.pk, "title": "T", "body_text": "B"} | changes
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        create_announcement(**args)
    assert queries.captured_queries == []


def test_title_of_150_is_accepted(manager):
    create_announcement(author_id=manager.pk, title="x" * 150, body_text="B")


@pytest.mark.django_db(
    transaction=True, databases=["default", "audit_log"]
)  # wrapper logs only outermost
def test_audit_log_holds_no_values(manager):
    """Verify the operation was logged before checking that its values are absent."""
    start = _last_log_id()
    with audit_cli_execution():
        create_announcement(author_id=manager.pk, title="Secret 4711", body_text="Hidden 4711")
    logged = _logged_since(start)
    assert "announcements" in logged  # the insert was really logged
    assert "4711" not in logged and "Secret" not in logged


# --- visible_announcements ---------------------------------------------------------------


def test_role_filter_and_order(manager):
    member, trainer = _role(RoleName.MEMBER), _role(RoleName.TRAINER)
    now = datetime.now(UTC)
    everyone = _raw(manager.pk, published_at=now - 5 * H)
    for_members = _raw(manager.pk, target_role_id=member, published_at=now - 4 * H)
    _raw(manager.pk, target_role_id=trainer)  # not for members
    urgent = _raw(manager.pk, priority_level="Urgent", published_at=now - 9 * H)
    low = _raw(manager.pk, priority_level="Low", published_at=now - H)
    pinned_low = _raw(manager.pk, priority_level="Low", is_pinned=True,
                      published_at=now - 10 * H)  # fmt: skip
    _raw(manager.pk, published_at=now - 3 * H, expires_at=now - H)  # expired
    _raw(manager.pk, published_at=now + H)  # not yet published
    ids = list(visible_announcements(member).values_list("announcement_id", flat=True))
    assert ids == [pinned_low, urgent, for_members, everyone, low]


def test_visible_type_error():
    with pytest.raises(TypeError):
        visible_announcements("1")  # type: ignore[arg-type]
