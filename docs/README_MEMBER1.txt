DISTRIBUTED BANKING TRANSFER SYSTEM - MEMBER 1 DELIVERABLES

Files:
- database/schema.sql : CockroachDB v23.1 schema for accounts and transfers.
- database/seed.sql   : Inserts 1,000 sample accounts with an initial balance of 10,000.00 each.
- docs/ERD.drawio     : Editable diagrams.net ERD source.
- docs/ERD.png        : PNG preview of the ERD.
- docs/ERD.svg        : Vector version of the ERD.

Suggested execution order:
1. Create/use the project database in CockroachDB.
2. Run database/schema.sql.
3. Run database/seed.sql once on an empty accounts table.

Design notes:
- The ERD and schema describe only the Simple Banking Transfer System application.
- transfers.from_account_id and transfers.to_account_id both reference accounts.account_id.
- The indexes support transfer-history lookups for sent and received transfers.
- A unique idempotency_key is one part of duplicate-request protection. The application must safely handle repeated keys and perform balance changes plus transfer insertion in one database transaction.
- The seed file is intended to run once on an empty accounts table. Running it again creates another 1,000 accounts.
