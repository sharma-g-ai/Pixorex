-- The actions V2 names, plus the portal actions the contracts need. Each one checks who is
-- acting through the same helpers and writes its audit row through write_audit().

create function require_user(p_by uuid) returns app_user language plpgsql stable
security definer set search_path = public, pg_temp as $$
declare
  actor app_user;
begin
  select * into actor from app_user where id = p_by and status = 'active';
  if not found then
    raise exception 'forbidden' using errcode = 'P0001';
  end if;
  return actor;
end $$;

create function require_ppg_admin(p_by uuid) returns app_user language plpgsql stable
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_user(p_by);
begin
  if actor.role <> 'ppg_admin' then
    raise exception 'forbidden' using errcode = 'P0001';
  end if;
  return actor;
end $$;

-- A PPG Admin, or a Customer Admin of the vessel's customer.
create function require_vessel_access(p_by uuid, p_vessel uuid) returns app_user language plpgsql stable
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_user(p_by);
begin
  if actor.role = 'customer_admin'
     and not exists (select from vessel where id = p_vessel and customer_id = actor.customer_id) then
    raise exception 'forbidden' using errcode = 'P0001';
  end if;
  return actor;
end $$;

-- The vessel a tablet was enrolled to, current or not.
create function vessel_of_device(p_device uuid) returns uuid language plpgsql stable
security definer set search_path = public, pg_temp as $$
declare
  found_vessel uuid;
begin
  select vessel_id into found_vessel from vessel_device_assignment where device_id = p_device;
  if not found then
    raise exception 'device_unknown' using errcode = 'P0001';
  end if;
  return found_vessel;
end $$;

-- Refuses a whole import and names the row.
create function refuse_import(p_row bigint, p_problem text) returns void language plpgsql as $$
begin
  raise exception 'import_refused' using errcode = 'P0001', detail = format('Row %s: %s', p_row, p_problem);
end $$;

-- Customers and vessels load all-or-nothing, and are safe to re-run.
create function import_customers(p_rows jsonb, p_by uuid) returns integer language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_ppg_admin(p_by);
  r record;
begin
  for r in select value, ordinality from jsonb_array_elements(p_rows) with ordinality loop
    if coalesce(has_text(r.value ->> 'customer_code'), false) is false then
      perform refuse_import(r.ordinality, 'customer ID is blank');
    end if;
    if coalesce(has_text(r.value ->> 'name'), false) is false then
      perform refuse_import(r.ordinality, 'name is blank');
    end if;
    insert into customer (customer_code, name)
    values (r.value ->> 'customer_code', r.value ->> 'name')
    on conflict (customer_code) do update set name = excluded.name;
  end loop;
  perform write_audit('user', actor.id, null, null, 'customers_vessels', 'customers_imported', null, null,
                      format('%s imported %s customers.', actor.full_name, jsonb_array_length(p_rows)));
  return jsonb_array_length(p_rows);
end $$;

create function import_vessels(p_rows jsonb, p_by uuid) returns integer language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_user(p_by);
  r record;
  target uuid;
  holder uuid;
begin
  for r in select value, ordinality from jsonb_array_elements(p_rows) with ordinality loop
    target := (select id from customer where customer_code = r.value ->> 'customer_code');
    if actor.role = 'customer_admin' then
      if r.value ? 'customer_code' and target is distinct from actor.customer_id then
        perform refuse_import(r.ordinality, 'customer is not your own');
      end if;
      target := actor.customer_id;
    elsif target is null then
      perform refuse_import(r.ordinality, 'customer not found');
    end if;
    if not is_valid_imo(r.value ->> 'imo_number') then
      perform refuse_import(r.ordinality, 'IMO number is not valid');
    end if;
    if coalesce(has_text(r.value ->> 'name'), false) is false then
      perform refuse_import(r.ordinality, 'name is blank');
    end if;
    holder := (select customer_id from vessel where imo_number = r.value ->> 'imo_number');
    if holder <> target then
      perform refuse_import(r.ordinality, 'IMO number belongs to another customer');
    end if;
    insert into vessel (customer_id, imo_number, name)
    values (target, r.value ->> 'imo_number', r.value ->> 'name')
    on conflict (imo_number) do update set name = excluded.name;
  end loop;
  perform write_audit('user', actor.id, null, null, 'customers_vessels', 'vessels_imported', null, null,
                      format('%s imported %s vessels.', actor.full_name, jsonb_array_length(p_rows)));
  return jsonb_array_length(p_rows);
end $$;

