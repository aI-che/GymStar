import pytest
from django.db import connections


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):
    """`audit_log` shares the test DB with `default`, but Django only closes the
    connection of the alias it destroys. Close every other alias first so
    DROP DATABASE test_<name> does not fail with "being accessed by other users"."""
    yield
    for alias in connections:
        if alias != "default":
            connections[alias].close()


@pytest.fixture(autouse=True)
def _reference_roles(request):
    """Django flushes every table after a `transaction=True` test, which also wipes the 5
    reference roles inserted by accounts 0003 (docs/04 K23). Re-insert missing ones (no
    explicit PKs) before every DB test so later tests can rely on them."""
    if request.node.get_closest_marker("django_db") is None and not (
        {"db", "transactional_db"} & set(request.fixturenames)
    ):
        return
    request.getfixturevalue("db")
    from apps.accounts.models import Role
    from apps.accounts.roles import ensure_roles

    ensure_roles(Role)


@pytest.fixture(autouse=True)
def _empty_throttles():
    """R-1/R-3 counters (LocMem in test settings) must not leak between tests: many tests
    sign in from 127.0.0.1 with wrong passwords on purpose."""
    from django.core.cache import caches

    caches["throttle"].clear()
