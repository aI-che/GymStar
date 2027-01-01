import secrets
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.core.management.base import CommandError

from apps.core.management.commands import create_demo_accounts as demo


@pytest.fixture
def local_demo(monkeypatch):
    monkeypatch.setattr(
        demo, "settings", SimpleNamespace(SETTINGS_MODULE="config.settings.dev", DEBUG=True)
    )
    monkeypatch.setattr(demo, "connection", SimpleNamespace(settings_dict={"HOST": "127.0.0.1"}))
    monkeypatch.setattr(demo, "audit_cli_execution", nullcontext)
    monkeypatch.setattr(demo, "audited_atomic", nullcontext)
    monkeypatch.setattr(demo, "User", Mock())
    monkeypatch.setattr(demo, "Role", Mock())
    monkeypatch.setenv("SEED_USER_PASSWORD", secrets.token_urlsafe(16))
    demo.User.objects.exists.return_value = False
    return demo.Command()


def test_local_logins(local_demo, capsys):
    local_demo.handle()
    password = demo.os.environ["SEED_USER_PASSWORD"]
    calls = demo.User.objects.create_user.call_args_list
    assert len(calls) == 5
    assert {c.kwargs["email"] for c in calls} == {
        f"{role.value.lower()}@example.test" for role in demo.RoleName
    }
    assert all(c.kwargs["password"] == password for c in calls)
    assert password not in capsys.readouterr().out


@pytest.mark.parametrize("case", ["production", "debug_off", "remote", "existing", "missing"])
def test_refuse_unsafe_setup(local_demo, case, monkeypatch):
    if case == "production":
        demo.settings.SETTINGS_MODULE = "config.settings.prod"
    elif case == "debug_off":
        demo.settings.DEBUG = False
    elif case == "remote":
        demo.connection.settings_dict["HOST"] = "db.example.test"
    elif case == "existing":
        demo.User.objects.exists.return_value = True
    else:
        monkeypatch.delenv("SEED_USER_PASSWORD")
    with pytest.raises(CommandError):
        local_demo.handle()
    demo.User.objects.create_user.assert_not_called()
