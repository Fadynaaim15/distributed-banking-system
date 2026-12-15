-- Local-development copy of schema.sql for plain PostgreSQL 14+.
-- The authoritative schema for the project is database/schema.sql on
-- CockroachDB v23.1. Only two things differ: CockroachDB's STRING becomes TEXT
-- (PostgreSQL has no STRING type), and gen_random_uuid() needs pgcrypto on
-- PostgreSQL versions older than 13.
-- Use this file only to run the app on a laptop without a CockroachDB cluster.

-- gen_random_uuid() is built into PostgreSQL 13+; older versions need pgcrypto.
-- The DO block keeps this file runnable on a server without pgcrypto installed.
DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS pgcrypto;
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'pgcrypto not available, continuing (gen_random_uuid is built in on PostgreSQL 13+)';
END
$$;

CREATE TABLE IF NOT EXISTS accounts (
    account_id UUID NOT NULL DEFAULT gen_random_uuid(),
    owner_name TEXT NOT NULL,
    balance DECIMAL(18, 2) NOT NULL DEFAULT 0.00,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT accounts_pkey PRIMARY KEY (account_id),
    CONSTRAINT accounts_balance_non_negative CHECK (balance >= 0)
);

CREATE TABLE IF NOT EXISTS transfers (
    transfer_id UUID NOT NULL DEFAULT gen_random_uuid(),
    idempotency_key UUID NOT NULL,
    from_account_id UUID NOT NULL,
    to_account_id UUID NOT NULL,
    amount DECIMAL(18, 2) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT transfers_pkey PRIMARY KEY (transfer_id),
    CONSTRAINT transfers_idempotency_key_unique UNIQUE (idempotency_key),
    CONSTRAINT transfers_amount_positive CHECK (amount > 0),
    CONSTRAINT transfers_different_accounts CHECK (from_account_id <> to_account_id),
    CONSTRAINT transfers_from_account_fkey
        FOREIGN KEY (from_account_id) REFERENCES accounts (account_id),
    CONSTRAINT transfers_to_account_fkey
        FOREIGN KEY (to_account_id) REFERENCES accounts (account_id)
);

CREATE INDEX IF NOT EXISTS transfers_from_account_created_at_idx
    ON transfers (from_account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS transfers_to_account_created_at_idx
    ON transfers (to_account_id, created_at DESC);
