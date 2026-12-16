"""Member 4 tests: transaction retry and idempotency.

Part A (unit tests, no database needed)
    Checks db.run_in_transaction retries the right errors, backs off, and gives
    up after DB_MAX_ATTEMPTS. Errors are simulated, so the result is deterministic.

Part B (API tests, need the cluster and the app running)
    Checks idempotency and concurrent transfers end to end through HTTP.

Run from the repo root:
    pip install requests
    $env:DATABASE_URL = "postgresql://root@localhost:26257/bank?sslmode=disable"
    uvicorn app.main:app          # in another terminal
    python -m pytest tests -v
"""
import asyncio
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import psycopg
import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import db  # noqa: E402

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
TIMEOUT = 30


# =========================================================================
# Part A - retry logic (unit tests)
# =========================================================================

class _Ctx:
    def __init__(self, value=None):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *exc):
        return False


class _FakeConn:
    def transaction(self):
        return _Ctx()

    def cursor(self):
        return _Ctx(object())


class _FakePool:
    def connection(self):
        return _Ctx(_FakeConn())


@pytest.fixture
def fake_db(monkeypatch):
    monkeypatch.setattr(db, "pool", lambda: _FakePool())
    monkeypatch.setenv("DB_RETRY_BASE_DELAY", "0.001")
    monkeypatch.setenv("DB_RETRY_MAX_DELAY", "0.01")


def _run_with_failures(error_factory, failures):
    """Run a transaction whose work fails `failures` times, then succeeds."""
    calls = {"n": 0}

    async def work(cur):
        calls["n"] += 1
        if calls["n"] <= failures:
            raise error_factory()
        return "committed"

    result = asyncio.run(db.run_in_transaction(work))
    return result, calls["n"]


def test_retries_serialization_failure_40001_then_succeeds(fake_db):
    result, calls = _run_with_failures(lambda: psycopg.errors.SerializationFailure("restart"), 2)
    assert result == "committed"
    assert calls == 3  # 2 failures + 1 success


def test_retries_deadlock_40P01(fake_db):
    result, calls = _run_with_failures(lambda: psycopg.errors.DeadlockDetected("deadlock"), 1)
    assert result == "committed"
    assert calls == 2


def test_retries_lost_connection(fake_db):
    result, calls = _run_with_failures(lambda: psycopg.OperationalError("connection lost"), 2)
    assert result == "committed"
    assert calls == 3


def test_gives_up_after_max_attempts(fake_db, monkeypatch):
    monkeypatch.setenv("DB_MAX_ATTEMPTS", "3")
    calls = {"n": 0}

    async def work(cur):
        calls["n"] += 1
        raise psycopg.errors.SerializationFailure("always conflicts")

    with pytest.raises(psycopg.errors.SerializationFailure):
        asyncio.run(db.run_in_transaction(work))
    assert calls["n"] == 3


@pytest.mark.parametrize(
    "error",
    [psycopg.errors.UniqueViolation("dup"), psycopg.errors.CheckViolation("check"), ValueError("bug")],
)
def test_does_not_retry_non_retryable_errors(fake_db, error):
    calls = {"n": 0}

    async def work(cur):
        calls["n"] += 1
        raise error

    with pytest.raises(type(error)):
        asyncio.run(db.run_in_transaction(work))
    assert calls["n"] == 1


def test_backoff_grows_and_is_capped(monkeypatch):
    monkeypatch.setenv("DB_RETRY_BASE_DELAY", "0.05")
    monkeypatch.setenv("DB_RETRY_MAX_DELAY", "1.0")
    # jitter multiplies by 0.5..1.5, so compare the upper/lower envelopes
    assert db._backoff(1) <= 0.05 * 1.5
    assert db._backoff(3) >= 0.05 * 4 * 0.5
    assert db._backoff(20) <= 1.0 * 1.5


# =========================================================================
# Part B - idempotency and concurrency (API tests)
# =========================================================================

def create_account(name, balance="1000.00"):
    r = requests.post(
        f"{BASE_URL}/accounts",
        json={"owner_name": name, "initial_balance": balance},
        timeout=TIMEOUT,
    )
    assert r.status_code == 201, r.text
    return r.json()["account_id"]


def get_balance(account_id):
    r = requests.get(f"{BASE_URL}/accounts/{account_id}/balance", timeout=TIMEOUT)
    assert r.status_code == 200, r.text
    return Decimal(r.json()["balance"])


def transfer(from_id, to_id, amount, key=None):
    return requests.post(
        f"{BASE_URL}/transfers",
        json={
            "from_account_id": from_id,
            "to_account_id": to_id,
            "amount": str(amount),
            "idempotency_key": key or str(uuid.uuid4()),
        },
        timeout=TIMEOUT,
    )


