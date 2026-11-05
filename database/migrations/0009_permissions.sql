-- seastock_api is the portal API. seastock_tablet is the same API acting for one tablet: it runs
-- SET LOCAL ROLE seastock_tablet and SET LOCAL seastock.device_id for the request.

grant seastock_tablet to seastock_api;

-- Nothing is callable unless granted below. Check constraints need these two.
revoke execute on all functions in schema public from public;
grant execute on function is_valid_imo(text), has_text(text) to seastock_api, seastock_tablet;

grant execute on function
  import_customers(jsonb, uuid), import_vessels(jsonb, uuid), record_vessel_password_reset(uuid, uuid),
  issue_enrolment_code(uuid, uuid, text, interval), cancel_enrolment_code(uuid, uuid),
  check_enrolment_code(text), enrol_device(text, text, text, text, text, text, boolean, text, text),
  request_device_retirement(uuid, uuid), retire_device(uuid, uuid), revoke_device(uuid, text, uuid),
  match_unrecognised_scan(uuid, uuid, uuid), close_quarantined_event(uuid, text, text, uuid),
  record_portal_adjustment(uuid, uuid, integer, text, uuid, text)
  to seastock_api;

-- The API reads everything. It writes only these columns; status changes go through the functions.
grant select on all tables in schema public to seastock_api;
grant insert, update on customer, app_user, invite to seastock_api;
grant insert, update (name, status, receiving_mode, auth_subject, last_sign_in_at) on vessel to seastock_api;
grant insert (customer_id, imo_number) on vessel to seastock_api;
grant insert, update on article to seastock_api;
grant insert on audit_log to seastock_api;

-- A tablet reads its own rows and adds to them.
grant select on vessel, device, article, sync_session, quarantined_event, delivery_note, delivery_note_line,
  inventory_transaction, vessel_stock, unrecognised_scan to seastock_tablet;
grant insert on sync_session, quarantined_event, delivery_note, delivery_note_line, inventory_transaction,
  unrecognised_scan to seastock_tablet;
grant update (status, completed_at, events_received, events_applied, events_duplicate, events_quarantined,
  events_rejected, error_detail) on sync_session to seastock_tablet;

create function tablet_device_id() returns uuid language sql stable as $$
  select nullif(current_setting('seastock.device_id', true), '')::uuid
$$;

-- Only while the assignment is active, so a retired tablet reads nothing.
create function tablet_vessel_id() returns uuid language sql stable
security definer set search_path = public, pg_temp as $$
  select vessel_id from vessel_device_assignment
   where device_id = tablet_device_id() and unassigned_at is null
$$;
grant execute on function tablet_device_id(), tablet_vessel_id() to seastock_tablet, seastock_api;

do $$
declare
  t text;
begin
  -- Every table with vessel_id gets the same two rules.
  foreach t in array array['sync_session', 'quarantined_event', 'delivery_note', 'inventory_transaction',
                           'vessel_stock', 'unrecognised_scan'] loop
    execute format('alter table %I enable row level security', t);
    execute format('create policy api_reads on %I for select to seastock_api using (true)', t);
    execute format('create policy tablet_own on %I to seastock_tablet
                    using (vessel_id = tablet_vessel_id()) with check (vessel_id = tablet_vessel_id())', t);
  end loop;
end $$;

alter table vessel enable row level security;
create policy api_reads on vessel to seastock_api using (true) with check (true);
create policy tablet_own on vessel for select to seastock_tablet using (id = tablet_vessel_id());

alter table device enable row level security;
create policy api_reads on device for select to seastock_api using (true);
create policy tablet_own on device for select to seastock_tablet using (id = tablet_device_id());

alter table delivery_note_line enable row level security;
create policy api_reads on delivery_note_line for select to seastock_api using (true);
create policy tablet_own on delivery_note_line to seastock_tablet
  using (exists (select from delivery_note n where n.id = delivery_note_id and n.vessel_id = tablet_vessel_id()))
  with check (exists (select from delivery_note n where n.id = delivery_note_id and n.vessel_id = tablet_vessel_id()));
