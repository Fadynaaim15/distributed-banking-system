"""Database layer for the banking app.

Every database call in this service goes through this module, so there is one
place that owns the connection pool, the transaction boundaries, the retry
policy and the failover behaviour.

Why psycopg3: CockroachDB v23.1 speaks the PostgreSQL wire protocol, so the
same driver talks to the three-node cluster and to a plain PostgreSQL during
local development. psycopg3 also adapts Python ``Decimal`` to SQL ``numeric``
without passing through ``float``, which is what keeps the money exact.

Member 3 wrote the pool, the transaction boundaries and the first version of the
retry and failover behaviour. Member 5 (failure testing) extended that same code
instead of writing a second layer beside it, for the four gaps a node going down
in the middle of traffic exposed:

1. libpq now gets a ``connect_timeout``. Without it, a node whose machine has
   stopped answering is not abandoned until the operating system's TCP timeout
   expires (tens of seconds), and every request waiting for a new connection
   turns into a pool timeout and a 503.
2. A lost connection is retried for a failover budget (``DB_FAILOVER_BUDGET``,
   20 seconds by default) instead of a fixed number of attempts. The point of
   the retry during a node failure is to wait for the pool to find a healthy
   node, not to count tries. Serialization failures still follow
   ``DB_MAX_ATTEMPTS``: they are contention, not failover.
3. A pool timeout inside that budget counts as a failover error, so a burst of
   requests that arrives while the pool is reconnecting is served once the pool
   has a connection again, instead of failing immediately.
4. ``serving_node()``, ``cluster_nodes()`` and ``retry_stats()`` make the
   failover visible through ``GET /cluster``: the traffic keeps going and the
   node id underneath it changes. That is the evidence the failure test needs.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from typing import Awaitable, Callable, Optional, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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

# The subset that means "the node I was talking to is gone", as opposed to "the
# transaction lost a conflict". Only these are retried for the whole failover
# budget; a conflict keeps the fixed attempt count so a hot row cannot keep a
# request alive for 20 seconds.
FAILOVER_SQLSTATES = frozenset({"40003", "08000", "08001", "08003", "08004", "08006", "57P03"})

# Pool problems are not retried here: the pool reconnects on its own, and
# retrying a closed or exhausted pool only adds latency before the 503.
# (A pool timeout is the one exception, and only inside the failover budget.)
POOL_ERRORS = (
    psycopg_pool.PoolClosed,
    psycopg_pool.PoolTimeout,
    psycopg_pool.TooManyRequests,
)

_pool: Optional[AsyncConnectionPool] = None

# Counters for GET /cluster. Plain dict on purpose: this is a single-process
# service and the values are only read for diagnostics.
_retry_stats: dict[str, object] = {"total": 0, "failover": 0, "by_reason": {}, "last": None}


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


def _with_failover_defaults(url: str) -> str:
    """Add the connection parameters the failure test needs, unless set already.

    ``connect_timeout`` is the important one: it is the deadline for a single
    host in the multi-host list. Five seconds is long enough for a healthy node
    on a laptop and short enough that a dead one costs one retry instead of a
    client timeout.

    ``application_name`` makes this app show up by name in the CockroachDB DB
    Console under SQL Activity, which is what the dashboard part of the failure
    test looks at.
    """
    if not url.startswith(("postgresql://", "postgres://")):
        return url
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.setdefault("connect_timeout", str(int(_env_float("DB_TCP_CONNECT_TIMEOUT", 5.0))))
    query.setdefault("application_name", os.getenv("DB_APPLICATION_NAME", "banking-app"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def database_url() -> str:
    return _with_failover_defaults(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))


def dsn_hosts() -> list[str]:
    """The hosts in the connection string, without credentials, for /cluster."""
    url = database_url()
    if not url.startswith(("postgresql://", "postgres://")):
        return []
    netloc = urlsplit(url).netloc
    hosts = netloc.rsplit("@", 1)[-1]
    return [host for host in hosts.split(",") if host]


def pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("database pool is not open")
    return _pool


def retry_stats() -> dict:
    """Copy of the retry counters, read by GET /cluster."""
    return {
        "total": _retry_stats["total"],
        "failover": _retry_stats["failover"],
        "by_reason": dict(_retry_stats["by_reason"]),  # type: ignore[arg-type]
        "last": _retry_stats["last"],
    }


def _record_retry(exc: BaseException, failover: bool) -> None:
    _retry_stats["total"] = int(_retry_stats["total"]) + 1
    if failover:
        _retry_stats["failover"] = int(_retry_stats["failover"]) + 1
    by_reason = _retry_stats["by_reason"]
    assert isinstance(by_reason, dict)
    reason = exc.__class__.__name__
    by_reason[reason] = by_reason.get(reason, 0) + 1
    _retry_stats["last"] = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "error": reason,
        "failover": failover,
    }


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

    # check=... probes a pooled connection before handing it out, so a socket
    # that died with its node is replaced instead of failing a request. It costs
    # one round trip per checkout, so it is off by default and switched on with
    # DB_POOL_CHECK=1. The retry below covers the same case at the cost of one
    # wasted attempt.
    pool_kwargs: dict = {}
    if os.getenv("DB_POOL_CHECK", "").lower() in {"1", "true", "yes"}:
        check = getattr(AsyncConnectionPool, "check_connection", None)
        if check is not None:
            pool_kwargs["check"] = check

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
        **pool_kwargs,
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
        logger.info("database pool open (max_size=%s, hosts=%s)", pool_.max_size, dsn_hosts())
        return


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database pool closed")


def is_failover_error(exc: BaseException) -> bool:
    """True when the error means the node we were talking to went away."""
    if isinstance(exc, (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected)):
        return False
    if isinstance(exc, psycopg_pool.PoolClosed):
        return False
    if isinstance(exc, (psycopg_pool.PoolTimeout, psycopg_pool.TooManyRequests)):
        # No connection came out of the pool in time. While the cluster still
        # has a quorum this is the pool rebuilding itself, not an outage.
        return True
    if isinstance(exc, psycopg.errors.StatementCompletionUnknown):
        return True
    if isinstance(exc, psycopg.OperationalError):
        return True
    return getattr(exc, "sqlstate", None) in FAILOVER_SQLSTATES


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, POOL_ERRORS):
        return isinstance(exc, (psycopg_pool.PoolTimeout, psycopg_pool.TooManyRequests))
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

    A lost connection is retried until the failover budget runs out, so a node
    stopping in the middle of a transfer is absorbed as long as the rest of the
    cluster can serve. A conflict (40001/40P01) keeps the fixed attempt count:
    under a hot row, retrying for 20 seconds would only make the request slower.
    """
    attempts = _env_int("DB_MAX_ATTEMPTS", 5)
    budget = _env_float("DB_FAILOVER_BUDGET", 20.0)
    hard_cap = max(attempts, _env_int("DB_MAX_ATTEMPTS_CAP", 200))
    started = time.monotonic()
    attempt = 0

    while True:
        attempt += 1
        try:
            async with pool().connection() as conn:
                async with conn.transaction():
                    async with conn.cursor() as cur:
                        return await work(cur)
        except Exception as exc:  # noqa: BLE001 - re-raised below unless retryable
            elapsed = time.monotonic() - started
            retryable = is_retryable(exc)
            failover = retryable and is_failover_error(exc)
            within_attempts = attempt < attempts
            within_budget = failover and elapsed < budget
            if not retryable or attempt >= hard_cap or not (within_attempts or within_budget):
                raise
            _record_retry(exc, failover)
            delay = _backoff(attempt)
            if failover:
                # Never sleep past the budget: the client is waiting.
                delay = max(0.01, min(delay, budget - elapsed))
            logger.warning(
                "retrying transaction %s/%s after %s%s: %s",
                attempt,
                attempts,
                exc.__class__.__name__,
                " (failover)" if failover else "",
                exc,
            )
            await asyncio.sleep(delay)
    raise RuntimeError("retry loop exited without returning")  # pragma: no cover