@pytest.fixture(scope="module")
def api_up():
    try:
        r = requests.get(f"{BASE_URL}/health", timeout=5)
    except requests.RequestException as exc:
        pytest.fail(f"API is not running at {BASE_URL}: {exc}")
    assert r.status_code == 200, f"API is up but the database is unreachable: {r.text}"


@pytest.mark.usefixtures("api_up")
class TestIdempotency:
    def test_same_key_sequentially_debits_once(self):
        a, b = create_account("idem-A"), create_account("idem-B")
        key = str(uuid.uuid4())

        first = transfer(a, b, "100.00", key)
        assert first.status_code == 201
        assert first.json()["replayed"] is False
        transfer_id = first.json()["transfer_id"]

        for _ in range(4):
            again = transfer(a, b, "100.00", key)
            assert again.status_code == 200
            assert again.json()["replayed"] is True
            assert again.json()["transfer_id"] == transfer_id

        assert get_balance(a) == Decimal("900.00")
        assert get_balance(b) == Decimal("1100.00")

    def test_same_key_in_parallel_debits_once(self):
        a, b = create_account("par-idem-A"), create_account("par-idem-B")
        key = str(uuid.uuid4())

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(lambda _: transfer(a, b, "50.00", key), range(10)))

        assert all(r.status_code in (200, 201) for r in results), [r.text for r in results]
        assert sum(1 for r in results if r.status_code == 201) == 1
        assert len({r.json()["transfer_id"] for r in results}) == 1
        assert get_balance(a) == Decimal("950.00")
        assert get_balance(b) == Decimal("1050.00")

    def test_replayed_transfer_appears_once_in_history(self):
        a, b = create_account("hist-A"), create_account("hist-B")
        key = str(uuid.uuid4())
        transfer(a, b, "10.00", key)
        transfer(a, b, "10.00", key)

        r = requests.get(f"{BASE_URL}/accounts/{a}/transfers", timeout=TIMEOUT)
        assert r.status_code == 200
        assert r.json()["count"] == 1
        assert r.json()["transfers"][0]["direction"] == "sent"


@pytest.mark.usefixtures("api_up")
class TestConcurrency:
    def test_concurrent_transfers_same_accounts_keep_total_constant(self):
        """Many transfers on the same two rows force serialization conflicts.
        The retry logic must absorb them and keep the money exact."""
        a, b = create_account("conc-A", "5000.00"), create_account("conc-B", "5000.00")
        n, amount = 20, Decimal("10.00")

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(lambda _: transfer(a, b, amount), range(n)))

        failed = [(r.status_code, r.text) for r in results if r.status_code != 201]
        assert not failed, failed
        assert get_balance(a) == Decimal("5000.00") - n * amount
        assert get_balance(b) == Decimal("5000.00") + n * amount

    def test_opposite_direction_transfers_do_not_deadlock(self):
        a, b = create_account("opp-A", "2000.00"), create_account("opp-B", "2000.00")

        def run(i):
            return transfer(a, b, "5.00") if i % 2 == 0 else transfer(b, a, "5.00")

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(run, range(20)))

        failed = [(r.status_code, r.text) for r in results if r.status_code != 201]
        assert not failed, failed
        assert get_balance(a) + get_balance(b) == Decimal("4000.00")

    def test_concurrent_overdraw_never_goes_negative(self):
        a, b = create_account("over-A", "100.00"), create_account("over-B", "0.00")

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(lambda _: transfer(a, b, "30.00"), range(10)))

        ok = [r for r in results if r.status_code == 201]
        rejected = [r for r in results if r.status_code == 409]
        assert len(ok) == 3  # 100 / 30 = 3 transfers fit
        assert len(rejected) == 7
        assert get_balance(a) == Decimal("10.00")
        assert get_balance(b) == Decimal("90.00")


@pytest.mark.usefixtures("api_up")
class TestValidation:
    def test_insufficient_funds_returns_409(self):
        a, b = create_account("poor-A", "10.00"), create_account("poor-B")
        r = transfer(a, b, "500.00")
        assert r.status_code == 409
        assert r.json()["available_balance"] == "10.00"
        assert get_balance(a) == Decimal("10.00")

    def test_same_account_returns_422(self):
        a = create_account("self")
        assert transfer(a, a, "1.00").status_code == 422

    def test_negative_amount_returns_422(self):
        a, b = create_account("neg-A"), create_account("neg-B")
        assert transfer(a, b, "-5.00").status_code == 422

    def test_malformed_idempotency_key_returns_422(self):
        a, b = create_account("key-A"), create_account("key-B")
        assert transfer(a, b, "1.00", key="not-a-uuid").status_code == 422

    def test_unknown_account_returns_404(self):
        a = create_account("known")
        assert transfer(a, str(uuid.uuid4()), "1.00").status_code == 404
