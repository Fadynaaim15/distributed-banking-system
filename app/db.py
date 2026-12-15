"""Database layer for the banking app.

Every database call in this service goes through this module, so there is one
place that owns the connection pool, the transaction boundaries, the retry
policy and the failover behaviour.

Why psycopg3: CockroachDB v23.1 speaks the PostgreSQL wire protocol, so the
same driver talks to the three-node cluster and to a plain PostgreSQL during
local development. psycopg3 also adapts Python ``Decimal`` to SQL ``numeric``
without passing through ``float``, which is what keeps the money exact.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from typing import Awaitable, Callable, Optional, TypeVar

import psycopg
import psycopg_pool
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger("banking.db")

T = TypeVar("T")

# One host, or every node of the cluster separated by commas:
#   postgresql://root@node1:26257,node2:26257,node3:26257/banking?sslmode=disable
# libpq tries the hosts in order and moves on to the next one when a host is
# down, which is the connection failover the project asks for.
DEFAULT_DATABASE_URL = "postgresql://root@localhost:26257/banking?sslmode=disable"

# SQLSTATE values where re-running the whole transaction is correct and safe:
#   40001 serialization_failure        - CockroachDB asks us to try again
#   40P01 deadlock_detected
#   40003 statement_completion_unknown - CockroachDB retryable transaction error
#   08000 08001 08003 08004 08006      - connection exception / lost connection
#   57P03 cannot_connect_now           - node is starting up
RETRYABLE_SQLSTATES = frozenset(
    {"40001", "40P01", "40003", "08000", "08001", "08003", "08004", "08006", "57P03"}
)

# Pool problems are not retried here: the pool reconnects on its own, and
# retrying a closed or exhausted pool only adds latency before the 503.
POOL_ERRORS = (
    psycopg_pool.PoolClosed,
    psycopg_pool.PoolTimeout,
    psycopg_pool.TooManyRequests,
)

_pool: Optional[AsyncConnectionPool] = None


def database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("database pool is not open")
    return _pool


async def ping(timeout: Optional[float] = None) -> None:
    """Cheapest possible round trip, used by /health and by the startup probe."""
    async with pool().connection(timeout=timeout) as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            await cur.fetchone()


async def open_pool() -> None:
    """Open the shared connection pool (called once, on application startup)."""
    global _pool
    if _pool is not None:
        return
    pool_ = AsyncConnectionPool(
        conninfo=database_url(),
        min_size=_env_int("DB_POOL_MIN", 1),
        max_size=_env_int("DB_POOL_MAX", 10),
        timeout=_env_float("DB_POOL_TIMEOUT", 10.0),
        # How long the pool waits between attempts to replace a lost
        # connection. Keep it short so the app recovers quickly after an outage.
        reconnect_timeout=_env_float("DB_RECONNECT_TIMEOUT", 5.0),
        kwargs={"row_factory": dict_row},
        open=False,
    )
    await pool_.open()
    _pool = pool_

    # Probe for a first connection. A database that is down does not stop the
    # app from booting: it answers /health with 503 and the pool keeps retrying
    # in the background, which is what a node restart looks like from here.
    deadline = time.monotonic() + _env_float("DB_CONNECT_TIMEOUT", 15.0)
    while True:
        try:
            await ping(timeout=1.0)
        except Exception as exc:  # noqa: BLE001 - reported, then retried
            if time.monotonic() >= deadline:
                logger.warning(
                    "database not reachable yet (%s); the pool keeps retrying in the background",
                    exc,
                )
                return
            await asyncio.sleep(0.5)
            continue
        logger.info("database pool open (max_size=%s)", pool_.max_size)
        return


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database pool closed")


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, POOL_ERRORS):
        return False
    if isinstance(exc, (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected)):
        return True
    if isinstance(exc, psycopg.OperationalError):
        return True
    return getattr(exc, "sqlstate", None) in RETRYABLE_SQLSTATES


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter, so retries from many clients spread out."""
    base = _env_float("DB_RETRY_BASE_DELAY", 0.05)
    cap = _env_float("DB_RETRY_MAX_DELAY", 1.0)
    return min(cap, base * (2 ** (attempt - 1))) * (0.5 + random.random())


async def run_in_transaction(work: Callable[[psycopg.AsyncCursor], Awaitable[T]]) -> T:
    """Run ``work(cursor)`` inside one database transaction.

    The whole unit is retried on serialization failures, deadlocks and lost
    connections. Retrying is only correct because the work is one transaction:
    if it did not commit, none of it happened.
    """
    attempts = _env_int("DB_MAX_ATTEMPTS", 5)
    for attempt in range(1, attempts + 1):
        try:
            async with pool().connection() as conn:
                async with conn.transaction():
                    async with conn.cursor() as cur:
                        return await work(cur)
        except Exception as exc:  # noqa: BLE001 - re-raised below unless retryable
            if attempt >= attempts or not is_retryable(exc):
                raise
            delay = _backoff(attempt)
            logger.warning(
                "retrying transaction %s/%s after %s: %s",
                attempt,
                attempts,
                exc.__class__.__name__,
                exc,
            )
            await asyncio.sleep(delay)
    raise RuntimeError("retry loop exited without returning")  # pragma: no cover