# ---------------------------------------------------------------------------
# Cluster view (Member 5). Everything below only reads, and only feeds
# GET /cluster, which is what the failure test shows on camera.
# ---------------------------------------------------------------------------

SQL_SERVING_NODE = "SELECT crdb_internal.node_id() AS node_id"

SQL_CLUSTER_NODES = """
SELECT
    n.node_id,
    n.sql_address,
    n.is_live,
    COALESCE(l.draining, false) AS draining,
    n.ranges,
    n.leases
FROM crdb_internal.gossip_nodes AS n
LEFT JOIN crdb_internal.gossip_liveness AS l ON l.node_id = n.node_id
ORDER BY n.node_id
"""


async def serving_node() -> dict:
    """The node this process is talking to right now.

    After a failover this id changes, which is the cheapest proof that the app
    moved to another machine instead of dying with the one it was on.
    """

    async def work(cur):
        await cur.execute(SQL_SERVING_NODE)
        return await cur.fetchone()

    row = await run_in_transaction(work)
    return {"node_id": row["node_id"] if row else None}


async def cluster_nodes() -> list[dict]:
    """Every node the cluster knows about, with its liveness."""

    async def work(cur):
        await cur.execute(SQL_CLUSTER_NODES)
        return await cur.fetchall()

    return [dict(row) for row in await run_in_transaction(work)]


def pool_stats() -> dict:
    if _pool is None:
        return {"open": False}
    stats = dict(_pool.get_stats())
    stats["open"] = True
    return stats
