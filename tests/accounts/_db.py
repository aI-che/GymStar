"""Typed DB helpers for tests (pyright cannot infer transaction.atomic() without stubs)."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import cast

import pytest
from django.db import IntegrityError, transaction


def savepoint() -> AbstractContextManager[None]:
    """A savepoint, so an expected DB error does not abort the test's transaction."""
    return cast(AbstractContextManager[None], transaction.atomic())


@contextmanager
def rejected(match: str) -> Iterator[None]:
    """Expect PostgreSQL to raise IntegrityError whose message contains `match`."""
    with pytest.raises(IntegrityError, match=match), savepoint():
        yield
