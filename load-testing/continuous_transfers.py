#!/usr/bin/env python3
"""Member 5 - continuous transfer traffic for the failure test.

This script is the "real traffic" that keeps running while a database machine is
stopped. It opens a few accounts, then hammers POST /transfers from several
worker threads and prints one line per second with a running success/failure
count, so a node going down shows up immediately (or, if the app is doing its
job, does not show up at all).

Only the standard library is used, so there is nothing to install.

Typical run (from the repository root, with the app already on port 8000):

    python load-testing/continuous_transfers.py --duration 180

Useful options:
    --duration 180          stop after 180 seconds (0 = run until Ctrl+C)
    --workers 8             concurrent clients
    --accounts 10           accounts to create before starting
    --amount-max 5.00       largest transfer amount
    --base-url http://127.0.0.1:8000
    --summary-file evidence/failure-testing/traffic-summary.json

Exit code is 0 when every request was answered, 1 when at least one request
failed, so a recording ends with an unambiguous result.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import sys
import threading
import time
import uuid
from urllib.parse import urlparse

STOP = threading.Event()

# counted, not hidden: a socket-level reconnect is the client's own retry, and
# the summary says how many happened so the numbers stay honest.
RECONNECTS = 0


# --------------------------------------------------------------------------
# tiny HTTP client: one keep-alive connection per worker, one retry per
# request. Retrying a transfer is safe because every request carries its own
# idempotency_key, exactly like a real client would do.
# --------------------------------------------------------------------------
class Client:
    def __init__(self, base_url: str, timeout: float = 30.0):
        parsed = urlparse(base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 80
        self.timeout = timeout
        self.conn: http.client.HTTPConnection | None = None

    def _connect(self) -> http.client.HTTPConnection:
        if self.conn is None:
            self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self.conn

    def _drop(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001 - closing a broken socket
                pass
            self.conn = None

    def request(self, method: str, path: str, body: dict | None = None, retries: int = 1):
        """Return (status, parsed_json_or_text). Raises on a network error."""
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload else {}
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                conn = self._connect()
                conn.request(method, path, body=payload, headers=headers)
                response = conn.getresponse()
                raw = response.read()
                text = raw.decode("utf-8", "replace")
                try:
                    return response.status, json.loads(text)
                except json.JSONDecodeError:
                    return response.status, text
            except Exception as exc:  # noqa: BLE001 - reconnect once, then give up
                global RECONNECTS
                last_error = exc
                self._drop()
                if attempt < retries:
                    RECONNECTS += 1
                    time.sleep(0.2)
        raise last_error  # type: ignore[misc]


# --------------------------------------------------------------------------
# counters, printed once per second by the reporter thread
# --------------------------------------------------------------------------
class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.new = 0          # 201, money moved now
        self.replayed = 0     # 200, idempotent replay
        self.rejected = 0     # 409 insufficient funds (business answer, not a failure)
        self.failed = 0       # any other status, or a network/HTTP error
        self.latencies: list[float] = []
        self.failures: list[str] = []
        self.served_by: dict[str, int] = {}
        self.node: str = "-"
        self.node_changes: list[tuple[str, str, float]] = []
        self.started = time.monotonic()

    def record_ok(self, status: int, latency: float) -> None:
        with self.lock:
            if status == 201:
                self.new += 1
            elif status == 200:
                self.replayed += 1
            else:
                self.rejected += 1
            self.latencies.append(latency)

    def record_fail(self, detail: str) -> None:
        with self.lock:
            self.failed += 1
            if len(self.failures) < 20:
                self.failures.append(detail)

    def record_node(self, node: str) -> None:
        with self.lock:
            self.served_by[node] = self.served_by.get(node, 0) + 1
            if node != self.node:
                if self.node != "-":
                    self.node_changes.append((self.node, node, time.monotonic() - self.started))
                self.node = node

    def snapshot(self) -> dict:
        with self.lock:
            lat = sorted(self.latencies)
            n = len(lat)

            def pct(p: float) -> float:
                if not n:
                    return 0.0
                return lat[min(n - 1, int(p * n))] * 1000.0

            return {
                "new": self.new,
                "replayed": self.replayed,
                "rejected": self.rejected,
                "failed": self.failed,
                "requests": n + self.failed,
                "p50_ms": round(pct(0.50), 1),
                "p95_ms": round(pct(0.95), 1),
                "max_ms": round((lat[-1] * 1000.0) if n else 0.0, 1),
                "node": self.node,
                "node_changes": list(self.node_changes),
                "failures": list(self.failures),
            }


def reporter(stats: Stats, base_url: str, every: float) -> None:
    client = Client(base_url, timeout=3.0)
    previous = (0, 0)
    while not STOP.is_set():
        time.sleep(every)
        # which node is the app talking to right now (GET /cluster, Member 5)
        try:
            status, body = client.request("GET", "/cluster", retries=0)
            if status == 200 and isinstance(body, dict):
                node = str(body.get("serving_node", {}).get("node_id", "?"))
                live = body.get("cluster", {}).get("live_nodes", "?")
                stats.record_node(node)
            else:
                live = "?"
        except Exception:  # noqa: BLE001 - the app may be busy; not a transfer failure
            live = "?"

        snap = stats.snapshot()
        done = snap["new"] + snap["replayed"] + snap["rejected"] + snap["failed"]
        rate = (done - previous[0]) / every
        previous = (done, snap["failed"])
        elapsed = time.monotonic() - stats.started
        print(
            f"[{time.strftime('%H:%M:%S')}] {elapsed:6.0f}s  "
            f"ok={snap['new'] + snap['replayed']:>6} (new={snap['new']}, replayed={snap['replayed']})  "
            f"409={snap['rejected']:>3}  FAIL={snap['failed']:>4}  "
            f"{rate:5.1f}/s  p50={snap['p50_ms']:5.1f}ms p95={snap['p95_ms']:6.1f}ms  "
            f"node={snap['node']} live={live}",
            flush=True,
        )


def worker(stats: Stats, base_url: str, accounts: list[str], amount_max_cents: int) -> None:
    client = Client(base_url)
    while not STOP.is_set():
        sender, receiver = random.sample(accounts, 2)
        amount = f"{random.randint(1, amount_max_cents) / 100:.2f}"
        body = {
            "from_account_id": sender,
            "to_account_id": receiver,
            "amount": amount,
            "idempotency_key": str(uuid.uuid4()),
        }
        started = time.perf_counter()
        try:
            status, payload = client.request("POST", "/transfers", body, retries=1)
        except Exception as exc:  # noqa: BLE001 - a real client would see this
            stats.record_fail(f"{type(exc).__name__}: {exc}")
            continue
        latency = time.perf_counter() - started
        if status in (200, 201):
            stats.record_ok(status, latency)
        elif status == 409:
            stats.record_ok(status, latency)
        else:
            detail = payload.get("detail") if isinstance(payload, dict) else payload
            stats.record_fail(f"HTTP {status}: {detail}")


def create_accounts(base_url: str, count: int, balance: str) -> list[str]:
    client = Client(base_url)
    status, body = client.request("GET", "/health", retries=3)
    if status != 200:
        raise SystemExit(f"the API is not healthy at {base_url}: {status} {body}")

    accounts = []
    for i in range(count):
        status, body = client.request(
            "POST", "/accounts", {"owner_name": f"failure-test-{i}", "initial_balance": balance}
        )
        if status != 201:
            raise SystemExit(f"could not create account {i}: {status} {body}")
        accounts.append(body["account_id"])
    print(f"created {len(accounts)} accounts with {balance} each:", flush=True)
    for account_id in accounts:
        print(f"  {account_id}", flush=True)
    return accounts


def main() -> int:
    parser = argparse.ArgumentParser(description="continuous transfers for the failure test")
    parser.add_argument("--base-url", default=os.getenv("BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--duration", type=float, default=0, help="seconds to run, 0 = until Ctrl+C")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--accounts", type=int, default=10)
    parser.add_argument("--initial-balance", default="100000.00")
    parser.add_argument("--amount-max", default="5.00")
    parser.add_argument("--stats-every", type=float, default=1.0)
    parser.add_argument("--summary-file", default="")
    args = parser.parse_args()

    amount_max_cents = int(round(float(args.amount_max) * 100))
    accounts = create_accounts(args.base_url, args.accounts, args.initial_balance)

    stats = Stats()
    threads = [
        threading.Thread(target=worker, args=(stats, args.base_url, accounts, amount_max_cents), daemon=True)
        for _ in range(args.workers)
    ]
    for thread in threads:
        thread.start()
    print(
        f"traffic started: {args.workers} workers, amounts up to {args.amount_max}, "
        f"duration={'until Ctrl+C' if args.duration == 0 else f'{args.duration:.0f}s'}",
        flush=True,
    )

    report = threading.Thread(target=reporter, args=(stats, args.base_url, args.stats_every), daemon=True)
    report.start()

    started = time.monotonic()
    try:
        while args.duration == 0 or time.monotonic() - started < args.duration:
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\nstopping on Ctrl+C ...", flush=True)
    STOP.set()
    time.sleep(max(1.2, args.stats_every + 0.2))
    for thread in threads:
        thread.join(timeout=5)

    snap = stats.snapshot()
    ok = snap["new"] + snap["replayed"]
    print("", flush=True)
    print("=" * 78, flush=True)
    print(
        f"RESULT  ok={ok}  (new={snap['new']}, replayed={snap['replayed']})  "
        f"409={snap['rejected']}  FAILED={snap['failed']}  total_requests={snap['requests']}",
        flush=True,
    )
    print(f"latency  p50={snap['p50_ms']}ms  p95={snap['p95_ms']}ms  max={snap['max_ms']}ms", flush=True)
    print(f"serving node changes: {snap['node_changes'] or 'none'}", flush=True)
    print(f"client socket reconnects: {RECONNECTS}", flush=True)
    if snap["failures"]:
        print("first failures:", flush=True)
        for line in snap["failures"][:10]:
            print(f"  - {line}", flush=True)
    print("=" * 78, flush=True)

    if args.summary_file:
        os.makedirs(os.path.dirname(os.path.abspath(args.summary_file)), exist_ok=True)
        with open(args.summary_file, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "duration_s": round(time.monotonic() - started, 1),
                    "workers": args.workers,
                    "accounts": accounts,
                    "client_reconnects": RECONNECTS,
                    **snap,
                },
                handle,
                indent=2,
            )
        print(f"summary written to {args.summary_file}", flush=True)

    return 0 if snap["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
