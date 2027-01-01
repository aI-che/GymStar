"""RBAC matrix (Kart I; docs/09, docs/04 K39 (1)–(2)): the code matrix equals docs/09, the
Owner ⊃ Manager ⊃ Receptionist hierarchy, and grant() for active / inactive users."""

import re
from pathlib import Path

import pytest

from apps.accounts.models import RoleName
from apps.accounts.rbac import MATRIX, ROLE_ORDER, Scope, effective, grant

DOCS_09 = Path(__file__).resolve().parents[2] / "docs" / "09-rbac-matrix.md"


def _scope(clause: str) -> Scope:
    if "assigned members" in clause:
        return Scope.OWN_MEMBERS
    if "own" in clause:
        return Scope.OWN
    if "targeted role" in clause:
        return Scope.TARGETED
    if "future classes" in clause:
        return Scope.FUTURE
    return Scope.ALL


def _parse_docs() -> dict[str, dict[str, dict[str, Scope]]]:
    """docs/09 main table: the first clause of each cell (before ';') is the general grant."""
    lines = DOCS_09.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Table / view |"))
    roles = [c.strip() for c in lines[start].strip("|").split("|")][1:]
    parsed: dict[str, dict[str, dict[str, Scope]]] = {}
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        table, *cells = [c.strip().replace("*", "") for c in line.strip("|").split("|")]
        parsed[table] = {}
        for role, cell in zip(roles, cells, strict=True):
            clause = cell.split(";")[0]
            ops = re.match(r"[CRUD]+", clause)
            parsed[table][role] = {} if ops is None else {op: _scope(clause) for op in ops.group(0)}
    return parsed


def test_matrix_matches_docs_09():
    assert _parse_docs() == MATRIX


def test_every_role_has_a_column():
    assert set(ROLE_ORDER) == set(RoleName.values)
    assert all(set(row) == set(RoleName.values) for row in MATRIX.values())


@pytest.mark.parametrize("table", sorted(MATRIX))
@pytest.mark.parametrize(
    ("upper", "lower"),
    [(RoleName.OWNER, RoleName.MANAGER), (RoleName.MANAGER, RoleName.RECEPTIONIST)],
)
def test_hierarchy_inherits(table, upper, lower):
    """K39 (2): what the lower role may do, the upper role may do with at least that scope."""
    high, low = effective(upper, table), effective(lower, table)
    for op, scope in low.items():
        assert op in high
        assert high[op] == Scope.ALL or high[op] == scope


def test_manager_inherits_checkin_create():
    """docs/09 lists Manager R on attendance_checkins; the hierarchy adds the desk's C."""
    assert effective(RoleName.MANAGER, "attendance_checkins") == {
        "C": Scope.ALL,
        "R": Scope.ALL,
    }


def test_trainer_and_member_do_not_inherit():
    assert effective(RoleName.TRAINER, "payments_and_pos") == {}
    assert effective(RoleName.MEMBER, "attendance_checkins") == {"R": Scope.OWN}


def test_only_the_owner_reads_query_logs():
    assert {role: effective(role, "query_logs") for role in ROLE_ORDER} == {
        "Owner": {"R": Scope.ALL},
        "Manager": {},
        "Receptionist": {},
        "Trainer": {},
        "Member": {},
    }


@pytest.mark.django_db
def test_grant_for_users(make_user):
    trainer = make_user(RoleName.TRAINER)
    assert grant(trainer, "vw_member_pr_and_volume", "R") == Scope.OWN_MEMBERS
    assert grant(trainer, "workout_programs", "D") == Scope.OWN
    assert grant(trainer, "payments_and_pos", "R") is None
    trainer.is_active = False
    assert grant(trainer, "vw_member_pr_and_volume", "R") is None  # R6


def test_grant_rejects_unknown_table_and_op():
    with pytest.raises(KeyError):
        effective(RoleName.OWNER, "no_such_table")
    with pytest.raises(ValueError, match="op"):
        grant(object(), "users", "X")  # type: ignore[arg-type]


@pytest.mark.django_db
def test_anonymous_has_no_grant():
    from django.contrib.auth.models import AnonymousUser

    assert grant(AnonymousUser(), "announcements", "R") is None
