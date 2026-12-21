-- Exercises Data Models v5's rules against an empty database built by apply.sql. Run as the owner,
-- on a throwaway database only: it leaves test rows and tables behind.
\set ON_ERROR_STOP on
set client_min_messages = warning;

create table t_result (label text, passed boolean, note text);
create table t_var (k text primary key, id uuid);
grant all on t_result, t_var to public;

create function ok(label text, cond boolean) returns void language sql as $$
  insert into t_result values (label, coalesce(cond, false), null)
$$;
create function var(key text) returns uuid language sql stable as $$ select id from t_var where k = key $$;
create function keep(key text, value uuid) returns void language sql as $$ insert into t_var values (key, value) $$;
create procedure refused(label text, stmt text, expected text) language plpgsql as $$
begin
  execute stmt;
  insert into t_result values (label, false, 'was allowed');
exception when others then
  insert into t_result values (label, sqlerrm || ' ' || coalesce(sqlstate, '') like '%' || expected || '%', sqlerrm);
end $$;

-- Seeds
insert into customer (id, customer_code, name, region) values
  ('00000000-0000-0000-0000-000000000c01', 'C-1001', 'Alpha Shipping', 'EMEA'),
  ('00000000-0000-0000-0000-000000000c02', 'C-1002', 'Beta Lines', 'APAC');
insert into vessel (id, customer_id, imo_number, name) values
  ('00000000-0000-0000-0000-000000000a01', '00000000-0000-0000-0000-000000000c01', '9074729', 'MV Alpha One'),
  ('00000000-0000-0000-0000-000000000a02', '00000000-0000-0000-0000-000000000c02', '9176187', 'MV Beta One');
insert into app_user (id, role, customer_id, email, full_name, status) values
  ('00000000-0000-0000-0000-00000000f001', 'ppg_admin', null, 'dana@ppg.example', 'Dana', 'active'),
  ('00000000-0000-0000-0000-00000000f002', 'customer_admin', '00000000-0000-0000-0000-000000000c01', 'ingrid@alpha.example', 'Ingrid', 'active'),
  ('00000000-0000-0000-0000-00000000f003', 'customer_admin', '00000000-0000-0000-0000-000000000c02', 'bo@beta.example', 'Bo', 'active'),
  ('00000000-0000-0000-0000-00000000f004', 'ppg_admin', null, 'off@ppg.example', 'Off', 'disabled');
insert into article (id, article_number, product_name, shade, component_type, unit_volume_liters) values
  ('00000000-0000-0000-0000-00000000b001', '179061', 'SIGMACOVER 350', 'Grey 5177', 'base', 20),
  ('00000000-0000-0000-0000-00000000b002', '184520', 'SIGMA THINNER', null, 'thinner', 5);
insert into article (id, article_number, product_name, item_class) values
  ('00000000-0000-0000-0000-00000000b003', '60026274', 'bearing', 'misc');

-- Short names
create function a1() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-000000000a01'::uuid $$;
create function a2() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-000000000a02'::uuid $$;
create function ppg() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000f001'::uuid $$;
create function alpha() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000f002'::uuid $$;
create function beta() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000f003'::uuid $$;
create function sigma() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000b001'::uuid $$;
create function thinner() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000b002'::uuid $$;
create function bearing() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000b003'::uuid $$;
create function enrol(hash text, install text) returns uuid language sql as $$
  select enrol_device(hash, install, 'key-' || install, 'android', 'Tab Active5', true, '14', '1.0.3')
$$;
create function begin_sync(device uuid, vessel uuid, client uuid default gen_random_uuid()) returns uuid language sql as $$
  insert into sync_session (device_id, vessel_id, client_sync_id) values (device, vessel, client);
  select id from sync_session where device_id = device and client_sync_id = client;
$$;
create function finish_sync(session uuid) returns void language sql as $$
  update sync_session set status = 'succeeded', completed_at = now() where id = session
$$;
create function intake(number text, imo text, lines jsonb default '[{"line_no":1,"article_number":"179061","qty_cans":10},{"line_no":2,"article_number":"184520","qty_cans":5}]') returns uuid language sql as $$
  select receive_delivery_note(number, '2026-11-06', 'PO 1', imo, 'MV X', '{}', lines,
                               'dn/' || number || '.pdf', repeat('a', 64), 'erp_upload')
$$;
create function checkin(session uuid, note uuid, lines jsonb, client uuid default gen_random_uuid()) returns jsonb language sql as $$
  select record_checkin(session, client, note, now() - interval '1 hour', now(), lines)