create function record_vessel_password_reset(p_vessel uuid, p_by uuid) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_vessel_access(p_by, p_vessel);
begin
  update vessel set password_changed_at = now() where id = p_vessel;
  perform write_audit('user', actor.id, null, p_vessel, 'customers_vessels', 'vessel_password_reset', 'vessel',
                      p_vessel, format('%s reset the vessel password.', actor.full_name));
end $$;

-- Only the hash reaches the database. Issuing a new code cancels the open one.
create function issue_enrolment_code(p_vessel uuid, p_by uuid, p_code_hash text,
                                     p_valid_for interval default interval '72 hours') returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_vessel_access(p_by, p_vessel);
  code_id uuid;
begin
  perform from vessel where id = p_vessel and status = 'active' for update;
  if not found then
    raise exception 'vessel_inactive' using errcode = 'P0001';
  end if;
  update device_enrolment_code set status = 'cancelled', cancelled_at = now()
   where vessel_id = p_vessel and status = 'issued';
  insert into device_enrolment_code (vessel_id, code_hash, issued_by, expires_at)
  values (p_vessel, p_code_hash, actor.id, now() + p_valid_for)
  returning id into code_id;
  perform write_audit('user', actor.id, null, p_vessel, 'devices', 'enrolment_code_issued', 'device_enrolment_code',
                      code_id, format('%s issued an enrolment code.', actor.full_name));
  return code_id;
end $$;

create function cancel_enrolment_code(p_code uuid, p_by uuid) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  target uuid := (select vessel_id from device_enrolment_code where id = p_code);
  actor app_user := require_vessel_access(p_by, target);
begin
  update device_enrolment_code set status = 'cancelled', cancelled_at = now() where id = p_code;
  perform write_audit('user', actor.id, null, target, 'devices', 'enrolment_code_cancelled', 'device_enrolment_code',
                      p_code, format('%s cancelled an enrolment code.', actor.full_name));
end $$;

-- The one definition of whether a code can enrol a tablet now.
create function enrolment_state(p_code device_enrolment_code) returns text language plpgsql stable
security definer set search_path = public, pg_temp as $$
declare
  retiring timestamptz;
  has_active boolean;
begin
  if p_code.id is null then
    return 'code_unknown';
  elsif p_code.status = 'used' then
    return 'code_used';
  elsif p_code.status = 'cancelled' then
    return 'code_cancelled';
  elsif now() >= p_code.expires_at then
    return 'code_expired';
  elsif not exists (select from vessel where id = p_code.vessel_id and status = 'active') then
    return 'vessel_inactive';
  end if;
  select true, d.retire_requested_at into has_active, retiring
    from vessel_device_assignment a join device d on d.id = a.device_id
   where a.vessel_id = p_code.vessel_id and a.unassigned_at is null;
  if has_active then
    return case when retiring is null then 'vessel_has_active_tablet' else 'vessel_tablet_retiring' end;
  end if;
  return 'ok';
end $$;

create function check_enrolment_code(p_code_hash text)
returns table (result text, vessel_id uuid, vessel_name text, imo_number text, customer_name text)
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  code device_enrolment_code;
begin
  select * into code from device_enrolment_code c where c.code_hash = p_code_hash;
  result := enrolment_state(code);
  if result = 'ok' then
    select v.id, v.name, v.imo_number, c.name into vessel_id, vessel_name, imo_number, customer_name
      from vessel v join customer c on c.id = v.customer_id where v.id = code.vessel_id;
  end if;
  return next;
end $$;

-- Repeats the checks under a lock. The same tablet confirming again gets its device back.
create function enrol_device(p_code_hash text, p_install_id text, p_public_key text, p_credential_hash text,
                             p_platform text, p_model text, p_model_supported boolean, p_os_version text,
                             p_app_version text) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  code device_enrolment_code;
  state text;
  new_device uuid;
begin
  select * into code from device_enrolment_code where code_hash = p_code_hash for update;
  if found then
    select d.id into new_device from device d where d.id = code.used_by_device_id and d.install_id = p_install_id;
    if new_device is not null then
      return new_device;
    end if;
    perform from vessel where id = code.vessel_id for update;
  end if;
  state := enrolment_state(code);
  if state <> 'ok' then
    raise exception '%', state using errcode = 'P0001';
  end if;
  insert into device (install_id, public_key, credential_hash, platform, model, model_supported, os_version, app_version)
  values (p_install_id, p_public_key, p_credential_hash, p_platform, p_model, p_model_supported, p_os_version, p_app_version)
  returning id into new_device;
  update device_enrolment_code set status = 'used', used_at = now(), used_by_device_id = new_device where id = code.id;
  insert into vessel_device_assignment (vessel_id, device_id, enrolment_code_id)
  values (code.vessel_id, new_device, code.id);
  perform write_audit('device', null, new_device, code.vessel_id, 'devices', 'device_enrolled', 'device', new_device,
                      format('Tablet enrolled: %s.', p_model));
  return new_device;
