"""Banking app HTTP layer (Member 3 of the distributed banking project).

Four operations, as the assignment asks:
    POST /accounts                              open account
    GET  /accounts/{account_id}/balance         check balance
    POST /transfers                             transfer
    GET  /accounts/{account_id}/transfers       transfer history

Member 5 (failure testing) added one read-only endpoint next to them:
    GET  /cluster                               which node serves the app now,
                                                and the state of every node

Run it with:  uvicorn app.main:app --reload
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal

import psycopg
import psycopg_pool
from fastapi import FastAPI, Query, Response
from fastapi.responses import JSONResponse

from . import db
from .schemas import (
    AccountCreate,
    AccountOut,
    TransferCreate,
    TransferHistory,
    TransferHistoryItem,
    TransferOut,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("banking.api")

CENT = Decimal("0.01")

SQL_INSERT_ACCOUNT = """
INSERT INTO accounts (owner_name, balance)
VALUES (%s, %s)
RETURNING account_id, owner_name, balance, created_at
"""

SQL_SELECT_ACCOUNT = """
SELECT account_id, owner_name, balance, created_at
FROM accounts
WHERE account_id = %s
"""

SQL_SELECT_TRANSFER_BY_KEY = """
SELECT transfer_id, idempotency_key, from_account_id, to_account_id, amount, created_at
FROM transfers
WHERE idempotency_key = %s
"""

# The two rows are locked in one statement, ordered by account_id, so two
# transfers running in opposite directions lock in the same order and do not
# deadlock each other. If they still collide, the retry in db.run_in_transaction
# replays the transaction.
SQL_LOCK_ACCOUNTS = """
SELECT account_id, balance
FROM accounts
WHERE account_id = ANY(%s::uuid[])
ORDER BY account_id
FOR UPDATE
"""

SQL_INSERT_TRANSFER = """
INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount)
VALUES (%s, %s, %s, %s)
RETURNING transfer_id, idempotency_key, from_account_id, to_account_id, amount, created_at
"""

SQL_DEBIT = "UPDATE accounts SET balance = balance - %s WHERE account_id = %s"
SQL_CREDIT = "UPDATE accounts SET balance = balance + %s WHERE account_id = %s"

# One branch per direction, each matching one of the indexes Member 1 created
# (transfers_from_account_created_at_idx / transfers_to_account_created_at_idx),
# then merged and sorted once.
SQL_TRANSFER_HISTORY = """
SELECT
    direction,
    transfer_id,
    idempotency_key,
    CASE WHEN direction = 'sent' THEN to_account_id ELSE from_account_id END
        AS counterparty_account_id,
    amount,
    created_at
