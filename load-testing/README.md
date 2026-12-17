# Failure testing (Member 5)

The app must keep working when one of the three database machines goes down. Two
scripts do the work, and both only need the standard library.

| File | What it does |
|---|---|
| `continuous_transfers.py` | keeps POST /transfers running from several threads and prints a running success/failure count, the latency and the node the app is using |
| `node_failure.py` | stops one node, watches the app while it is down, starts it again and waits until it has rejoined the cluster |

## Before you start

The cluster and the app must be running, and **the app must talk to the three
nodes directly**, not through HAProxy. The whole point is the app's own
connection failover, so the connection string lists all three published ports:

```powershell
# Windows PowerShell, from the repository root
$env:DATABASE_URL = "postgresql://root@localhost:26258,localhost:26259,localhost:26260/bank?sslmode=disable"
uvicorn app.main:app
```

```bash
# Linux / macOS
export DATABASE_URL="postgresql://root@localhost:26258,localhost:26259,localhost:26260/bank?sslmode=disable"
uvicorn app.main:app
```

Ports `26258`, `26259`, `26260` are `roach1`, `roach2`, `roach3` as published by
`infrastructure/docker/docker-compose.yml`. `localhost:26257` is HAProxy: it
belongs to the other members' clients, and it hides the failover from this test.

## The test

Terminal 1 - traffic (leave it running):

```bash
python load-testing/continuous_transfers.py --duration 180
```

Terminal 2 - the failure, in one command:

```bash
python load-testing/node_failure.py drill --node roach1 --down-seconds 30
```

Or the three steps one at a time, which is what the runbook asks for:

```bash
python load-testing/node_failure.py status
python load-testing/node_failure.py stop roach1
python load-testing/node_failure.py start roach1 --wait-rejoin 180
```

Which node to stop: the one `GET /cluster` reports as `serving_node`. With a
multi-host connection string the driver uses the first host that answers, so
that is normally `roach1`. Stopping a node the app is not using proves nothing,
because the app never notices.

## What success looks like

- `continuous_transfers.py` never prints `FAIL` above 0, and `node=` changes
  from 1 to 2 (or 3) once, at the moment of the kill.
- `GET /cluster` shows `live_nodes` 2 of 3, `quorum: true`, and
  `retries.failover` above 0. Each failover retry is one pooled connection that
  was open on the machine that went down; the request it belonged to was re-run
  on another node and answered normally.
- After `start`, the node is live again within a few seconds and `live_nodes`
  returns to 3.

## Knobs in `app/db.py`

| Variable | Default | Meaning |
|---|---|---|
| `DB_TCP_CONNECT_TIMEOUT` | 5 | seconds libpq waits for one host before trying the next one in the list |
| `DB_FAILOVER_BUDGET` | 20 | how long a lost connection keeps being retried while the cluster can still serve |
| `DB_MAX_ATTEMPTS` | 5 | attempts for a transaction conflict (`40001`, `40P01`) |
| `DB_POOL_CHECK` | off | set to 1 to test every pooled connection before handing it out (costs one round trip per checkout) |
| `DB_POOL_TIMEOUT` | 10 | seconds a request waits for a free connection from the pool |
