-- Sample data for the Distributed Banking Transfer System.
-- Run this file once after schema.sql on an empty accounts table.
-- It creates 1,000 accounts, each with an initial balance of 10,000.00.

INSERT INTO accounts (owner_name, balance)
SELECT
    CONCAT('Customer ', CAST(account_number AS STRING)),
    CAST(10000.00 AS DECIMAL(18, 2))
FROM generate_series(1, 1000) AS g(account_number);

-- Optional verification queries:
-- Expected account count (on an initially empty table): 1000
SELECT COUNT(*) AS account_count FROM accounts;

-- Expected total initial balance (on an initially empty table): 10000000.00
SELECT SUM(balance) AS total_initial_balance FROM accounts;
