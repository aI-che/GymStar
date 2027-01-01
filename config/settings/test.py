"""pytest-django settings: the throwaway test DB is created by the CREATEDB-only test role."""

from .base import *  # noqa: F403
from .base import DATABASES, env

DATABASES["default"] = {
    **DATABASES["default"],
    "USER": env("TEST_DB_USER"),
    "PASSWORD": env("TEST_DB_PASSWORD"),
}
# audit_log points at the same server/name, so Django shares the single test DB
# (test_<POSTGRES_DB>) and only the connecting role differs.

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # speed; tests only

# Throttle counters per test process, emptied before every test (tests/conftest.py).
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "throttle": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "TIMEOUT": 900,
        "OPTIONS": {"MAX_ENTRIES": 10000},
    },
}

# R-2: the reset flow is on in tests; pytest-django swaps in the locmem mail backend.
PASSWORD_RESET_ENABLED = True