$$;
create function stock(vessel uuid, article uuid) returns integer language sql stable as $$
  select cans from vessel_stock where vessel_id = vessel and article_id = article
$$;

-- Model shape
select ok('16 tables, audit partitions apart', (select count(*) from pg_tables where schemaname = 'public'
  and tablename not like 't\_%' and tablename not like 'audit\_log\_%') = 16);
select ok('no vessel_device_assignment table', to_regclass('vessel_device_assignment') is null);
select ok('18 audit partitions', (select count(*) from pg_tables where tablename like 'audit\_log\_%') = 18);
select ok('partitions safe to re-run', ensure_audit_log_partitions() = 0);
select ok('no external_subject on app_user', not exists (select from information_schema.columns where table_name = 'app_user' and column_name = 'external_subject'));
select ok('no credential_hash on device', not exists (select from information_schema.columns where table_name = 'device' and column_name = 'credential_hash'));
select ok('no receiving_mode on vessel', not exists (select from information_schema.columns where table_name = 'vessel' and column_name = 'receiving_mode'));

-- IMO clean form (v5)
select ok('IMO prefix and spaces removed', clean_imo('IMO 9074729') = '9074729');
select ok('upper case, punctuation removed', clean_imo('imo-90747a9.') = '90747A9');
select ok('no check-digit rule', clean_imo('9074728') = '9074728');

-- Domain 1
call refused('IMO stored only in clean form', $q$insert into vessel (customer_id, imo_number, name) values ('00000000-0000-0000-0000-000000000c01', 'IMO 1234567', 'X')$q$, 'vessel_imo_clean');
call refused('blank IMO refused', $q$insert into vessel (customer_id, imo_number, name) values ('00000000-0000-0000-0000-000000000c01', '', 'X')$q$, 'vessel_imo_not_blank');
call refused('missing IMO refused', $q$insert into vessel (customer_id, name) values ('00000000-0000-0000-0000-000000000c01', 'X')$q$, 'not-null');
call refused('IMO unique', $q$insert into vessel (customer_id, imo_number, name) values ('00000000-0000-0000-0000-000000000c02', '9074729', 'X')$q$, 'unique');
call refused('vessel customer cannot change', $q$update vessel set customer_id = '00000000-0000-0000-0000-000000000c02' where id = a1()$q$, 'vessel_customer_fixed');
call refused('customer needs a region', $q$insert into customer (customer_code, name) values ('C-9', 'X')$q$, 'not-null');
call refused('region must be EMEA, APAC or USCA', $q$insert into customer (customer_code, name, region) values ('C-9', 'X', 'LATAM')$q$, 'check');
call refused('PPG Admin has no customer', $q$insert into app_user (role, customer_id, email, full_name) values ('ppg_admin', '00000000-0000-0000-0000-000000000c01', 'x@y.example', 'X')$q$, 'app_user_role_customer');
call refused('Customer Admin needs a customer', $q$insert into app_user (role, email, full_name) values ('customer_admin', 'x@y.example', 'X')$q$, 'app_user_role_customer');
call refused('email is lower case', $q$insert into app_user (role, email, full_name) values ('ppg_admin', 'X@y.example', 'X')$q$, 'check');
call refused('a third role refused', $q$insert into app_user (role, email, full_name) values ('vessel_admin', 'x@y.example', 'X')$q$, 'check');
insert into invite (user_id, token_hash, expires_at, created_by) values (alpha(), 'tok1', now() + interval '7 days', ppg());
call refused('one pending invite per user', $q$insert into invite (user_id, token_hash, expires_at, created_by) values (alpha(), 'tok2', now() + interval '7 days', ppg())$q$, 'invite_one_pending');

