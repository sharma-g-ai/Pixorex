-- Creates the SeaStock database on a local PostgreSQL. Run once, from this folder, as the superuser:
--   psql -U postgres -h 127.0.0.1 -p 5432 -d postgres -f setup_local.sql
-- It asks for the superuser password, then for a new password for seastock_owner.
-- If seastock_owner already exists it stops before changing anything.
\set ON_ERROR_STOP on

create role seastock_owner login createrole;
\password seastock_owner
create database seastock owner seastock_owner;

\connect seastock
set role seastock_owner;
\i apply.sql
reset role;

\echo
\echo 'SeaStock database ready. Expect 16 tables and 18 audit partitions:'
select (select count(*) from pg_tables where schemaname = 'public' and tablename not like 'audit\_log\_%') as tables,
       (select count(*) from pg_tables where tablename like 'audit\_log\_%') as audit_partitions,
       (select tableowner from pg_tables where tablename = 'vessel') as owner;
