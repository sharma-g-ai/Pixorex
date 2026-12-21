-- What the API and the scheduled jobs need beyond the actions in 0008.

-- A retried portal adjustment must not post twice. Its Idempotency-Key is kept as client_txn_id.
create unique index txn_portal_client_id on inventory_transaction (client_txn_id)
  where origin = 'portal' and client_txn_id is not null;

-- Daily job (Data Models v5): delete codes that expired or were cancelled without being used, so
-- the table does not grow as ships rotate tablets. A used code stays, because its device points at
-- it. Returns how many were deleted. Run by the owner, not by the API.
create function cleanup_enrolment_codes() returns integer language sql as $$
  with gone as (
    delete from device_enrolment_code
     where status <> 'used'
       and (status = 'cancelled' or expires_at <= now())
    returning 1)
  select count(*)::integer from gone
$$;
revoke execute on function cleanup_enrolment_codes() from public;

-- The tablet sends its app version when it starts a sync; the API keeps device.app_version current
-- so the portal's tablet list shows what each tablet runs. Only that column, and only while active
-- (device_guard refuses any change to a retired or revoked tablet).
grant update (app_version) on device to seastock_api;
create policy api_updates_app_version on device for update to seastock_api using (true) with check (true);