-- Vessel import (PPG Admin only, all-or-nothing, existing vessels left as they are)
call refused('vessel import needs a PPG Admin', $q$select import_vessels('[{"customer_code":"C-1001","imo_number":"9321483","name":"X"}]', alpha())$q$, 'forbidden');
call refused('blank IMO refuses the file', $q$select import_vessels('[{"customer_code":"C-1001","imo_number":"9321483","name":"X"},{"customer_code":"C-1001","imo_number":" ","name":"Y"}]', ppg())$q$, 'import_refused');
select ok('nothing loaded from a refused file', not exists (select from vessel where imo_number = '9321483'));
call refused('IMO repeated in the file refused', $q$select import_vessels('[{"customer_code":"C-1001","imo_number":"9321483","name":"X"},{"customer_code":"C-1001","imo_number":"IMO 9321483","name":"Y"}]', ppg())$q$, 'import_refused');
call refused('IMO of another customer refused', $q$select import_vessels('[{"customer_code":"C-1002","imo_number":"9074729","name":"X"}]', ppg())$q$, 'import_refused');
call refused('unknown customer refused', $q$select import_vessels('[{"customer_code":"C-404","imo_number":"9321483","name":"X"}]', ppg())$q$, 'import_refused');
select ok('import adds only the new vessel', import_vessels('[{"customer_code":"C-1001","imo_number":"IMO 9321483","name":"MV Own"},{"customer_code":"C-1001","imo_number":"9074729","name":"Renamed"}]', ppg()) = 1);
select ok('imported IMO stored clean', exists (select from vessel where imo_number = '9321483'));
select ok('existing vessel left as it is', (select name from vessel where id = a1()) = 'MV Alpha One');
select ok('re-run adds nothing', import_vessels('[{"customer_code":"C-1001","imo_number":"9321483","name":"MV Own 2"}]', ppg()) = 0);

-- Enrolment
select ok('unknown code', (select result from check_enrolment_code('nope')) = 'code_unknown');
call refused('other customer cannot issue a code', $q$select issue_enrolment_code(a1(), beta(), 'h0')$q$, 'forbidden');
call refused('disabled admin cannot act', $q$select issue_enrolment_code(a1(), '00000000-0000-0000-0000-00000000f004', 'h0')$q$, 'forbidden');
select keep('code1', issue_enrolment_code(a1(), alpha(), 'h1'));
select ok('code lasts 72 hours', (select expires_at - issued_at from device_enrolment_code where id = var('code1')) between interval '71 hours' and interval '73 hours');
select keep('code2', issue_enrolment_code(a1(), ppg(), 'h2'));
select ok('new code cancels the open one', (select result from check_enrolment_code('h1')) = 'code_cancelled');
call refused('code hash unique across the whole table, whatever the status', $q$select issue_enrolment_code(a2(), beta(), 'h1')$q$, 'enrolment_code_hash_unique');
select ok('valid code names the vessel', (select vessel_name from check_enrolment_code('h2')) = 'MV Alpha One');
select ok('failed code hides the vessel', (select vessel_name from check_enrolment_code('h1')) is null);
select keep('dev1', enrol('h2', 'install-1'));
select ok('tablet named TAB- and four digits', (select tablet_code from device where id = var('dev1')) ~ '^TAB-[0-9]{4}$');
select ok('pairing on the device row', (select vessel_id = a1() and enrolment_code_id = var('code2') from device where id = var('dev1')));
select ok('same install retrying gets its device back', enrol('h2', 'install-1') = var('dev1'));
select ok('used code', (select result from check_enrolment_code('h2')) = 'code_used');
call refused('used code refuses another tablet', $q$select enrol('h2', 'install-9')$q$, 'code_used');
select issue_enrolment_code(a1(), ppg(), 'h3');
select ok('vessel already has a tablet', (select result from check_enrolment_code('h3')) = 'vessel_has_active_tablet');
call refused('second tablet on a vessel refused', $q$select enrol('h3', 'install-2')$q$, 'vessel_has_active_tablet');
select issue_enrolment_code(a2(), beta(), 'h4', interval '1 microsecond');
select ok('expired code', (select result from check_enrolment_code('h4')) = 'code_expired');
select keep('code5', issue_enrolment_code(a2(), beta(), 'h5'));
select keep('dev2', enrol('h5', 'install-3'));
call refused('device vessel cannot change', $q$update device set vessel_id = a2() where id = var('dev1')$q$, 'device_identity_fixed');
call refused('device cannot be deleted', $q$delete from device where id = var('dev1')$q$, 'device_final');
select ok('code hash only, no plain code column', not exists (select from information_schema.columns where table_name = 'device_enrolment_code' and column_name = 'code'));

