"""Production settings (final security review S-1): HTTPS only, secure cookies, DEBUG off.

Use with DJANGO_SETTINGS_MODULE=config.settings.prod behind HTTPS. HSTS starts at one hour;
raise DJANGO_HSTS_SECONDS only once HTTPS works on every host (browsers remember it).
Behind a TLS-terminating proxy set DJANGO_TRUST_X_FORWARDED_PROTO=true (only if the proxy
overwrites that header)."""

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import (
    DEFAULT_FROM_EMAIL,
    EMAIL_BACKEND,
    EMAIL_HOST,
    INSTALLED_APPS,
    PASSWORD_RESET_ENABLED,
    env,
)

DEBUG = False  # never from the environment here

SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = env.int("DJANGO_HSTS_SECONDS", default=3600)
# Off by default (security.W005/W021): both bind every subdomain and are hard to undo.
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("DJANGO_HSTS_INCLUDE_SUBDOMAINS", default=False)
SECURE_HSTS_PRELOAD = env.bool("DJANGO_HSTS_PRELOAD", default=False)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# nginx caches /static/ for days (deploy/nginx/gymmng.conf): hashed file names make every
# changed CSS/JS file a new URL, so browsers never keep a stale copy. Needs collectstatic.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "apps.core.storage.HashedStaticStorage"},
}
# Same app, but collectstatic skips static/src (Tailwind input). Only here: pytest-django's
# live_server serves static files only when the literal "django.contrib.staticfiles" is listed.
INSTALLED_APPS = [
    "apps.core.storage.StaticFilesConfig" if app == "django.contrib.staticfiles" else app
    for app in INSTALLED_APPS
]

if env.bool("DJANGO_TRUST_X_FORWARDED_PROTO", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# R-2: a "forgot password" link that cannot send mail misleads users; refuse to start.
_SMTP = EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend"
if PASSWORD_RESET_ENABLED and _SMTP and not (EMAIL_HOST and DEFAULT_FROM_EMAIL):
    raise ImproperlyConfigured(
        "DJANGO_PASSWORD_RESET_ENABLED needs EMAIL_HOST and DEFAULT_FROM_EMAIL (see .env.example)."
    )
