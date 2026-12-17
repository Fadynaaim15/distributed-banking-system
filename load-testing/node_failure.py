#!/usr/bin/env python3
"""Member 5 - stop one machine of the cluster, then bring it back.

This is the script that drives the failure test while the traffic generator runs
in another terminal. It only uses the standard library.

    # what the cluster looks like right now (all three nodes, live or not)
    python load-testing/node_failure.py status

    # stop one machine (the app should keep working)
    python load-testing/node_failure.py stop roach1

    # bring it back and wait until it has rejoined the cluster
    python load-testing/node_failure.py start roach1 --wait-rejoin 180

    # or the whole sequence with pauses, which is what the video records
    python load-testing/node_failure.py drill --node roach1 --down-seconds 30

Which node to stop: the one the app is connected to, which is the one
`GET /cluster` reports in `serving_node`. With a multi-host connection string
libpq uses the first host that answers, so that is normally roach1. Stopping a
node the app is not using proves nothing, because the app never notices.

Commands are templates: `{node}` is replaced by the node name. They default to
`docker compose`, and can be replaced when the cluster runs some other way
(`--stop-cmd`, `--start-cmd`, `--status-cmd`).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_COMPOSE_DIR = REPO_ROOT / "infrastructure" / "docker"

DEFAULT_NODES = "roach1,roach2,roach3"
DEFAULT_STOP_CMD = "docker compose stop {node}"
DEFAULT_START_CMD = "docker compose start {node}"
# `cockroach node status --format=tsv` prints one row per node with a header:
#   id address sql_address build started_at updated_at locality is_available is_live
DEFAULT_STATUS_CMD = (
    "docker exec {admin} /cockroach/cockroach node status --insecure --format=tsv"
)


def run(cmd: str, cwd: pathlib.Path, quiet: bool = False) -> subprocess.CompletedProcess:
    if not quiet:
        print(f"$ {cmd}", flush=True)
    return subprocess.run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True)


def parse_status(output: str) -> list[dict]:
    """Turn `cockroach node status --format=tsv` into a list of dicts."""
    nodes = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("id\t") or line.startswith("NOTICE"):
            continue
        fields = line.split("\t")
        if len(fields) < 9 or not fields[0].isdigit():
            continue
        nodes.append(
            {
                "id": int(fields[0]),
                "address": fields[1],
                "is_available": fields[7].lower() == "true",
                "is_live": fields[8].lower() == "true",
            }
        )
    return nodes


def node_status(args, admin: str | None = None) -> list[dict]:
    """Read the cluster status through one node, falling back to the others.

    The node we ask can be the node that is down, so a failed attempt is not an
    error until every node has been tried.
    """
    candidates = [admin] if admin else args.nodes.split(",")
    last = None
    for candidate in [name.strip() for name in candidates if name and name.strip()]:
        cmd = args.status_cmd.format(node=candidate, admin=candidate)
        result = run(cmd, args.compose_dir, quiet=True)
        last = result
        if result.returncode == 0:
            parsed = parse_status(result.stdout)
            if parsed:
                return parsed
    raise SystemExit(
        "could not read the cluster status from any node:\n"
        f"{(last.stdout if last else '')}\n{(last.stderr if last else '')}"
    )


def show_status(args, admin: str | None = None) -> list[dict]:
    nodes = node_status(args, admin)
    live = sum(1 for node in nodes if node["is_live"])
    print(f"cluster: {live}/{len(nodes)} nodes live", flush=True)
    for node in nodes:
        state = "live" if node["is_live"] else "DOWN"
        if node["is_live"] and not node["is_available"]:
            state = "live but not available (starting up)"
        print(f"  node {node['id']}  {node['address']:<24} {state}", flush=True)
    return nodes


def app_cluster(app_url: str) -> str:
    """One line from the app itself: which node it uses, and the retry counters."""
    try:
        with urllib.request.urlopen(f"{app_url}/cluster", timeout=5) as response:
            body = json.loads(response.read())
        serving = body.get("serving_node", {}).get("node_id")
        cluster = body.get("cluster", {})
        retries = body.get("retries", {})
        return (
            f"app: serving node {serving}, cluster {cluster.get('live_nodes')}/"
            f"{cluster.get('total_nodes')} live, quorum {cluster.get('quorum')}, "
            f"failover retries {retries.get('failover')}"
        )
    except Exception as exc:  # noqa: BLE001 - the app may be busy or down
        return f"app: /cluster not readable ({type(exc).__name__})"


def admin_for(args, stopped: str) -> str:
    """Read status through a node that is not the one being stopped."""
    for name in args.nodes.split(","):
        if name.strip() and name.strip() != stopped:
            return name.strip()
    return args.nodes.split(",")[0]


def node_id_of(node_name: str) -> int | None:
    """roach2 -> 2. The node keeps its id across a restart, so this is how we
    recognise it once it is back."""
    digits = "".join(char for char in node_name if char.isdigit())
    return int(digits) if digits else None


def wait_rejoin(args, node_name: str, timeout: float) -> bool:
    admin = admin_for(args, node_name)
    wanted_id = node_id_of(node_name)
    started = time.monotonic()
    print(f"waiting for {node_name} to rejoin (through {admin}, up to {timeout:.0f}s) ...", flush=True)
    while time.monotonic() - started < timeout:
        try:
            nodes = node_status(args, admin)
        except SystemExit:
            time.sleep(2)
            continue
        live = sum(1 for node in nodes if node["is_live"])
        back = any(
            node["id"] == wanted_id and node["is_live"] and node["is_available"] for node in nodes
        )
        elapsed = time.monotonic() - started
        print(f"  t+{elapsed:4.0f}s  live={live}/{len(nodes)}  {app_cluster(args.app_url)}", flush=True)
        if back:
            print(f"{node_name} rejoined the cluster after {elapsed:.0f}s", flush=True)
            return True
        time.sleep(3)
    print(f"{node_name} did not rejoin within {timeout:.0f}s", flush=True)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="stop and restart one CockroachDB node")
    parser.add_argument("command", choices=["status", "stop", "start", "drill"])
    parser.add_argument("node", nargs="?", default="roach1", help="node name, e.g. roach1")
    parser.add_argument("--compose-dir", type=pathlib.Path, default=DEFAULT_COMPOSE_DIR)
    parser.add_argument("--nodes", default=DEFAULT_NODES, help="all node names, comma separated")
    parser.add_argument("--app-url", default="http://127.0.0.1:8000")
    parser.add_argument("--down-seconds", type=float, default=30.0, help="drill: how long the node stays down")
    parser.add_argument("--wait-rejoin", type=float, default=180.0, help="seconds to wait for the node to rejoin")
    parser.add_argument("--stop-cmd", default=DEFAULT_STOP_CMD)
    parser.add_argument("--start-cmd", default=DEFAULT_START_CMD)
    parser.add_argument("--status-cmd", default=DEFAULT_STATUS_CMD)
    args = parser.parse_args()

    if args.command == "status":
        show_status(args)
        print(app_cluster(args.app_url), flush=True)
        return 0

    if args.command == "stop":
        show_status(args, admin_for(args, args.node))
        print(f"stopping {args.node} ...", flush=True)
        result = run(args.stop_cmd.format(node=args.node), args.compose_dir)
        if result.returncode != 0:
            print(result.stdout + result.stderr, flush=True)
            return 1
        time.sleep(3)
        show_status(args, admin_for(args, args.node))
        print(app_cluster(args.app_url), flush=True)
        return 0

    if args.command == "start":
        print(f"starting {args.node} ...", flush=True)
        result = run(args.start_cmd.format(node=args.node), args.compose_dir)
        if result.returncode != 0:
            print(result.stdout + result.stderr, flush=True)
            return 1
        ok = wait_rejoin(args, args.node, args.wait_rejoin)
        show_status(args, admin_for(args, args.node))
        print(app_cluster(args.app_url), flush=True)
        return 0 if ok else 1

    # drill: the whole sequence, with the pauses the video needs
    print("=" * 78, flush=True)
    print(f"FAILURE TEST DRILL - stopping {args.node} for {args.down_seconds:.0f}s", flush=True)
    print("=" * 78, flush=True)
    show_status(args, admin_for(args, args.node))
    print(app_cluster(args.app_url), flush=True)

    print("", flush=True)
    print(f">>> stopping {args.node} now", flush=True)
    result = run(args.stop_cmd.format(node=args.node), args.compose_dir)
    if result.returncode != 0:
        print(result.stdout + result.stderr, flush=True)
        return 1

    started = time.monotonic()
    while time.monotonic() - started < args.down_seconds:
        time.sleep(min(5, max(1, args.down_seconds - (time.monotonic() - started))))
        elapsed = time.monotonic() - started
        try:
            nodes = node_status(args, admin_for(args, args.node))
            live = sum(1 for node in nodes if node["is_live"])
        except SystemExit:
            live = "?"
        print(f"  down {elapsed:4.0f}s  live={live}  {app_cluster(args.app_url)}", flush=True)

    print("", flush=True)
    print(f">>> starting {args.node} again", flush=True)
    result = run(args.start_cmd.format(node=args.node), args.compose_dir)
    if result.returncode != 0:
        print(result.stdout + result.stderr, flush=True)
        return 1
    ok = wait_rejoin(args, args.node, args.wait_rejoin)
    print("", flush=True)
    show_status(args, admin_for(args, args.node))
    print(app_cluster(args.app_url), flush=True)
    print("drill finished:", "node rejoined" if ok else "node did NOT rejoin", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