-- Delivery note intake (server)
select keep('n1', intake('dn 100', 'IMO 9074729'));
select ok('DN number stored clean', (select dn_number from delivery_note where id = var('n1')) = 'DN100');
select ok('matched by clean IMO to the active vessel', (select vessel_id = a1() and assigned_by is null and assigned_at is not null from delivery_note where id = var('n1')));
call refused('same DN number refused after case and spaces', $q$select intake('Dn 1 00', '9074729')$q$, 'dn_number_in_use');
call refused('unreadable DN number refused', $q$select intake('  ', '9074729')$q$, 'dn_not_read');
select keep('n2', intake('DN-200', '1234567'));
select ok('IMO not on the list leaves the note unassigned', (select vessel_id from delivery_note where id = var('n2')) is null);
select ok('flagged note audited and notified', exists (select from audit_log where action = 'dn_not_on_vessel_list' and entity_id = var('n2')::text));
select keep('n3', intake('DN-300', null));
select ok('unread IMO stored as null and flagged', (select imo_on_note is null and vessel_id is null from delivery_note where id = var('n3')));
update vessel set status = 'inactive' where id = a2();
select keep('n4', intake('DN-400', '9176187'));
select ok('inactive vessel is not matched', (select vessel_id from delivery_note where id = var('n4')) is null);
update vessel set status = 'active' where id = a2();
select ok('intake audited as system with its source', exists (select from audit_log where action = 'dn_received' and actor_type = 'system' and details ->> 'source' = 'erp_upload'));
call refused('Customer Admin cannot assign a note', $q$select assign_delivery_note(var('n2'), a1(), alpha())$q$, 'forbidden');
update vessel set status = 'inactive' where id = a2();
call refused('note cannot go to an inactive vessel', $q$select assign_delivery_note(var('n2'), a2(), ppg())$q$, 'vessel_inactive');
update vessel set status = 'active' where id = a2();
select assign_delivery_note(var('n2'), a1(), ppg());
select ok('PPG Admin assigns a flagged note', (select vessel_id = a1() and assigned_by = ppg() from delivery_note where id = var('n2')));
call refused('note number and PDF never change', $q$update delivery_note set dn_number = 'X' where id = var('n1')$q$, 'delivery_note_fixed');

-- Sync
call refused('tablet cannot sync for another vessel', $q$select begin_sync(var('dev1'), a2())$q$, 'device_not_active');
select keep('client1', gen_random_uuid());
select keep('s1', begin_sync(var('dev1'), a1(), var('client1')));
select ok('repeated start inserts nothing', begin_sync(var('dev1'), a1(), var('client1')) = var('s1')
  and (select count(*) from sync_session where device_id = var('dev1')) = 1);
select keep('s2', begin_sync(var('dev1'), a1()));
select ok('new start fails the open session', (select status from sync_session where id = var('s1')) = 'failed');
call refused('finished session is final', $q$update sync_session set status = 'succeeded', completed_at = now() where id = var('s1')$q$, 'sync_final');
call refused('succeeded needs counts to add up', $q$update sync_session set status = 'succeeded', completed_at = now(), events_received = 3 where id = var('s2')$q$, 'sync_succeeded_counts');

