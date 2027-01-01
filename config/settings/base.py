"""Base settings shared by every environment. Secrets come only from the environment / .env."""

import os
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
# Values already present in the process environment take precedence over .env.
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = [
    h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()
]

# No django.contrib.admin: every operation goes through the portals / service layer (K22).
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",  # ExclusionConstraint (K20)
    "apps.core",
    "apps.accounts",
    "apps.audit",
    "apps.memberships",
    "apps.billing",
    "apps.facilities",
    "apps.scheduling",
    "apps.training",
    "apps.announcements",
    "apps.portal",
]

AUTH_USER_MODEL = "accounts.User"  # db_table "users" (docs/01 §4, K8)
# users.email is unique only as UNIQUE (lower(email)) per docs/02 (docs/04 K28).
SILENCED_SYSTEM_CHECKS = ["auth.E003"]

MIDDLEWARE = [
    "apps.audit.middleware.RequestSQLMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Right after authentication so executed_by_user_id is known (K21).
    "apps.audit.middleware.AuditLoggerMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.portal.nav.nav",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"  # synchronous WSGI only (docs/01)


def _postgres(user_var: str, password_var: str) -> dict:
    """One PostgreSQL alias. Only the role differs between aliases (docs/06)."""
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB"),
        "USER": env(user_var),
        "PASSWORD": env(password_var),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": env.int("POSTGRES_PORT", default=5432),
        "ATOMIC_REQUESTS": False,
        "AUTOCOMMIT": True,
        "CONN_MAX_AGE": 0,
    }


DATABASES = {
    # Business operations: least-privilege application role.
    "default": _postgres("APP_DB_USER", "APP_DB_PASSWORD"),
    # Independent autocommit connection used only for query_logs (docs/05).
    "audit_log": _postgres("AUDIT_DB_USER", "AUDIT_DB_PASSWORD"),
}
DATABASE_ROUTERS = ["config.db_routers.AuditLogRouter"]

# The superuser admin role must never reach Django (docs/06).
_ADMIN_ROLE = os.environ.get("POSTGRES_USER")
for _alias, _db in DATABASES.items():
    if _ADMIN_ROLE and _db["USER"] == _ADMIN_ROLE:
        raise ImproperlyConfigured(f"DATABASES[{_alias!r}] uses the PostgreSQL admin role.")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Europe/Istanbul"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# R-1/R-3 failure throttles (apps/accounts/throttle.py): a file cache, shared by the workers
# of one host, no DB table. TIMEOUT = the throttle window.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "throttle": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": env.str("DJANGO_THROTTLE_DIR", default=str(BASE_DIR / "var" / "throttle")),
        "TIMEOUT": 900,
        # The default 300 entries would cull live locks early.
        "OPTIONS": {"MAX_ENTRIES": 10000},
    },
}
# Behind a reverse proxy that appends the client address to X-Forwarded-For (only then).
LOGIN_THROTTLE_TRUST_X_FORWARDED_FOR = env.bool("DJANGO_TRUST_X_FORWARDED_FOR", default=False)

# R-2 password reset (apps/accounts/password_reset.py): off until e-mail delivery works.
# SMTP values come only from .env; the password is never written anywhere else.
PASSWORD_RESET_ENABLED = env.bool("DJANGO_PASSWORD_RESET_ENABLED", default=False)
PASSWORD_RESET_TIMEOUT = 3600  # one hour
EMAIL_BACKEND = env.str(
    "DJANGO_EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_HOST = env.str("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env.str("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env.str("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_TIMEOUT = 10  # seconds; a stuck server must not hold a worker
DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="")
