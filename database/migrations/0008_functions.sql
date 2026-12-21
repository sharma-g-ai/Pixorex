-- The actions Data Models v5 names, plus the portal and intake actions the contracts need. Each
-- one checks who is acting through the same helpers and writes its audit row through write_audit().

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

-- The vessel a tablet was enrolled to (set at enrolment, never changed).
create function vessel_of_device(p_device uuid) returns uuid language plpgsql stable
security definer set search_path = public, pg_temp as $$
declare
  found_vessel uuid;
begin
  select vessel_id into found_vessel from device where id = p_device;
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

-- Vessels: PPG Admin only, all-or-nothing, keyed on the clean IMO. A blank IMO, an IMO repeated in
-- the file, an IMO of another customer or an unknown customer refuses the whole file. A vessel
-- already on the list is left as it is, so a re-run adds only new vessels. Returns how many were added.
create function import_vessels(p_rows jsonb, p_by uuid) returns integer language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_ppg_admin(p_by);
  r record;
  target uuid;
  imo text;
  holder uuid;
  -- The first row whose clean IMO repeats an earlier row's, found in one pass (refused in its place below).
  repeated bigint := (select min(ordinality) from (
    select ordinality, row_number() over (partition by clean_imo(coalesce(value ->> 'imo_number', '')) order by ordinality) as nth
      from jsonb_array_elements(p_rows) with ordinality) x where nth > 1);
  added integer := 0;
begin
  for r in select value, ordinality from jsonb_array_elements(p_rows) with ordinality loop
    target := (select id from customer where customer_code = btrim(r.value ->> 'customer_code'));
    if target is null then
      perform refuse_import(r.ordinality, 'customer not found');
    end if;
    imo := clean_imo(coalesce(r.value ->> 'imo_number', ''));
    if imo = '' then
      perform refuse_import(r.ordinality, 'IMO number is blank');
    end if;
    if r.ordinality = repeated then
      perform refuse_import(r.ordinality, 'IMO number repeated in the file');
    end if;
    if coalesce(has_text(r.value ->> 'name'), false) is false then
      perform refuse_import(r.ordinality, 'name is blank');
    end if;
    holder := (select customer_id from vessel where imo_number = imo);
    if holder is not null and holder <> target then
      perform refuse_import(r.ordinality, 'IMO number belongs to another customer');
    end if;
    if holder is null then
      insert into vessel (customer_id, imo_number, name) values (target, imo, btrim(r.value ->> 'name'));
      added := added + 1;
    end if;
  end loop;
  perform write_audit('user', actor.id, null, null, 'customers_vessels', 'vessels_imported', null, null,
                      format('%s imported %s vessels (%s new).', actor.full_name, jsonb_array_length(p_rows), added));
  return added;
end $$;

-- Articles: PPG Admin only, all-or-nothing (SD-16). Rows carry PPG's columns: article,
-- description, volume, volume_unit. Gallons are converted to liters. misc = an article number
-- starting 600 or no volume. A number already on the list is left as it is. Returns how many were added.
create function import_articles(p_rows jsonb, p_by uuid) returns integer language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_ppg_admin(p_by);
  r record;
  num text;
  descr text;
  unit text;
  vol numeric;
  liters numeric;
  -- The first row whose article number repeats an earlier row's, found in one pass (refused in its place below).
  repeated bigint := (select min(ordinality) from (
    select ordinality, row_number() over (partition by btrim(coalesce(value ->> 'article', '')) order by ordinality) as nth
      from jsonb_array_elements(p_rows) with ordinality) x where nth > 1);
  added integer := 0;
begin
  for r in select value, ordinality from jsonb_array_elements(p_rows) with ordinality loop
    num := btrim(coalesce(r.value ->> 'article', ''));
    if num !~ '^[0-9]{5,8}$' then
      perform refuse_import(r.ordinality, 'article number must be 5 to 8 digits');
    end if;
    if r.ordinality = repeated then
      perform refuse_import(r.ordinality, 'article number repeated in the file');
    end if;
    descr := btrim(coalesce(r.value ->> 'description', ''));
    if descr = '' then
      perform refuse_import(r.ordinality, 'description is blank');
    end if;
    unit := btrim(coalesce(r.value ->> 'volume_unit', ''));
    if unit not in ('L', 'GLL', '') then
      perform refuse_import(r.ordinality, format('volume unit %s is not L or GLL', unit));
    end if;
    begin
      vol := nullif(btrim(coalesce(r.value ->> 'volume', '')), '')::numeric;
    exception when invalid_text_representation then
      perform refuse_import(r.ordinality, 'volume is not a number');
    end;
    if vol < 0 then
      perform refuse_import(r.ordinality, 'volume is below 0');
    end if;
    liters := case
      when vol is null or vol = 0 or unit = '' then null
      when unit = 'GLL' then vol * 3.785411784
      else vol end;
    if not exists (select from article where article_number = num) then
      insert into article (article_number, product_name, item_class, unit_volume_liters)
      values (num, descr, case when num like '600%' or liters is null then 'misc' else 'paint' end, liters);
      added := added + 1;
    end if;
  end loop;
  perform write_audit('user', actor.id, null, null, 'articles', 'articles_imported', null, null,
                      format('%s imported %s articles (%s new).', actor.full_name, jsonb_array_length(p_rows), added));
  return added;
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