-- Check-in (record_checkin)
select ok('note not assigned to this vessel is held', checkin(var('s2'), var('n4'), '[]') ->> 'error_code' = 'dn_not_assigned_to_vessel');
select ok('repeated line number held as invalid_line_no', checkin(var('s2'), var('n1'), '[{"line_no":1,"article_number":"179061","received_qty":10},{"line_no":1,"article_number":"179061","received_qty":10}]') ->> 'error_code' = 'invalid_line_no');
select ok('difference without a reason held', checkin(var('s2'), var('n1'), '[{"line_no":1,"article_number":"179061","received_qty":9}]') ->> 'error_code' = 'reason_required');
select ok('item not on the note with 0 received held', checkin(var('s2'), var('n1'), '[{"line_no":9,"article_number":"179061","received_qty":0,"reason":"x"}]') ->> 'error_code' = 'invalid_quantity');
select ok('negative quantity held', checkin(var('s2'), var('n1'), '[{"line_no":1,"article_number":"179061","received_qty":-1,"reason":"x"}]') ->> 'error_code' = 'invalid_quantity');
select ok('malformed line held as invalid_payload', checkin(var('s2'), var('n1'), '[{"line_no":"one","article_number":"179061","received_qty":1}]') ->> 'error_code' = 'invalid_payload');
select ok('lines not an array held as invalid_payload', checkin(var('s2'), var('n1'), '{}') ->> 'error_code' = 'invalid_payload');
select ok('a held check-in posts nothing', not exists (select from delivery_note_checkin where delivery_note_id = var('n1')));
select keep('ev1', gen_random_uuid());
select ok('check-in applied', checkin(var('s2'), var('n1'), '[{"line_no":1,"article_number":"179061","received_qty":10,"batch_number":"B1"},{"line_no":2,"article_number":"184520","received_qty":0,"reason":"Not delivered"},{"line_no":3,"article_number":"999999","received_qty":2,"reason":"Extra"}]', var('ev1')) = '{"outcome":"applied","transactions":1,"unrecognised_scans":1}'::jsonb);
select ok('expected quantity taken from the note', (select note_qty from delivery_note_checkin_line l join delivery_note_checkin c on c.id = l.checkin_id where c.delivery_note_id = var('n1') and l.line_no = 1) = 10);
select ok('results computed', (select string_agg(result, ',' order by line_no) from delivery_note_checkin_line l join delivery_note_checkin c on c.id = l.checkin_id where c.delivery_note_id = var('n1')) = 'matched,not_received,not_on_note');
select ok('receipt posts to stock', stock(a1(), sigma()) = 10);
select ok('liters snapshot', (select liters from vessel_stock where vessel_id = a1() and article_id = sigma()) = 200);
select ok('not received posts nothing', stock(a1(), thinner()) is null);
select ok('unknown article held on its line, not in stock', (select count(*) from unrecognised_scan where raw_article_number = '999999' and scan_kind = 'receipt' and line_no = 3 and status = 'open') = 1);
select keep('scan1', (select id from unrecognised_scan where raw_article_number = '999999'));
select ok('re-send from the same tablet is a duplicate', checkin(var('s2'), var('n1'), '[]', var('ev1')) ->> 'outcome' = 'duplicate');
select ok('checked-in note audited', exists (select from audit_log where action = 'dn_checked_in' and entity_id = var('n1')::text));
call refused('checked-in note keeps its vessel', $q$select assign_delivery_note(var('n1'), a2(), ppg())$q$, 'note_checked_in');
call refused('vessel of a checked-in note cannot change', $q$update delivery_note set vessel_id = a2() where id = var('n1')$q$, 'note_checked_in');
call refused('check-in cannot be edited', $q$update delivery_note_checkin set started_at = now()$q$, 'checkin_insert_only');
call refused('tally line cannot be deleted', $q$delete from delivery_note_checkin_line$q$, 'checkin_insert_only');

-- Held events: the seven codes only
call refused('unknown error code refused', $q$insert into quarantined_event (vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code) values (a1(), var('dev1'), var('s2'), gen_random_uuid(), 'item', '{}', 'unknown_article')$q$, 'qe_error_code_check');
insert into quarantined_event (id, vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code)
  values ('00000000-0000-0000-0000-00000000e001', a1(), var('dev1'), var('s2'), gen_random_uuid(), 'unknown', '"anything"', 'invalid_payload');
select ok('catch-all holds any payload', exists (select from quarantined_event where error_code = 'invalid_payload'));
call refused('resending a held event is a duplicate', $q$insert into quarantined_event (vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code) select vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code from quarantined_event$q$, 'quarantined_client_id');
call refused('Customer Admin cannot close', $q$select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'resolved', 'x', alpha())$q$, 'forbidden');
call refused('closing needs a note', $q$select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'resolved', null, ppg())$q$, 'quarantined_closed_when');
select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'dismissed', 'Old app version', ppg());
call refused('closed event is final', $q$select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'resolved', 'again', ppg())$q$, 'quarantined_final');

-- Ledger
create function txn(kind text, src text, cans integer, batch uuid default null, why text default null, art uuid default sigma()) returns void language sql as $$
  insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, sync_session_id, device_id, quantity_cans, client_txn_id, client_batch_id, reason, recorded_at)
  values (a1(), art, kind, src, 'device', var('s2'), var('dev1'), cans, gen_random_uuid(), batch, why, now())
$$;
select txn('consumption', 'label_scan', -12);
select ok('negative stock allowed', stock(a1(), sigma()) = -2);
select ok('volume_liters is cans x unit volume', (select volume_liters from inventory_transaction where quantity_cans = -12) = -240);
call refused('consumption must be negative', $q$select txn('consumption', 'label_scan', 3)$q$, 'txn_type_rules');
call refused('baseline needs a batch', $q$select txn('baseline', 'label_scan', 3)$q$, 'txn_type_rules');
call refused('adjustment needs a reason', $q$select txn('adjustment', 'manual_adjustment', 3)$q$, 'txn_type_rules');
call refused('receipt needs a check-in line', $q$select txn('receipt', 'checkin', 1)$q$, 'txn_type_rules');
call refused('source must fit the type', $q$select txn('consumption', 'checkin', -1)$q$, 'txn_type_rules');
call refused('ledger cannot be edited', $q$update inventory_transaction set quantity_cans = 1$q$, 'ledger_insert_only');
call refused('ledger cannot be deleted', $q$delete from inventory_transaction$q$, 'ledger_insert_only');
select keep('batch1', gen_random_uuid());
select txn('baseline', 'label_scan', 2, var('batch1'));
select ok('first baseline sets the baseline', (select baseline_batch_id from vessel where id = a1()) = var('batch1')
  and (select baseline_captured_at from vessel where id = a1()) is not null);
