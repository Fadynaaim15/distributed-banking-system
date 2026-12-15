#!/bin/bash
# Initializes the 3-node cluster (only the first time) and loads the
# schema + sample data from Member 1's files.
#
# Safe to run again: "cockroach init" is skipped if the cluster is already
# initialized, schema.sql uses IF NOT EXISTS, and seed.sql only runs when
# the accounts table is empty.

INIT_HOST="${INIT_HOST:-roach1:26257}"
SQL_HOST="${SQL_HOST:-haproxy:26257}"
DB_NAME="${DB_NAME:-bank}"

CRDB="/cockroach/cockroach"

# 1) cockroach init -------------------------------------------------------
echo "[init] initializing cluster through $INIT_HOST ..."
initialized=0
for attempt in {1..30}; do
    out="$($CRDB init --insecure --host="$INIT_HOST" 2>&1)"
    if [[ $? -eq 0 ]]; then
        echo "[init] $out"
        initialized=1
        break
    fi
    if [[ "$out" == *"already been initialized"* ]]; then
        echo "[init] cluster was already initialized, skipping"
        initialized=1
        break
    fi
    echo "[init] node not ready yet (attempt $attempt/30), retrying in 2s"
    sleep 2
done

if [[ $initialized -ne 1 ]]; then
    echo "[init] could not initialize the cluster, giving up"
    exit 1
fi

# 2) wait until SQL works through HAProxy ---------------------------------
# HAProxy only marks a node as UP after /health?ready=1 succeeds, so this
# also confirms the load balancer is routing correctly.
echo "[init] waiting for SQL through $SQL_HOST ..."
for attempt in {1..30}; do
    if $CRDB sql --insecure --host="$SQL_HOST" -e "SELECT 1;" > /dev/null 2>&1; then
        echo "[init] SQL is reachable through HAProxy"
        break
    fi
    if [[ $attempt -eq 30 ]]; then
        echo "[init] SQL never became reachable through HAProxy"
        exit 1
    fi
    sleep 2
done

run_sql() {
    $CRDB sql --insecure --host="$SQL_HOST" "$@"
}

# 3) database + schema ----------------------------------------------------
echo "[init] creating database '$DB_NAME' (if missing)"
run_sql -e "CREATE DATABASE IF NOT EXISTS $DB_NAME;" || exit 1

echo "[init] loading /sql/schema.sql"
run_sql --database="$DB_NAME" --file=/sql/schema.sql || exit 1

# 4) sample data (only on an empty table) ---------------------------------
count="$(run_sql --database="$DB_NAME" --format=tsv -e "SELECT count(*) FROM accounts;" 2>/dev/null)"
count="${count##*$'\n'}"   # last line = the number

if [[ "$count" == "0" ]]; then
    echo "[init] accounts table is empty, loading /sql/seed.sql"
    run_sql --database="$DB_NAME" --file=/sql/seed.sql || exit 1
else
    echo "[init] accounts table already has $count rows, skipping seed.sql"
fi

echo "[init] done. Connect with: postgresql://root@localhost:26257/$DB_NAME?sslmode=disable"