FROM (
    SELECT 'sent' AS direction, transfer_id, idempotency_key,
           from_account_id, to_account_id, amount, created_at
    FROM transfers
    WHERE from_account_id = %(account_id)s
    UNION ALL
    SELECT 'received' AS direction, transfer_id, idempotency_key,
           from_account_id, to_account_id, amount, created_at
    FROM transfers
    WHERE to_account_id = %(account_id)s
) AS history
ORDER BY created_at DESC, transfer_id
LIMIT %(limit)s OFFSET %(offset)s
"""


class AccountNotFound(Exception):
    def __init__(self, account_id: uuid.UUID | str):
        super().__init__(f"account {account_id} does not exist")
        self.account_id = account_id


class InsufficientFunds(Exception):
    def __init__(self, account_id: uuid.UUID, balance: Decimal, amount: Decimal):
        super().__init__(
            f"account {account_id} has {balance:.2f} and cannot send {amount:.2f}"
        )
        self.account_id = account_id
        self.balance = balance
        self.amount = amount


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.open_pool()
    try:
        yield
    finally:
        await db.close_pool()


app = FastAPI(
    title="Distributed Banking System API",
    version="1.0.0",
    description="Member 3 - banking app: accounts and transfers on CockroachDB via psycopg3.",
    lifespan=lifespan,
)


@app.exception_handler(AccountNotFound)
async def _account_not_found(request, exc: AccountNotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(InsufficientFunds)
async def _insufficient_funds(request, exc: InsufficientFunds):
    return JSONResponse(
        status_code=409,
        content={
            "detail": str(exc),
            "available_balance": f"{exc.balance:.2f}",
            "requested_amount": f"{exc.amount:.2f}",
        },
    )


@app.exception_handler(psycopg_pool.PoolTimeout)
async def _pool_timeout(request, exc: psycopg_pool.PoolTimeout):
    logger.error("database pool timeout: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "database is not available right now, try again", "error": exc.__class__.__name__},
    )


@app.exception_handler(psycopg.OperationalError)
async def _database_down(request, exc: psycopg.OperationalError):
    logger.error("database unreachable: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "database is unreachable, try again", "error": exc.__class__.__name__},
    )


@app.get("/cluster", tags=["health"])
async def cluster():
    """Where the app is connected, and the state of the cluster.

    The failure test reads this once a second. ``serving_node.node_id`` is the
    node that answered this request: when a machine is stopped, the id changes
    while the request rate stays the same, which is the whole proof of the
    failover in one number.
    """
    try:
        serving = await db.serving_node()
        nodes = await db.cluster_nodes()
    except Exception as exc:  # noqa: BLE001 - reported as 503 like the rest
        logger.error("cluster view unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"detail": "cluster view unavailable", "error": exc.__class__.__name__},
        )

    live = sum(1 for node in nodes if node.get("is_live"))
    return {
        "serving_node": serving,
        "cluster": {
            "nodes": nodes,
            "total_nodes": len(nodes),
            "live_nodes": live,
            "quorum": live >= (len(nodes) // 2 + 1),
        },
        "dsn_hosts": db.dsn_hosts(),
        "pool": db.pool_stats(),
        "retries": db.retry_stats(),
    }


@app.get("/health", tags=["health"])
async def health():
    """Liveness plus a real database round trip, used while testing failover."""
    try:
        await db.ping()
    except Exception as exc:  # noqa: BLE001 - health must never raise
        logger.error("health check failed: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "unreachable", "error": exc.__class__.__name__},
        )
    return {"status": "ok", "database": "reachable"}


@app.post("/accounts", response_model=AccountOut, status_code=201, tags=["accounts"])
async def open_account(payload: AccountCreate) -> AccountOut:
    """Open an account. The account_id is a UUID generated by the database."""

    async def work(cur):
        await cur.execute(SQL_INSERT_ACCOUNT, (payload.owner_name, payload.initial_balance))
        return await cur.fetchone()

    return await db.run_in_transaction(work)


@app.get("/accounts/{account_id}/balance", response_model=AccountOut, tags=["accounts"])
async def check_balance(account_id: uuid.UUID) -> AccountOut:
    """Current balance of one account."""

    async def work(cur):
        await cur.execute(SQL_SELECT_ACCOUNT, (account_id,))
        return await cur.fetchone()

    row = await db.run_in_transaction(work)
    if row is None:
        raise AccountNotFound(account_id)
    return row


async def _find_transfer_by_key(cur, key: uuid.UUID):
    await cur.execute(SQL_SELECT_TRANSFER_BY_KEY, (key,))
    return await cur.fetchone()


async def _transfer_transaction(cur, payload: TransferCreate, key: uuid.UUID, amount: Decimal):
    existing = await _find_transfer_by_key(cur, key)
    if existing is not None:
        # Same idempotency_key, so this transfer already happened. Return it and
        # move no money.
        return existing, True

    await cur.execute(
        SQL_LOCK_ACCOUNTS, ([str(payload.from_account_id), str(payload.to_account_id)],)
    )
    locked = {row["account_id"]: row for row in await cur.fetchall()}
    for account_id in (payload.from_account_id, payload.to_account_id):
        if account_id not in locked:
            raise AccountNotFound(account_id)

    source = locked[payload.from_account_id]
    if source["balance"] < amount:
        raise InsufficientFunds(payload.from_account_id, source["balance"], amount)

    await cur.execute(
        SQL_INSERT_TRANSFER,
        (key, payload.from_account_id, payload.to_account_id, amount),
    )
    row = await cur.fetchone()

    # Debit and credit in the same transaction as the transfer row: either all
    # three statements commit or none of them do.
    await cur.execute(SQL_DEBIT, (amount, payload.from_account_id))
    await cur.execute(SQL_CREDIT, (amount, payload.to_account_id))
    return row, False


@app.post("/transfers", response_model=TransferOut, status_code=201, tags=["transfers"])
async def create_transfer(payload: TransferCreate, response: Response) -> TransferOut:
    """Move money between two accounts.

    Returns 201 for a new transfer and 200 when the same idempotency_key comes
    back, in which case the original transfer is returned untouched.
    """
    key = payload.idempotency_key or uuid.uuid4()
    amount = payload.amount.quantize(CENT)

    try:
        row, replayed = await db.run_in_transaction(
            lambda cur: _transfer_transaction(cur, payload, key, amount)
        )
    except psycopg.errors.UniqueViolation:
        # Two requests with the same key raced. The unique constraint on
        # idempotency_key let exactly one through; answer the other with it.
        row = await db.run_in_transaction(lambda cur: _find_transfer_by_key(cur, key))
        if row is None:
            raise
        replayed = True

    if replayed:
        response.status_code = 200
    return {**row, "replayed": replayed}


@app.get(
    "/accounts/{account_id}/transfers",
    response_model=TransferHistory,
    tags=["transfers"],
)
async def transfer_history(
    account_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> TransferHistory:
    """Transfers this account sent and received, newest first."""

    async def work(cur):
        await cur.execute(SQL_SELECT_ACCOUNT, (account_id,))
        if await cur.fetchone() is None:
            raise AccountNotFound(account_id)
        await cur.execute(
            SQL_TRANSFER_HISTORY,
            {"account_id": account_id, "limit": limit, "offset": offset},
        )
        return await cur.fetchall()

    rows = await db.run_in_transaction(work)
    transfers = [TransferHistoryItem(**row) for row in rows]
    return TransferHistory(
        account_id=account_id,
        count=len(transfers),
        limit=limit,
        offset=offset,
        transfers=transfers,
    )