select txn('baseline', 'label_scan', 1, var('batch1'));
select ok('lines of the first batch still post later', stock(a1(), sigma()) = 1);
call refused('baseline from another batch refused (baseline_closed)', $q$select txn('baseline', 'label_scan', 1, gen_random_uuid())$q$, 'baseline_closed');
select txn('consumption', 'manual_entry', -1, null, null, bearing());
select ok('misc item: cans counted, liters null, never 0', stock(a1(), bearing()) = -1
  and (select liters from vessel_stock where vessel_id = a1() and article_id = bearing()) is null
  and (select volume_liters from inventory_transaction where article_id = bearing()) is null);
update article set unit_volume_liters = 25 where id = sigma();
select ok('old rows keep their liters', (select volume_liters from inventory_transaction where quantity_cans = 10 and txn_type = 'receipt') = 200);
update article set unit_volume_liters = 20 where id = sigma();

-- Portal adjustment
call refused('other customer cannot adjust', $q$select record_portal_adjustment(a1(), sigma(), 1, 'x', beta(), gen_random_uuid())$q$, 'forbidden');
call refused('adjustment reason not blank', $q$select record_portal_adjustment(a1(), sigma(), 1, '  ', alpha(), gen_random_uuid())$q$, 'check');
select keep('key1', gen_random_uuid());
select keep('adj1', record_portal_adjustment(a1(), sigma(), 5, 'Count corrected', alpha(), var('key1')));
select ok('retried adjustment posts once', record_portal_adjustment(a1(), sigma(), 5, 'Count corrected', alpha(), var('key1')) = var('adj1'));
select ok('portal adjustment names the admin', (select recorded_by = alpha() and origin = 'portal' from inventory_transaction where id = var('adj1')));
select ok('audit row names vessel and customer', exists (select from audit_log where action = 'stock_adjusted' and vessel_id = a1() and customer_id = '00000000-0000-0000-0000-000000000c01'));

-- Matching a held scan
call refused('Customer Admin cannot match', $q$select match_unrecognised_scan(var('scan1'), thinner(), alpha())$q$, 'forbidden');
select keep('posted', match_unrecognised_scan(var('scan1'), thinner(), ppg()));
select ok('matched scan posts to stock', stock(a1(), thinner()) = 2);
select ok('matched row is a review_match receipt on its check-in line', (select source || '/' || origin || '/' || checkin_line_no from inventory_transaction where id = var('posted')) = 'review_match/portal/3');
select ok('dated at the original scan', (select i.recorded_at = s.recorded_at from inventory_transaction i join unrecognised_scan s on s.id = i.unrecognised_scan_id where i.id = var('posted')));
select ok('scan stays as matched', (select status from unrecognised_scan where id = var('scan1')) = 'matched');
call refused('matched scan is final', $q$select match_unrecognised_scan(var('scan1'), sigma(), ppg())$q$, 'scan_final');