-- Only the keyed hash reaches the database. Issuing a new code cancels the open one. A clash with
-- any stored code fails on enrolment_code_hash_unique, and the API draws again.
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
    from device d where d.vessel_id = p_code.vessel_id and d.status = 'active';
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

-- Repeats the checks under a lock. The same install confirming again gets its device back. The
-- tablet's public key is its only credential; no secret is issued.
create function enrol_device(p_code_hash text, p_install_id text, p_public_key text, p_platform text,
                             p_model text, p_model_supported boolean, p_os_version text,
                             p_app_version text) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  code device_enrolment_code;
  state text;
  new_device uuid;
begin
  select * into code from device_enrolment_code where code_hash = p_code_hash for update;
  if found then
    select d.id into new_device from device d where d.enrolment_code_id = code.id and d.install_id = p_install_id;
    if new_device is not null then
      return new_device;
    end if;
    perform from vessel where id = code.vessel_id for update;
  end if;
  state := enrolment_state(code);
  if state <> 'ok' then
    raise exception '%', state using errcode = 'P0001';
  end if;
  insert into device (vessel_id, enrolment_code_id, install_id, public_key, platform, model, model_supported,
                      os_version, app_version)
  values (code.vessel_id, code.id, p_install_id, p_public_key, p_platform, p_model, p_model_supported,
          p_os_version, p_app_version)
  returning id into new_device;
  update device_enrolment_code set status = 'used' where id = code.id;
  perform write_audit('device', null, new_device, code.vessel_id, 'devices', 'device_enrolled', 'device', new_device,
                      format('Tablet %s enrolled: %s.', (select tablet_code from device where id = new_device), p_model));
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

-- One click for a broken or lost tablet. It can no longer sync; anything still on it is not uploaded.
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

-- The server's delivery note intake (actor system). Stores the note in its clean forms, assigns it
-- to the active vessel with that IMO, or leaves it unassigned and flagged. The API runs the second
-- extraction pass before calling this. Returns the note's id.
create function receive_delivery_note(p_dn_number text, p_dn_date date, p_customer_reference text,
                                      p_imo_on_note text, p_vessel_name_on_note text, p_extracted jsonb,
                                      p_note_lines jsonb, p_document_key text, p_document_sha256 text,
                                      p_source text) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  number text := regexp_replace(upper(coalesce(p_dn_number, '')), '\s', '', 'g');
  imo text := nullif(clean_imo(coalesce(p_imo_on_note, '')), '');
  target uuid;
  note uuid;
begin
  if number = '' then
    raise exception 'dn_not_read' using errcode = 'P0001';
  end if;
  if exists (select from delivery_note where dn_number = number) then
    raise exception 'dn_number_in_use' using errcode = 'P0001';
  end if;
  if imo is not null then
    target := (select id from vessel where imo_number = imo and status = 'active');
  end if;
  insert into delivery_note (dn_number, dn_date, customer_reference, imo_on_note, vessel_name_on_note,
                             extracted_json, note_lines, document_key, document_sha256, vessel_id, assigned_at)
  values (number, p_dn_date, p_customer_reference, imo, p_vessel_name_on_note, p_extracted, p_note_lines,
          p_document_key, p_document_sha256, target, case when target is not null then now() end)
  returning id into note;
  perform write_audit('system', null, null, target, 'delivery_notes', 'dn_received', 'delivery_note', note,
                      format('Delivery note %s received.', number), jsonb_build_object('source', p_source));
  if target is null then
    perform write_audit('system', null, null, null, 'delivery_notes', 'dn_not_on_vessel_list', 'delivery_note', note,
                        format('Delivery note %s arrived with IMO %s, which is not on the active vessel list.',
                               number, coalesce(imo, '(not read)')),
                        jsonb_build_object('imo_on_note', imo));
  end if;
  return note;
end $$;

