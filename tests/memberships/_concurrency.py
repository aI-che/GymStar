"""Run callables on their own connections while this session holds a lock, and release it
only after all of them are queued on it, so they really overlap (not just start together)."""

import threading
import time
from collections.abc import Callable

from django.db import connection, connections

from tests.audit._audit import plain_atomic


def _waiters(patterns: list[str]) -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT pg_stat_clear_snapshot()")  # we poll from inside a transaction
        cur.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE wait_event_type = 'Lock' AND query LIKE ANY(%s) AND pid <> pg_backend_pid()",
            [patterns],
        )
        return cur.fetchone()[0]


def run_queued(
    lock_sql: str, params: list, calls: list[Callable[[], object]], waiting: str | list[str]
) -> list[object]:
    """Hold `lock_sql`, start `calls`, wait until len(calls) sessions wait on a lock while
    running a query LIKE (any of) `waiting`, release; return each result or exception."""
    patterns = [waiting] if isinstance(waiting, str) else waiting
    results: list[object] = [None] * len(calls)

    def target(i: int) -> None:
        try:
            results[i] = calls[i]()
        except BaseException as exc:
            results[i] = exc
        finally:
            connections.close_all()

    threads = [threading.Thread(target=target, args=(i,)) for i in range(len(calls))]
    with plain_atomic(), connection.cursor() as cur:
        cur.execute(lock_sql, params)
        for t in threads:
            t.start()
        deadline = time.monotonic() + 15
        while _waiters(patterns) < len(calls):
            assert time.monotonic() < deadline, "the calls never queued on the lock"
            time.sleep(0.02)
    for t in threads:
        t.join(timeout=60)
    return results