-- Articles
call refused('article cannot be deleted', $q$delete from article where id = thinner()$q$, 'article_never_deleted');
call refused('article number never changes', $q$update article set article_number = '179062' where id = sigma()$q$, 'article_number_fixed');
call refused('4 digit article refused', $q$insert into article (article_number, product_name) values ('1234', 'X')$q$, 'check');
call refused('9 digit article refused', $q$insert into article (article_number, product_name) values ('123456789', 'X')$q$, 'check');
select ok('5 and 8 digits allowed', (select count(*) from article where article_number in ('60026274')) = 1);
call refused('unit volume above 0 when set', $q$insert into article (article_number, product_name, unit_volume_liters) values ('11111', 'X', 0)$q$, 'check');
call refused('component type from the list', $q$insert into article (article_number, product_name, component_type) values ('11111', 'X', '1K')$q$, 'check');
update article set status = 'retired' where id = thinner();
select ok('retiring sets retired_at', (select retired_at from article where id = thinner()) is not null);
update article set status = 'active' where id = thinner();
select ok('making active clears retired_at', (select retired_at from article where id = thinner()) is null);
call refused('article import needs a PPG Admin', $q$select import_articles('[{"article":"11111","description":"X","volume":"1","volume_unit":"L"}]', alpha())$q$, 'forbidden');
call refused('bad row refuses the whole article file', $q$select import_articles('[{"article":"11111","description":"X","volume":"1","volume_unit":"L"},{"article":"12","description":"Y","volume":"1","volume_unit":"L"}]', ppg())$q$, 'import_refused');
call refused('volume not a number refused', $q$select import_articles('[{"article":"11111","description":"X","volume":"abc","volume_unit":"L"}]', ppg())$q$, 'import_refused');
call refused('unknown unit refused', $q$select import_articles('[{"article":"11111","description":"X","volume":"1","volume_unit":"KG"}]', ppg())$q$, 'import_refused');
call refused('repeated number refused', $q$select import_articles('[{"article":"11111","description":"X","volume":"1","volume_unit":"L"},{"article":"11111","description":"Y","volume":"1","volume_unit":"L"}]', ppg())$q$, 'import_refused');
select ok('nothing loaded from a refused article file', not exists (select from article where article_number = '11111'));
select ok('article import adds only new numbers', import_articles('[{"article":"11111","description":"  Paint G  ","volume":"1","volume_unit":"GLL"},{"article":"22222","description":"Paint L","volume":"20","volume_unit":"L"},{"article":"60099999","description":"Pump","volume":"0","volume_unit":""},{"article":"60011111","description":"Thinner","volume":"10","volume_unit":"L"},{"article":"179061","description":"Changed","volume":"5","volume_unit":"L"}]', ppg()) = 4);
select ok('gallons converted to liters', (select unit_volume_liters from article where article_number = '11111') = 3.785);
select ok('description trimmed', (select product_name from article where article_number = '11111') = 'Paint G');
select ok('no volume = misc, liters null', (select item_class = 'misc' and unit_volume_liters is null from article where article_number = '60099999'));
select ok('number starting 600 = misc even with volume (v5 rule)', (select item_class from article where article_number = '60011111') = 'misc');
select ok('existing article left as it is', (select product_name from article where id = sigma()) = 'SIGMACOVER 350');

-- Row-level security and grants
select keep('s9', begin_sync(var('dev2'), a2()));
select keep('n9', intake('DN-900', '9176187'));
select checkin(var('s9'), var('n9'), '[{"line_no":1,"article_number":"179061","received_qty":10},{"line_no":2,"article_number":"184520","received_qty":5}]');
begin;
select set_config('seastock.device_id', var('dev1')::text, true);
set local role seastock_tablet;
select ok('tablet sees its own vessel only', (select count(*) from vessel) = 1 and (select id from vessel) = a1());
select ok('tablet sees its own stock only', (select count(distinct vessel_id) from vessel_stock) = 1);
select ok('tablet sees its own notes only', not exists (select from delivery_note where dn_number = 'DN-900')
  and not exists (select from delivery_note where vessel_id is null));
select ok('tablet sees its own check-ins and lines only', (select count(*) from delivery_note_checkin) = 1
  and not exists (select from delivery_note_checkin_line l join delivery_note_checkin c on c.id = l.checkin_id where c.vessel_id <> a1()));
select ok('tablet sees its own device only', (select count(*) from device) = 1);
call refused('tablet cannot write stock', $q$update vessel_stock set cans = 99$q$, 'permission denied');
call refused('tablet cannot write check-ins directly', $q$insert into delivery_note_checkin (delivery_note_id, vessel_id, device_id, sync_session_id, started_at, completed_at) values (var('n2'), a1(), var('dev1'), var('s2'), now(), now())$q$, 'permission denied');
call refused('tablet cannot write for another vessel', $q$insert into sync_session (device_id, vessel_id, client_sync_id) values (var('dev2'), a2(), gen_random_uuid())$q$, 'row-level security');
commit;
begin;
set local role seastock_api;
select ok('API reads every vessel', (select count(*) from vessel) = 3);
select ok('API reads every note, flagged too', (select count(*) from delivery_note) = 5);
select ok('API can check a code', (select result from check_enrolment_code('h3')) = 'vessel_has_active_tablet');
select ok('API can clean an IMO', clean_imo('IMO 9074729') = '9074729');
call refused('API cannot write stock', $q$update vessel_stock set cans = 99$q$, 'permission denied');
call refused('API cannot set last sync', $q$update vessel set last_synced_at = now()$q$, 'permission denied');
call refused('API cannot change device status', $q$update device set status = 'retired'$q$, 'permission denied');
call refused('API cannot write delivery notes directly', $q$update delivery_note set vessel_id = null$q$, 'permission denied');
call refused('API cannot edit audit', $q$update audit_log set summary = 'x'$q$, 'permission denied');
call refused('API cannot run the code cleanup', $q$select cleanup_enrolment_codes()$q$, 'permission denied');
commit;