-- A PPG Admin assigns a flagged note, or moves a note, to an active vessel until it is checked in.
create function assign_delivery_note(p_note uuid, p_vessel uuid, p_by uuid) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_ppg_admin(p_by);
  number text;
begin
  perform from vessel where id = p_vessel and status = 'active';
  if not found then
    raise exception 'vessel_inactive' using errcode = 'P0001';
  end if;
  if exists (select from delivery_note_checkin where delivery_note_id = p_note) then
    raise exception 'note_checked_in' using errcode = 'P0001';
  end if;
  update delivery_note set vessel_id = p_vessel, assigned_by = actor.id, assigned_at = now()
   where id = p_note
  returning dn_number into strict number;
  perform write_audit('user', actor.id, null, p_vessel, 'delivery_notes', 'dn_assigned', 'delivery_note', p_note,
                      format('%s assigned delivery note %s.', actor.full_name, number));
end $$;

-- The same uuid for the same text, so a line's posting has a stable client ID.
create function stable_uuid(p_text text) returns uuid language sql immutable as $$
  select md5(p_text)::uuid
$$;

-- Saves a check-in, its tally lines and their stock postings in one transaction: all of it lands
-- or none. Returns {outcome, error_code, error_detail, transactions, unrecognised_scans}; outcome
-- is applied, duplicate or quarantined. A quarantined check-in posts nothing, and the caller holds
-- the event in quarantined_event with the code given.
create function record_checkin(p_session uuid, p_client_event_id uuid, p_delivery_note uuid,
                               p_started_at timestamptz, p_completed_at timestamptz, p_lines jsonb) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  s sync_session;
  note delivery_note;
  existing delivery_note_checkin;
  l jsonb;
  v_line integer;
  v_received integer;
  v_expected integer;
  seen integer[] := '{}';
  new_checkin uuid;
  v_article uuid;
  txns integer := 0;
  scans integer := 0;
begin
  select * into s from sync_session where id = p_session;
  if not found or s.status <> 'in_progress' then
    raise exception 'session_finished' using errcode = 'P0001';
  end if;
  select * into existing from delivery_note_checkin where delivery_note_id = p_delivery_note;
  if found then
    if existing.device_id = s.device_id then
      return jsonb_build_object('outcome', 'duplicate');
    end if;
    return jsonb_build_object('outcome', 'quarantined', 'error_code', 'checkin_exists');
  end if;
  select * into note from delivery_note where id = p_delivery_note;
  if not found or note.vessel_id is distinct from s.vessel_id then
    return jsonb_build_object('outcome', 'quarantined', 'error_code', 'dn_not_assigned_to_vessel');
  end if;
  if p_started_at is null or p_completed_at is null or p_completed_at < p_started_at
     or jsonb_typeof(p_lines) is distinct from 'array' then
    return jsonb_build_object('outcome', 'quarantined', 'error_code', 'invalid_payload');
  end if;

  -- Check every line before writing anything.
  for l in select value from jsonb_array_elements(p_lines) loop
    if jsonb_typeof(l) <> 'object' or jsonb_typeof(l -> 'line_no') is distinct from 'number'
       or jsonb_typeof(l -> 'received_qty') is distinct from 'number'
       or coalesce(has_text(l ->> 'article_number'), false) is false
       or (l ->> 'line_no') !~ '^[0-9]+$' or (l ->> 'received_qty') !~ '^-?[0-9]+$' then
      return jsonb_build_object('outcome', 'quarantined', 'error_code', 'invalid_payload');
    end if;
    v_line := (l ->> 'line_no')::integer;
    v_received := (l ->> 'received_qty')::integer;
    if v_line < 1 then
      return jsonb_build_object('outcome', 'quarantined', 'error_code', 'invalid_payload');
    end if;
    if v_line = any (seen) then
      return jsonb_build_object('outcome', 'quarantined', 'error_code', 'invalid_line_no',
                                'error_detail', jsonb_build_object('line_no', v_line));
    end if;
    seen := seen || v_line;
    v_expected := (select (n ->> 'qty_cans')::integer from jsonb_array_elements(note.note_lines) n
                  where (n ->> 'line_no')::integer = v_line limit 1);
    if v_received < 0 or (v_expected is null and v_received = 0) then
      return jsonb_build_object('outcome', 'quarantined', 'error_code', 'invalid_quantity',
                                'error_detail', jsonb_build_object('line_no', v_line));
    end if;
    if v_expected is distinct from v_received and coalesce(has_text(l ->> 'reason'), false) is false then
      return jsonb_build_object('outcome', 'quarantined', 'error_code', 'reason_required',
                                'error_detail', jsonb_build_object('line_no', v_line));
    end if;
  end loop;

  insert into delivery_note_checkin (delivery_note_id, vessel_id, device_id, sync_session_id, started_at, completed_at)
  values (note.id, s.vessel_id, s.device_id, s.id, p_started_at, p_completed_at)
  returning id into new_checkin;

  for l in select value from jsonb_array_elements(p_lines) loop
    v_line := (l ->> 'line_no')::integer;
    v_received := (l ->> 'received_qty')::integer;
    v_expected := (select (n ->> 'qty_cans')::integer from jsonb_array_elements(note.note_lines) n
                  where (n ->> 'line_no')::integer = v_line limit 1);
    v_article := (select id from article where article_number = btrim(l ->> 'article_number'));
    insert into delivery_note_checkin_line (checkin_id, line_no, article_id, note_qty, received_qty, reason, batch_number)
    values (new_checkin, v_line, v_article, v_expected, v_received, nullif(btrim(l ->> 'reason'), ''), l ->> 'batch_number');
    if v_received > 0 then
      if v_article is null then
        insert into unrecognised_scan (vessel_id, device_id, sync_session_id, client_scan_id, scan_kind, checkin_id,
          line_no, raw_article_number, raw_label_json, quantity_cans, batch_number, recorded_at)
        values (s.vessel_id, s.device_id, s.id, stable_uuid(p_client_event_id::text || ':' || v_line), 'receipt',
          new_checkin, v_line, btrim(l ->> 'article_number'),
          case when jsonb_typeof(l -> 'raw_label_json') = 'object' then l -> 'raw_label_json' else '{}' end,
          v_received, l ->> 'batch_number', p_completed_at);
        scans := scans + 1;
      else
        insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, sync_session_id, device_id,
          quantity_cans, client_txn_id, batch_number, checkin_id, checkin_line_no, recorded_at)
        values (s.vessel_id, v_article, 'receipt', 'checkin', 'device', s.id, s.device_id, v_received,
          stable_uuid(p_client_event_id::text || ':' || v_line), l ->> 'batch_number', new_checkin, v_line,
          p_completed_at);
        txns := txns + 1;
      end if;
    end if;
  end loop;

  perform write_audit('device', null, s.device_id, s.vessel_id, 'delivery_notes', 'dn_checked_in',
                      'delivery_note', note.id, format('Delivery note %s checked in.', note.dn_number));
  return jsonb_build_object('outcome', 'applied', 'transactions', txns, 'unrecognised_scans', scans);
