# Distributed Banking System

## Project Overview

A Distributed Banking Transfer System built using CockroachDB v23.1 as part of the Distributed Database Systems course at Alexandria University.

The project focuses on distributed database design, reliable banking transactions, fault tolerance, and load testing.

## Technologies Used

- CockroachDB v23.1
- SQL
- Docker
- HAProxy
- Python
- psycopg3
- FastAPI
- Postman
- pytest
- Locust
- draw.io
- OBS
- Git
- GitHub

## Main Requirements

- Design the database schema and ERD.
- Run a distributed database cluster with three nodes.
- Implement banking operations.
- Handle failed transactions using retries and idempotency.
- Support connection failover.
- Perform failure and load testing.
- Verify database consistency.

## Running the Database Cluster

The database runs as a 3-node CockroachDB cluster behind HAProxy, all inside Docker. You only need Docker Desktop installed.

```bash
git clone https://github.com/Fadynaaim15/distributed-banking-system.git
cd distributed-banking-system/infrastructure/docker
docker compose up -d
docker compose logs db-init     # wait for "[init] done"
```

This starts the nodes `roach1`, `roach2`, `roach3`, puts HAProxy in front of them, and loads `database/schema.sql` and `database/seed.sql` (1,000 accounts) into the `bank` database.

Connect to the cluster through HAProxy:

```
postgresql://root@localhost:26257/bank?sslmode=disable
```

- DB Console: http://localhost:8080 (also 8081, 8082 for nodes 2 and 3)
- HAProxy stats: http://localhost:8404

To stop: `docker compose down` (add `-v` to also delete the data).

Full details, verification commands and troubleshooting are in [infrastructure/README.md](infrastructure/README.md).

## Team Workflow

The project is completed sequentially by six team members. Each member must push their completed work to GitHub and document their contribution before handing over to the next member.

## Deliverables

- Database Schema
- ERD
- GitHub Repository containing code and documentation
- Final PDF Report