-- Retirement
select record_vessel_password_reset(a1(), alpha());
select ok('password reset dated and audited', (select password_changed_at from vessel where id = a1()) is not null
  and exists (select from audit_log where action = 'vessel_password_reset'));
select request_device_retirement(var('dev1'), alpha());
call refused('retirement requested once', $q$select request_device_retirement(var('dev1'), ppg())$q$, 'device_retire_requested_once');
select ok('tablet stays active until its sync', (select status from device where id = var('dev1')) = 'active');
select ok('old tablet waiting', (select result from check_enrolment_code('h3')) = 'vessel_tablet_retiring');
call refused('new tablet waits for the final sync', $q$select enrol('h3', 'install-2')$q$, 'vessel_tablet_retiring');
update sync_session set events_received = 0 where id = var('s2');
select finish_sync(var('s2'));
select ok('final sync retires the tablet', (select status from device where id = var('dev1')) = 'retired');
select ok('last sync set', (select last_synced_at from vessel where id = a1()) is not null);
select ok('first sync set', (select first_synced_at from device where id = var('dev1')) is not null);
call refused('retired is final', $q$select revoke_device(var('dev1'), 'x', ppg())$q$, 'device_final');
call refused('retired tablet cannot sync', $q$select begin_sync(var('dev1'), a1())$q$, 'device_not_active');
select keep('dev3', enrol('h3', 'install-2'));
select ok('new tablet enrols after the final sync', var('dev3') is not null);
select ok('each tablet gets its own name', (select count(distinct tablet_code) from device) = (select count(*) from device));
select keep('s3', begin_sync(var('dev3'), a1()));
select retire_device(var('dev3'), ppg());
select ok('broken tablet retires at once', (select status from device where id = var('dev3')) = 'retired');
select ok('its open sync is closed', (select status from sync_session where id = var('s3')) = 'failed');
call refused('revoke needs a reason', $q$select revoke_device(var('dev2'), null, beta())$q$, 'device_revoke_reason');
select revoke_device(var('dev2'), 'Lost at sea', beta());
select ok('revoked tablet reads nothing', (select tablet_vessel_id() is null from (select set_config('seastock.device_id', var('dev2')::text, true)) x));

-- Enrolment code cleanup (daily job)
select issue_enrolment_code(a2(), ppg(), 'h6', interval '1 microsecond');
select ok('cleanup deletes unused expired and cancelled codes', cleanup_enrolment_codes() = 3);
select ok('cancelled h1, expired h4 and h6 gone', not exists (select from device_enrolment_code where code_hash in ('h1', 'h4', 'h6')));
select ok('cleanup keeps used codes', (select count(*) from device_enrolment_code where status = 'used') = 3);

-- Audit
call refused('audit cannot be edited', $q$update audit_log set summary = 'x'$q$, 'audit_insert_only');
call refused('audit cannot be deleted', $q$delete from audit_log$q$, 'audit_insert_only');
call refused('row outside every partition refused', $q$insert into audit_log (occurred_at, actor_type, category, action, summary) values ('2001-01-01', 'system', 'sync', 'x', 'y')$q$, 'no partition');
call refused('device audit row needs the vessel', $q$insert into audit_log (actor_type, actor_device_id, category, action, summary) values ('device', var('dev2'), 'sync', 'x', 'y')$q$, 'audit_actor');
select ok('tablet events name no person', not exists (select from audit_log where actor_type = 'device' and actor_user_id is not null));
select ok('tablet rows name no person', not exists (select from inventory_transaction where origin = 'device' and recorded_by is not null));
select ok('vessel entries carry their customer', not exists (select from audit_log where vessel_id is not null and customer_id is null));

\echo
select count(*) filter (where passed) as passed, count(*) filter (where not passed) as failed, count(*) as total from t_result;
select label, note from t_result where not passed;
