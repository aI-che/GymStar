"""Final security review S-1: a production settings module passes `check --deploy`.

Runs in a subprocess so the test process keeps config.settings.test."""

import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESET = "DJANGO_PASSWORD_RESET_ENABLED"


def _base_env() -> dict[str, str]:
    """The test process's environment without test-only switches (the Playwright smoke tests
    set DJANGO_ALLOW_ASYNC_UNSAFE, which `check --deploy` rightly refuses)."""
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_ALLOW_ASYNC_UNSAFE"}
    # Use a temporary key to avoid security.W009 on a fresh install.
    env["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(50)
    return env


def _deploy_check(**env: str) -> subprocess.CompletedProcess[str]:
    child = {**_base_env(), "DJANGO_SETTINGS_MODULE": "config.settings.prod",
             "DJANGO_DEBUG": "true", "DJANGO_ALLOWED_HOSTS": "gym.example", **env}  # fmt: skip
    return subprocess.run(
        [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
        cwd=ROOT,
        env=child,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_prod_settings_pass_the_deploy_check():
    result = _deploy_check(DJANGO_HSTS_INCLUDE_SUBDOMAINS="true", DJANGO_HSTS_PRELOAD="true")
    assert result.returncode == 0, result.stdout + result.stderr


def test_by_default_only_the_two_hsts_scope_choices_remain():
    result = _deploy_check()
    found = {w for w in ("W004", "W005", "W008", "W012", "W016", "W021") if w in result.stderr}
    assert found == {"W005", "W021"}


def test_prod_settings_force_debug_off_and_secure_cookies():
    code = (
        "import django; django.setup(); from django.conf import settings as s;"
        "print(s.DEBUG, s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE, s.SECURE_SSL_REDIRECT,"
        " s.SECURE_HSTS_SECONDS > 0, s.SESSION_COOKIE_HTTPONLY)"
    )
    env = {**_base_env(), "DJANGO_SETTINGS_MODULE": "config.settings.prod", "DJANGO_DEBUG": "true"}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,  # noqa: S603 - fixed argv
                         text=True, timeout=60, check=True).stdout.split()  # fmt: skip
    assert out == ["False", "True", "True", "True", "True", "True"]


def test_reset_enabled_without_smtp_refuses_to_start():
    """R-2: a "forgot password" link that cannot send mail misleads users; fail loudly."""
    result = _deploy_check(**{RESET: "true", "EMAIL_HOST": "", "DEFAULT_FROM_EMAIL": ""})
    assert result.returncode != 0 and "EMAIL_HOST" in result.stderr


def test_reset_with_smtp_settings_passes_the_deploy_check():
    result = _deploy_check(**{
        RESET: "true", "EMAIL_HOST": "smtp.example.test",
        "DEFAULT_FROM_EMAIL": "GymMng <no-reply@example.test>",
        "DJANGO_HSTS_INCLUDE_SUBDOMAINS": "true", "DJANGO_HSTS_PRELOAD": "true",
    })  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
