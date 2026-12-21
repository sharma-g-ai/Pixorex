-- Builds the whole database in one transaction. Run from this folder:
--   psql -d seastock -f apply.sql
\set ON_ERROR_STOP on
begin;
\i migrations/0001_foundation.sql
\i migrations/0002_customers_vessels_users.sql
\i migrations/0003_tablets_sync.sql
\i migrations/0004_articles.sql
\i migrations/0005_delivery_notes.sql
\i migrations/0006_stock_ledger.sql
\i migrations/0007_audit.sql
\i migrations/0008_functions.sql
\i migrations/0009_permissions.sql
\i migrations/0010_api_support.sql
commit;
