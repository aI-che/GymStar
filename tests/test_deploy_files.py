"""Production files (docs/14 §3): gunicorn loads the prod app, and the nginx / systemd files
keep the guarantees the settings rely on. No server is started; no database is touched."""

import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
NGINX = (DEPLOY / "nginx" / "gymmng.conf").read_text()
APP = "config.wsgi:application"
UNIT = (DEPLOY / "systemd" / "gymmng.service").read_text()


def _gunicorn_settings() -> dict:
    namespace: dict = {}
    exec((DEPLOY / "gunicorn.conf.py").read_text(), namespace)  # noqa: S102 - our own file
    return namespace


def test_gunicorn_loads_the_production_app():
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_ALLOW_ASYNC_UNSAFE"}
    env |= {"DJANGO_SETTINGS_MODULE": "config.settings.prod", "DJANGO_ALLOWED_HOSTS": "gym.example",
            "DJANGO_SECRET_KEY": secrets.token_urlsafe(50)}  # fmt: skip
    gunicorn = Path(sys.executable).with_name("gunicorn")
    result = subprocess.run(  # noqa: S603 - fixed argv
        [str(gunicorn), "--check-config", "-c", "deploy/gunicorn.conf.py", APP],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


def test_gunicorn_listens_locally_with_few_sync_workers():
    conf = _gunicorn_settings()
    assert conf["bind"].startswith("127.0.0.1:") and conf["worker_class"] == "sync"
    assert conf["workers"] <= 8  # each worker holds one audit connection; the role allows 20
    assert "%(q)s" not in conf["access_log_format"]  # no query strings in the access log


def test_nginx_redirects_to_https_and_overwrites_forwarding_headers():
    assert "return 301 https://$host$request_uri;" in NGINX and "listen 443 ssl;" in NGINX
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in NGINX
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in NGINX  # last entry = real client
    assert "$proxy_add_x_forwarded_for" not in NGINX
    bind = _gunicorn_settings()["bind"]
    assert f"proxy_pass http://{bind};" in NGINX


def test_nginx_serves_collectstatic_output():
    alias = re.search(r"location /static/ \{\s*alias /srv/GymMng/(\S+?)/;", NGINX)
    assert alias and alias.group(1) == "staticfiles"  # STATIC_ROOT = BASE_DIR / "staticfiles"


def test_systemd_runs_audit_startup_steps_before_the_server():
    lines = [line for line in UNIT.splitlines() if line.startswith(("ExecStartPre=", "ExecStart="))]
    assert [line.split()[-1] for line in lines[:2]] == ["audit_replay_fallback", "audit_reconcile"]
    assert lines[2].startswith("ExecStart=") and "-c deploy/gunicorn.conf.py" in lines[2]
    assert "Environment=DJANGO_SETTINGS_MODULE=config.settings.prod" in UNIT


def test_systemd_documents_creating_its_writable_directories():
    """ReadWritePaths on a missing directory stops the unit (226/NAMESPACE)."""
    paths = re.search(r"^ReadWritePaths=(.+)$", UNIT, re.M)
    assert paths, "no ReadWritePaths"
    install = re.search(r"install -d -m 0700 -o gymmng -g gymmng (.+)$", UNIT, re.M)
    assert install and install.group(1).split() == paths.group(1).split()


_COLLECT = """
import django, sys
from django.conf import settings
django.setup()
settings.STATIC_ROOT = sys.argv[1]
from django.core.management import call_command
from django.templatetags.static import static
call_command("collectstatic", "--noinput", verbosity=0)
print(static("css/app.css"))
"""


def test_collectstatic_gives_hashed_names_for_nginx_caching(tmp_path):
    """nginx caches /static/ for 7 days: prod must serve content-hashed names."""
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_ALLOW_ASYNC_UNSAFE"}
    env |= {"DJANGO_SETTINGS_MODULE": "config.settings.prod", "DJANGO_ALLOWED_HOSTS": "gym.example",
            "DJANGO_SECRET_KEY": secrets.token_urlsafe(50)}  # fmt: skip
    result = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", _COLLECT, str(tmp_path)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    url = result.stdout.strip()
    assert re.fullmatch(r"/static/css/app\.[0-9a-f]{12}\.css", url), url
    assert (tmp_path / url.removeprefix("/static/")).is_file()
    assert (tmp_path / "staticfiles.json").is_file()
    assert not (tmp_path / "src").exists()  # Tailwind input is not published
    assert "expires 7d;" in NGINX