end $$;

-- Posts a held item once, dated at the original scan. Active PPG Admin only.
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
    batch_number, checkin_id, checkin_line_no, unrecognised_scan_id, recorded_by, recorded_at)
  values (scan.vessel_id, p_article, scan.scan_kind, 'review_match', 'portal',
    case scan.scan_kind when 'consumption' then -scan.quantity_cans else scan.quantity_cans end,
    scan.client_batch_id, scan.batch_number, scan.checkin_id, scan.line_no, scan.id, actor.id, scan.recorded_at)
  returning id into posted;
  update unrecognised_scan
     set status = 'matched', matched_article_id = p_article, matched_by = actor.id, matched_at = now()
   where id = p_scan;
  perform write_audit('user', actor.id, null, scan.vessel_id, 'inventory', 'scan_matched', 'unrecognised_scan', p_scan,
                      format('%s matched scanned item %s.', actor.full_name, scan.raw_article_number));
  return posted;
end $$;

-- PPG Admins close held events (5 Nov screens). Closing posts nothing to stock.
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

-- A PPG Admin or the vessel's Customer Admin corrects stock from the portal. The Idempotency-Key
-- is kept as client_txn_id, so a retried request posts once.
create function record_portal_adjustment(p_vessel uuid, p_article uuid, p_cans integer, p_reason text, p_by uuid,
                                         p_key uuid, p_recorded_at timestamptz default now()) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  actor app_user := require_vessel_access(p_by, p_vessel);
  posted uuid := (select id from inventory_transaction where origin = 'portal' and client_txn_id = p_key);
begin
  if posted is not null then
    return posted;
  end if;
  insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, quantity_cans, reason,
    client_txn_id, recorded_by, recorded_at)
  values (p_vessel, p_article, 'adjustment', 'manual_adjustment', 'portal', p_cans, p_reason, p_key, actor.id, p_recorded_at)
  returning id into posted;
  perform write_audit('user', actor.id, null, p_vessel, 'inventory', 'stock_adjusted', 'inventory_transaction', posted,
                      format('%s adjusted stock by %s cans: %s', actor.full_name, p_cans, p_reason));
  return posted;
end $$;
