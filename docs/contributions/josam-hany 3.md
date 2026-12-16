# Josam Tawadros – Member 3 Contribution

As Member 3, I implemented the banking application that sits on top of the database designed by Member 1. The app is written in Python and talks to CockroachDB with psycopg3 through the PostgreSQL wire protocol, exposing four operations with FastAPI: open account, check balance, transfer, and transfer history.

The transfer operation runs as a single database transaction: it inserts the row in `transfers`, debits the sender and credits the receiver together, so a failure at any point leaves the balances untouched. Both accounts are locked with `SELECT ... FOR UPDATE` in a fixed order (`ORDER BY account_id`) to prevent deadlocks between transfers running in opposite directions.

For reliability I added three things the project requires. Idempotency is enforced by the `idempotency_key` unique constraint in the schema: repeating a request returns the original transfer instead of moving money twice. Transactions are retried with exponential backoff on the CockroachDB retryable errors (`40001` serialization failure, `40P01` deadlock) and on lost connections. Connection failover uses a multi-host connection string, so the driver moves to the next node when one is down, and the app keeps serving `/health` with a 503 while the database is unavailable and recovers on its own when it returns.

I also wrote a Postman collection with one request per operation (plus an idempotency replay and the error cases) so each operation can be tested by hand, a README explaining how to run the app and why psycopg3 and FastAPI are used this way, and a PostgreSQL copy of the schema for local development without a cluster. The database schema, ERD and seed data from Member 1 are unchanged.
