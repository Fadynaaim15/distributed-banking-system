# Infrastructure – Running the CockroachDB Cluster

This folder runs the database side of the project on one laptop:

- 3 CockroachDB v23.1 nodes (`roach1`, `roach2`, `roach3`), each in its own Docker container.
- HAProxy in front of them. The app talks to HAProxy only, and HAProxy forwards each new connection to a node that is up.
- A one-shot `db-init` container that initializes the cluster and loads `database/schema.sql` and `database/seed.sql` into a database called `bank`.

```
                 localhost:26257
   app / Locust ─────────────────►  HAProxy  ──┬──►  roach1  (UI :8080)
                                    (stats     ├──►  roach2  (UI :8081)
                                     :8404)    └──►  roach3  (UI :8082)
```

The cluster uses the default replication factor (3), so with 3 nodes every range of the `accounts` and `transfers` tables has a copy on every node. If one node stops, the other two still form a majority (Raft quorum 2 of 3) and the database keeps accepting reads and writes.

## Requirements

- Docker Desktop (Windows / macOS) or Docker Engine + the compose plugin (Linux).
- Around 2 GB of free RAM for the three nodes.
- Free ports on the host: `26257`, `26258-26260`, `8080-8082`, `8404`.

## Files

| File | What it does |
|------|--------------|
| `docker/docker-compose.yml` | Defines the 3 nodes, HAProxy, the `db-init` job, the network and the data volumes |
| `docker/init-cluster.sh` | Runs `cockroach init`, creates the `bank` database, loads the schema and the sample data |
| `haproxy/haproxy.cfg` | Load balancer config (round robin + health checks on `/health?ready=1`) |

## Start the cluster

From the repository root:

```bash
cd infrastructure/docker
docker compose up -d
```

The first start pulls the images, so it can take a few minutes. Then check the init job:

```bash
docker compose logs db-init
```

It should end with something like:

```
[init] accounts table is empty, loading /sql/seed.sql
...
[init] done. Connect with: postgresql://root@localhost:26257/bank?sslmode=disable
```

`docker compose ps` should show `roach1`, `roach2`, `roach3` and `haproxy` as running. `db-init` exits after it finishes, which is expected.

## Connection details (for the app, tests and Locust)

| | Value |
|--|--|
| Connection string | `postgresql://root@localhost:26257/bank?sslmode=disable` |
| Host / port | `localhost` / `26257` (HAProxy) |
| Database | `bank` |
| User | `root` (no password, insecure mode) |

If the app itself later runs as a container on the `roachnet` network, use `haproxy:26257` instead of `localhost:26257`.

Ports `26258`, `26259` and `26260` connect to one specific node without HAProxy. They are only for debugging; the app should always go through `26257`.

## Check that everything works

Cluster status (all 3 nodes should be `is_available = true` and `is_live = true`):

```bash
docker exec -it roach1 ./cockroach node status --insecure
```

Open a SQL shell through HAProxy:

```bash
docker exec -it roach1 ./cockroach sql --insecure --host=haproxy:26257 --database=bank
```

Some useful queries inside the shell:

```sql
SELECT count(*) FROM accounts;          -- 1000
SELECT sum(balance) FROM accounts;      -- 10000000.00
SHOW TABLES;
SHOW RANGES FROM TABLE accounts;        -- replicas are spread on nodes 1, 2, 3
SELECT node_id, address FROM crdb_internal.gossip_nodes;
```

To see that HAProxy really spreads connections, run this a few times; the node id changes:

```bash
docker exec roach1 ./cockroach sql --insecure --host=haproxy:26257 -e "SELECT crdb_internal.node_id();"
```

Web pages:

- CockroachDB DB Console: http://localhost:8080 (node 1), http://localhost:8081 (node 2), http://localhost:8082 (node 3). Any of them shows the whole cluster.
- HAProxy stats: http://localhost:8404 – green rows are nodes HAProxy is sending traffic to.

## Quick failure check

This is only a sanity check; the full failure test is Member 5's part.

```bash
docker stop roach2
```

After a few seconds roach2 turns red on the HAProxy stats page and shows as dead/suspect in the DB Console. Queries through `localhost:26257` keep working because roach1 and roach3 still have a quorum. Bring it back with:

```bash
docker start roach2
```

The node rejoins the cluster and catches up on the data it missed.

## Stop / reset

Stop the containers but keep the data:

```bash
docker compose down
```

Stop and delete all data (next `up` starts from an empty cluster and reloads the seed):

```bash
docker compose down -v
```

Reload the schema/seed on a running cluster (the script skips the seed if `accounts` is not empty):

```bash
docker compose run --rm db-init
```

## Notes

- The cluster runs in `--insecure` mode (no TLS, no passwords). This is fine for a local course project, but not for a real deployment.
- Each node is limited to `--cache=256MiB --max-sql-memory=256MiB` so the three nodes fit on a normal laptop. Raise these values in `docker-compose.yml` if the load tests need more memory.
- The image version is pinned to `cockroachdb/cockroach:v23.1.30` (the project requires v23.1).
- `init-cluster.sh` must keep LF line endings, otherwise bash inside the container fails. `.gitattributes` at the repo root forces this.
