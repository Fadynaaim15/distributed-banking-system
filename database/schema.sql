-- Distributed Banking Transfer System
-- Database: CockroachDB v23.1
-- This schema contains only the two application tables defined for the project.

CREATE TABLE IF NOT EXISTS accounts (
    account_id UUID NOT NULL DEFAULT gen_random_uuid(),
    owner_name STRING NOT NULL,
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

-- These indexes support transfer-history lookups for both the sender and receiver.
CREATE INDEX IF NOT EXISTS transfers_from_account_created_at_idx
    ON transfers (from_account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS transfers_to_account_created_at_idx
    ON transfers (to_account_id, created_at DESC);