end $$;

-- A working tablet stays active, uploads at its next sync, and that sync retires it.
create function request_device_retirement(p_device uuid, p_by uuid) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  target uuid := vessel_of_device(p_device);
  actor app_user := require_vessel_access(p_by, target);
begin
  update device set retire_requested_at = now() where id = p_device;
  perform write_audit('user', actor.id, null, target, 'devices', 'device_retirement_requested', 'device', p_device,
                      format('%s prepared the tablet to retire.', actor.full_name));
end $$;

-- One click for a broken or lost tablet. Anything still on it is not uploaded.
create function retire_device(p_device uuid, p_by uuid) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  target uuid := vessel_of_device(p_device);
  actor app_user := require_vessel_access(p_by, target);
begin
  perform fail_open_sync(p_device, 'device_retired');
  update device set status = 'retired', retired_at = now() where id = p_device;
  perform write_audit('user', actor.id, null, target, 'devices', 'device_retired', 'device', p_device,
                      format('%s retired the tablet.', actor.full_name));
end $$;

create function revoke_device(p_device uuid, p_reason text, p_by uuid) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  target uuid := vessel_of_device(p_device);
  actor app_user := require_vessel_access(p_by, target);
begin
  perform fail_open_sync(p_device, 'device_revoked');
  update device set status = 'revoked', revoked_at = now(), revoke_reason = p_reason where id = p_device;
  perform write_audit('user', actor.id, null, target, 'devices', 'device_revoked', 'device', p_device,
                      format('%s revoked the tablet: %s', actor.full_name, p_reason));
end $$;

-- Posts a held item once, dated at the original scan. PPG Admin only.
create function match_unrecognised_scan(p_scan uuid, p_article uuid, p_by uuid) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_ppg_admin(p_by);
  scan unrecognised_scan;
  posted uuid;
begin
  select * into strict scan from unrecognised_scan where id = p_scan for update;
  if scan.status <> 'open' then
    raise exception 'scan_final' using errcode = 'P0001';
  end if;
  insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, quantity_cans, client_batch_id,
    batch_number, delivery_note_line_id, unrecognised_scan_id, recorded_by, recorded_at)
  values (scan.vessel_id, p_article, scan.scan_kind, 'review_match', 'portal',
    case scan.scan_kind when 'consumption' then -scan.quantity_cans else scan.quantity_cans end,
    scan.client_batch_id, scan.batch_number, scan.delivery_note_line_id, scan.id, actor.id, scan.recorded_at)
  returning id into posted;
  update unrecognised_scan
     set status = 'matched', matched_article_id = p_article, matched_by = actor.id, matched_at = now()
   where id = p_scan;
  perform write_audit('user', actor.id, null, scan.vessel_id, 'inventory', 'scan_matched', 'unrecognised_scan', p_scan,
                      format('%s matched scanned item %s.', actor.full_name, scan.raw_article_number));
  return posted;
end $$;

-- Who may close a held event is open (SD-3); the contract says PPG Admin.
create function close_quarantined_event(p_event uuid, p_status text, p_note text, p_by uuid) returns void
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_ppg_admin(p_by);
  target uuid;
begin
  update quarantined_event
     set status = p_status, resolved_by = actor.id, resolved_at = now(), resolution_note = p_note
   where id = p_event
  returning vessel_id into strict target;
  perform write_audit('user', actor.id, null, target, 'sync', 'held_event_closed', 'quarantined_event', p_event,
                      format('%s closed a held event as %s.', actor.full_name, p_status));
end $$;

-- Who may adjust is open (SD-2); V2's schema lets a PPG Admin or the vessel's Customer Admin.
create function record_portal_adjustment(p_vessel uuid, p_article uuid, p_cans integer, p_reason text, p_by uuid,
                                         p_batch_number text default null) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_vessel_access(p_by, p_vessel);
  posted uuid;
begin
  insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, quantity_cans, batch_number,
    reason, recorded_by, recorded_at)
  values (p_vessel, p_article, 'adjustment', 'manual_adjustment', 'portal', p_cans, p_batch_number, p_reason, actor.id, now())
  returning id into posted;
  perform write_audit('user', actor.id, null, p_vessel, 'inventory', 'stock_adjusted', 'inventory_transaction', posted,
                      format('%s adjusted stock by %s cans: %s', actor.full_name, p_cans, p_reason));
  return posted;
end $$;
