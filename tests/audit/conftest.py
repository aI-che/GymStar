"""Fixtures shared by the audit tests: a private fallback path and a simulated audit outage."""

import pytest
from django.db import OperationalError, connections


@pytest.fixture
def jsonl(settings, tmp_path):
    """Point the JSONL fallback (and its claimed/archive/quarantine dirs) at tmp_path/logs."""
    path = tmp_path / "logs" / "audit_fallback.jsonl"
    settings.AUDIT_FALLBACK_LOG = str(path)
    return path


@pytest.fixture
def audit_outage(monkeypatch):
    """Every audit_log cursor() raises until `monkeypatch.undo()` (the connection stays)."""

    def start(error: type[Exception] = OperationalError):
        def broken_cursor(*args, **kwargs):
            raise error("simulated audit_log outage")

        monkeypatch.setattr(connections["audit_log"], "cursor", broken_cursor)

    return start
