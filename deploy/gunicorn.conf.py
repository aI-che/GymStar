"""gunicorn settings for production (docs/14 §3). Started by deploy/systemd/gymmng.service.

Sync workers only (the project is synchronous WSGI, NFR-01). Every worker holds one `default`
and one `audit_log` connection: keep workers + cron jobs below the audit role's
CONNECTION LIMIT 20 (docs/05) and the app role's 50 (docs/06)."""

import os

bind = os.environ.get("GUNICORN_BIND", "127.0.0.1:8000")  # nginx only; never public
workers = min(int(os.environ.get("GUNICORN_WORKERS", "3")), 8)
worker_class = "sync"
timeout = 30
graceful_timeout = 30
max_requests = 1000  # recycle workers slowly; jitter avoids all restarting together
max_requests_jitter = 100
# nginx on this host sets X-Forwarded-Proto; Django trusts it only via
# DJANGO_TRUST_X_FORWARDED_PROTO (config/settings/prod.py).
forwarded_allow_ips = "127.0.0.1"
accesslog = "-"  # journald via systemd; the query string is not logged
access_log_format = '%(h)s "%(m)s %(U)s %(H)s" %(s)s %(b)s %(M)sms'
errorlog = "-"
loglevel = "info"
