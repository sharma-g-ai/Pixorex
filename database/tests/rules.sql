-- Exercises V2's rules against an empty database built by apply.sql. Run as the owner.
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
insert into customer (id, customer_code, name) values
  ('00000000-0000-0000-0000-000000000c01', 'C-1001', 'Alpha Shipping'),
  ('00000000-0000-0000-0000-000000000c02', 'C-1002', 'Beta Lines');
insert into vessel (id, customer_id, imo_number, name) values
  ('00000000-0000-0000-0000-000000000a01', '00000000-0000-0000-0000-000000000c01', '9074729', 'MV Alpha One'),
  ('00000000-0000-0000-0000-000000000a02', '00000000-0000-0000-0000-000000000c02', '9176187', 'MV Beta One');
insert into app_user (id, role, customer_id, email, full_name, status) values
  ('00000000-0000-0000-0000-00000000f001', 'ppg_admin', null, 'dana@ppg.example', 'Dana', 'active'),
  ('00000000-0000-0000-0000-00000000f002', 'customer_admin', '00000000-0000-0000-0000-000000000c01', 'ingrid@alpha.example', 'Ingrid', 'active'),
  ('00000000-0000-0000-0000-00000000f003', 'customer_admin', '00000000-0000-0000-0000-000000000c02', 'bo@beta.example', 'Bo', 'active'),
  ('00000000-0000-0000-0000-00000000f004', 'ppg_admin', null, 'off@ppg.example', 'Off', 'disabled');
insert into article (id, article_number, product_name, shade, product_type, component_type, pack_size, unit_volume_liters) values
  ('00000000-0000-0000-0000-00000000b001', '179061', 'SIGMACOVER 350', 'Grey 5177', '2K', 'base', '20 L', 20),
  ('00000000-0000-0000-0000-00000000b002', '184520', 'SIGMA THINNER', null, '1K', '1K', '5 L', 5);

-- Short names
create function a1() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-000000000a01'::uuid $$;
create function a2() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-000000000a02'::uuid $$;
create function ppg() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000f001'::uuid $$;
create function alpha() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000f002'::uuid $$;
create function beta() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000f003'::uuid $$;
create function sigma() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000b001'::uuid $$;
create function thinner() returns uuid language sql immutable as $$ select '00000000-0000-0000-0000-00000000b002'::uuid $$;
create function enrol(hash text, install text) returns uuid language sql as $$
  select enrol_device(hash, install, 'key-' || install, 'cred-' || install, 'android', 'Tab Active5', true, '14', '1.0.3')
$$;
create function begin_sync(device uuid, vessel uuid, client uuid default gen_random_uuid()) returns uuid language sql as $$
  insert into sync_session (device_id, vessel_id, client_sync_id) values (device, vessel, client);
  select id from sync_session where device_id = device and client_sync_id = client;
$$;
create function finish_sync(session uuid) returns void language sql as $$
  update sync_session set status = 'succeeded', completed_at = now() where id = session
$$;
create function note(session uuid, device uuid, vessel uuid, number text, imo text default '9074729') returns uuid language sql as $$
  insert into delivery_note (vessel_id, device_id, sync_session_id, client_dn_id, dn_number, imo_on_note, imo_check, captured_at, confirmed_at)
  values (vessel, device, session, gen_random_uuid(), number, imo, 'not_read', now(), now()) returning id
$$;
create function stock(vessel uuid, article uuid) returns integer language sql stable as $$
  select cans from vessel_stock where vessel_id = vessel and article_id = article
$$;

-- Model shape
select ok('16 tables, audit partitions apart', (select count(*) from pg_tables where schemaname = 'public'
  and tablename not like 't\_%' and tablename not like 'audit\_log\_%') = 16);
select ok('18 audit partitions', (select count(*) from pg_tables where tablename like 'audit\_log\_%') = 18);
select ok('partitions safe to re-run', ensure_audit_log_partitions() = 0);

-- IMO, same rule as the web portal
select ok('valid IMO', is_valid_imo('9074729'));
select ok('wrong check digit', not is_valid_imo('9074728'));
select ok('letters are not an IMO', not is_valid_imo('90747A9'));
select ok('too short', not is_valid_imo('907472'));

-- Domain 1
call refused('bad IMO refused', $q$insert into vessel (customer_id, imo_number, name) values ('00000000-0000-0000-0000-000000000c01', '9074728', 'X')$q$, 'check');
call refused('vessel customer cannot change', $q$update vessel set customer_id = '00000000-0000-0000-0000-000000000c02' where id = a1()$q$, 'vessel_customer_fixed');
call refused('PPG Admin has no customer', $q$insert into app_user (role, customer_id, email, full_name) values ('ppg_admin', '00000000-0000-0000-0000-000000000c01', 'x@y.example', 'X')$q$, 'app_user_role_customer');
call refused('Customer Admin needs a customer', $q$insert into app_user (role, email, full_name) values ('customer_admin', 'x@y.example', 'X')$q$, 'app_user_role_customer');
call refused('email is lower case', $q$insert into app_user (role, email, full_name) values ('ppg_admin', 'X@y.example', 'X')$q$, 'check');
call refused('a third role refused', $q$insert into app_user (role, email, full_name) values ('vessel_admin', 'x@y.example', 'X')$q$, 'check');
insert into invite (user_id, token_hash, expires_at, created_by) values (alpha(), 'tok1', now() + interval '7 days', ppg());
call refused('one pending invite per user', $q$insert into invite (user_id, token_hash, expires_at, created_by) values (alpha(), 'tok2', now() + interval '7 days', ppg())$q$, 'invite_one_pending');

-- Imports
call refused('import needs a PPG Admin', $q$select import_customers('[{"customer_code":"C-2","name":"N"}]', alpha())$q$, 'forbidden');
call refused('bad row refuses the file', $q$select import_customers('[{"customer_code":"C-2","name":"N"},{"customer_code":"","name":"M"}]', ppg())$q$, 'import_refused');
select ok('nothing loaded from a refused file', not exists (select from customer where customer_code = 'C-2'));
select ok('import runs', import_customers('[{"customer_code":"C-2","name":"N"}]', ppg()) = 1);
select ok('import is safe to re-run', import_customers('[{"customer_code":"C-2","name":"N2"}]', ppg()) = 1
  and (select count(*) from customer where customer_code = 'C-2') = 1);
select ok('re-run updates the name', (select name from customer where customer_code = 'C-2') = 'N2');
call refused('bad check digit refuses the file', $q$select import_vessels('[{"customer_code":"C-1001","imo_number":"9074728","name":"X"}]', ppg())$q$, 'import_refused');
call refused('IMO of another customer refused', $q$select import_vessels('[{"customer_code":"C-1002","imo_number":"9074729","name":"X"}]', ppg())$q$, 'import_refused');
call refused('Customer Admin cannot load another customer', $q$select import_vessels('[{"customer_code":"C-1002","imo_number":"9321483","name":"X"}]', alpha())$q$, 'import_refused');
select ok('Customer Admin imports', import_vessels('[{"imo_number":"9321483","name":"MV Own"}]', alpha()) = 1);
select ok('vessel lands on their own customer', (select customer_id from vessel where imo_number = '9321483') = '00000000-0000-0000-0000-000000000c01');

-- Enrolment
select ok('unknown code', (select result from check_enrolment_code('nope')) = 'code_unknown');
call refused('other customer cannot issue a code', $q$select issue_enrolment_code(a1(), beta(), 'h0')$q$, 'forbidden');
call refused('disabled admin cannot act', $q$select issue_enrolment_code(a1(), '00000000-0000-0000-0000-00000000f004', 'h0')$q$, 'forbidden');
select keep('code1', issue_enrolment_code(a1(), alpha(), 'h1'));
select ok('code lasts 72 hours', (select expires_at - issued_at from device_enrolment_code where id = var('code1')) between interval '71 hours' and interval '73 hours');
select keep('code2', issue_enrolment_code(a1(), ppg(), 'h2'));
select ok('new code cancels the open one', (select result from check_enrolment_code('h1')) = 'code_cancelled');
select ok('valid code names the vessel', (select vessel_name from check_enrolment_code('h2')) = 'MV Alpha One');
select ok('failed code hides the vessel', (select vessel_name from check_enrolment_code('h1')) is null);
select keep('dev1', enrol('h2', 'install-1'));
select ok('same tablet retrying gets its device back', enrol('h2', 'install-1') = var('dev1'));
select ok('used code', (select result from check_enrolment_code('h2')) = 'code_used');
call refused('used code refuses another tablet', $q$select enrol('h2', 'install-9')$q$, 'code_used');
select issue_enrolment_code(a1(), ppg(), 'h3');
select ok('vessel already has a tablet', (select result from check_enrolment_code('h3')) = 'vessel_has_active_tablet');
call refused('second tablet on a vessel refused', $q$select enrol('h3', 'install-2')$q$, 'vessel_has_active_tablet');
select issue_enrolment_code(a2(), beta(), 'h4', interval '1 microsecond');
select ok('expired code', (select result from check_enrolment_code('h4')) = 'code_expired');
select keep('code5', issue_enrolment_code(a2(), beta(), 'h5'));
select keep('dev2', enrol('h5', 'install-3'));
select ok('code hash only, no plain code column', not exists (select from information_schema.columns where table_name = 'device_enrolment_code' and column_name = 'code'));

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

-- Delivery notes post to stock
select keep('n1', note(var('s2'), var('dev1'), a1(), 'dn-100'));
select ok('IMO match', (select imo_check from delivery_note where id = var('n1')) = 'match');
insert into delivery_note_line (delivery_note_id, line_no, article_number, note_qty_cans, received_qty_cans)
  values (var('n1'), 1, '179061', 10, 10);
select ok('line matched', (select result from delivery_note_line where delivery_note_id = var('n1') and line_no = 1) = 'matched');
select ok('receipt posts to stock', stock(a1(), sigma()) = 10);
select ok('liters snapshot', (select liters from vessel_stock where vessel_id = a1() and article_id = sigma()) = 200);
call refused('difference needs a reason', $q$insert into delivery_note_line (delivery_note_id, line_no, article_number, note_qty_cans, received_qty_cans) values (var('n1'), 2, '179061', 5, 4)$q$, 'dn_line_reason');
insert into delivery_note_line (delivery_note_id, line_no, article_number, note_qty_cans, received_qty_cans, reason)
  values (var('n1'), 2, '184520', 5, 0, 'Not delivered');
select ok('not received posts nothing', stock(a1(), thinner()) is null
  and (select result from delivery_note_line where delivery_note_id = var('n1') and line_no = 2) = 'not_received');
call refused('unlisted item must be received', $q$insert into delivery_note_line (delivery_note_id, line_no, article_number, received_qty_cans, reason) values (var('n1'), 3, '999999', 0, 'x')$q$, 'dn_line_unlisted_received');
call refused('unlisted item needs a reason', $q$insert into delivery_note_line (delivery_note_id, line_no, article_number, received_qty_cans) values (var('n1'), 3, '999999', 2)$q$, 'dn_line_reason');
insert into delivery_note_line (delivery_note_id, line_no, article_number, received_qty_cans, reason)
  values (var('n1'), 3, '999999', 2, 'Extra');
select ok('unknown article is held, not in stock', (select count(*) from unrecognised_scan where raw_article_number = '999999' and status = 'open') = 1);
select keep('scan1', (select id from unrecognised_scan where raw_article_number = '999999'));
call refused('same DN number refused after trim and case', $q$select note(var('s2'), var('dev1'), a1(), ' DN-100 ')$q$, 'dn_number_per_vessel');
select keep('n2', note(var('s2'), var('dev1'), a1(), 'dn-101', '1234567'));
select ok('wrong IMO flagged, not stopped', (select imo_check from delivery_note where id = var('n2')) = 'mismatch');
select keep('n3', note(var('s2'), var('dev1'), a1(), 'dn-102', null));
select ok('unread IMO', (select imo_check from delivery_note where id = var('n3')) = 'not_read');
call refused('delivery note cannot be edited', $q$update delivery_note set dn_number = 'x' where id = var('n1')$q$, 'delivery_note_insert_only');
call refused('line cannot be deleted', $q$delete from delivery_note_line where delivery_note_id = var('n1')$q$, 'delivery_note_insert_only');
call refused('non-object JSON refused', $q$insert into quarantined_event (vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code) values (a1(), var('dev1'), var('s2'), gen_random_uuid(), 'item', '[]', 'x')$q$, 'check');

-- Ledger
create function txn(kind text, src text, cans integer, batch uuid default null, why text default null) returns void language sql as $$
  insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, sync_session_id, device_id, quantity_cans, client_txn_id, client_batch_id, reason, recorded_at)
  values (a1(), sigma(), kind, src, 'device', var('s2'), var('dev1'), cans, gen_random_uuid(), batch, why, now())
$$;
select txn('consumption', 'label_scan', -12);
select ok('negative stock allowed', stock(a1(), sigma()) = -2);
call refused('consumption must be negative', $q$select txn('consumption', 'label_scan', 3)$q$, 'txn_type_rules');
call refused('baseline needs a batch', $q$select txn('baseline', 'label_scan', 3)$q$, 'txn_type_rules');
call refused('adjustment needs a reason', $q$select txn('adjustment', 'manual_adjustment', 3)$q$, 'txn_type_rules');
call refused('source must fit the type', $q$select txn('consumption', 'dn_scan', -1)$q$, 'txn_type_rules');
call refused('ledger cannot be edited', $q$update inventory_transaction set quantity_cans = 1$q$, 'ledger_insert_only');
call refused('ledger cannot be deleted', $q$delete from inventory_transaction$q$, 'ledger_insert_only');
select keep('batch1', gen_random_uuid());
select txn('baseline', 'label_scan', 2, var('batch1'));
select ok('first baseline batch closes the baseline', (select baseline_batch_id from vessel where id = a1()) = var('batch1')
  and (select baseline_captured_at from vessel where id = a1()) is not null);
select txn('baseline', 'label_scan', 1, gen_random_uuid());
select ok('later batch does not move it', (select baseline_batch_id from vessel where id = a1()) = var('batch1'));
update article set unit_volume_liters = 25 where id = sigma();
select ok('old rows keep their liters', (select volume_liters from inventory_transaction where quantity_cans = 10 and txn_type = 'receipt') = 200);
update article set unit_volume_liters = 20 where id = sigma();

-- Portal adjustment
call refused('other customer cannot adjust', $q$select record_portal_adjustment(a1(), sigma(), 1, 'x', beta())$q$, 'forbidden');
call refused('adjustment reason not blank', $q$select record_portal_adjustment(a1(), sigma(), 1, '  ', alpha())$q$, 'check');
select record_portal_adjustment(a1(), sigma(), 5, 'Count corrected', alpha());
select ok('portal adjustment posts and names the admin', (select recorded_by from inventory_transaction where reason = 'Count corrected') = alpha()
  and (select origin from inventory_transaction where reason = 'Count corrected') = 'portal');
select ok('portal adjustment audited', exists (select from audit_log where action = 'stock_adjusted'));

-- Matching a held scan
call refused('Customer Admin cannot match', $q$select match_unrecognised_scan(var('scan1'), thinner(), alpha())$q$, 'forbidden');
select keep('posted', match_unrecognised_scan(var('scan1'), thinner(), ppg()));
select ok('matched scan posts to stock', stock(a1(), thinner()) = 2);
select ok('matched row is a review_match receipt', (select source || '/' || origin from inventory_transaction where id = var('posted')) = 'review_match/portal');
select ok('dated at the original scan', (select i.recorded_at = s.recorded_at from inventory_transaction i join unrecognised_scan s on s.id = i.unrecognised_scan_id where i.id = var('posted')));
select ok('scan stays as matched', (select status from unrecognised_scan where id = var('scan1')) = 'matched');
call refused('matched scan is final', $q$select match_unrecognised_scan(var('scan1'), sigma(), ppg())$q$, 'scan_final');

-- Held events
insert into quarantined_event (id, vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code)
  values ('00000000-0000-0000-0000-00000000e001', a1(), var('dev1'), var('s2'), gen_random_uuid(), 'delivery_note', '{"a":1}', 'duplicate_dn_number');
call refused('resending a held event is a duplicate', $q$insert into quarantined_event (vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code) select vessel_id, device_id, sync_session_id, client_event_id, event_type, payload, error_code from quarantined_event$q$, 'quarantined_client_id');
call refused('closing needs a note', $q$select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'resolved', null, ppg())$q$, 'quarantined_closed_when');
select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'dismissed', 'Same note sent twice', ppg());
call refused('closed event is final', $q$select close_quarantined_event('00000000-0000-0000-0000-00000000e001', 'resolved', 'again', ppg())$q$, 'quarantined_final');

-- Articles
call refused('article cannot be deleted', $q$delete from article where id = thinner()$q$, 'article_never_deleted');
call refused('5 digit article refused', $q$insert into article (article_number, product_name, product_type, component_type, pack_size, unit_volume_liters) values ('12345', 'X', '1K', '1K', '5 L', 5)$q$, 'check');
call refused('2K product cannot be a 1K component', $q$insert into article (article_number, product_name, product_type, component_type, pack_size, unit_volume_liters) values ('123456', 'X', '2K', '1K', '5 L', 5)$q$, 'article_component_fits_type');
select ok('no retired status on articles', not exists (select from information_schema.columns where table_name = 'article' and column_name = 'status'));

-- Row-level security and grants
insert into delivery_note_line (delivery_note_id, line_no, article_number, note_qty_cans, received_qty_cans)
  values (note(begin_sync(var('dev2'), a2()), var('dev2'), a2(), 'dn-200', '9176187'), 1, '179061', 3, 3);
begin;
select set_config('seastock.device_id', var('dev1')::text, true);
set local role seastock_tablet;
select ok('tablet sees its own vessel only', (select count(*) from vessel) = 1 and (select id from vessel) = a1());
select ok('tablet sees its own stock only', (select count(distinct vessel_id) from vessel_stock) = 1);
select ok('tablet sees its own notes only', not exists (select from delivery_note where dn_number = 'dn-200'));
select ok('tablet sees its own lines only', not exists (select from delivery_note_line l join delivery_note n on n.id = l.delivery_note_id where n.vessel_id <> a1()));
select ok('tablet sees its own device only', (select count(*) from device) = 1);
call refused('tablet cannot write stock', $q$update vessel_stock set cans = 99$q$, 'permission denied');
call refused('tablet cannot write for another vessel', $q$insert into sync_session (device_id, vessel_id, client_sync_id) values (var('dev2'), a2(), gen_random_uuid())$q$, 'row-level security');
commit;
begin;
set local role seastock_api;
select ok('API reads every vessel', (select count(*) from vessel) = 3);
select ok('API reads every note', (select count(*) from delivery_note) = 4);
select ok('API can check a code', (select result from check_enrolment_code('h3')) = 'vessel_has_active_tablet');
call refused('API cannot write stock', $q$update vessel_stock set cans = 99$q$, 'permission denied');
call refused('API cannot set last sync', $q$update vessel set last_synced_at = now()$q$, 'permission denied');
call refused('API cannot change device status', $q$update device set status = 'retired'$q$, 'permission denied');
call refused('API cannot edit audit', $q$update audit_log set summary = 'x'$q$, 'permission denied');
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
select finish_sync(var('s2'));
select ok('final sync retires the tablet', (select status from device where id = var('dev1')) = 'retired');
select ok('assignment ended', (select unassign_reason from vessel_device_assignment where device_id = var('dev1')) = 'device_retired');
select ok('last sync set', (select last_synced_at from vessel where id = a1()) is not null);
select ok('first sync set', (select first_synced_at from device where id = var('dev1')) is not null);
call refused('retired is final', $q$select revoke_device(var('dev1'), 'x', ppg())$q$, 'device_final');
call refused('retired tablet cannot sync', $q$select begin_sync(var('dev1'), a1())$q$, 'device_not_active');
select keep('dev3', enrol('h3', 'install-2'));
select ok('new tablet enrols after the final sync', var('dev3') is not null);
select keep('s3', begin_sync(var('dev3'), a1()));
select retire_device(var('dev3'), ppg());
select ok('broken tablet retires at once', (select status from device where id = var('dev3')) = 'retired');
select ok('its open sync is closed', (select status from sync_session where id = var('s3')) = 'failed');
call refused('revoke needs a reason', $q$select revoke_device(var('dev2'), null, beta())$q$, 'device_revoke_reason');
select revoke_device(var('dev2'), 'Lost at sea', beta());
select ok('revoke ends the assignment', (select unassign_reason from vessel_device_assignment where device_id = var('dev2')) = 'device_revoked');

-- Audit
call refused('audit cannot be edited', $q$update audit_log set summary = 'x'$q$, 'audit_insert_only');
call refused('audit cannot be deleted', $q$delete from audit_log$q$, 'audit_insert_only');
call refused('row outside every partition refused', $q$insert into audit_log (occurred_at, actor_type, category, action, summary) values ('2001-01-01', 'system', 'sync', 'x', 'y')$q$, 'no partition');
call refused('device audit row needs the vessel', $q$insert into audit_log (actor_type, actor_device_id, category, action, summary) values ('device', var('dev2'), 'sync', 'x', 'y')$q$, 'audit_actor');
select ok('tablet events name no person', not exists (select from audit_log where actor_type = 'device' and actor_user_id is not null));
select ok('tablet rows name no person', not exists (select from inventory_transaction where origin = 'device' and recorded_by is not null));

\echo
select count(*) filter (where passed) as passed, count(*) filter (where not passed) as failed, count(*) as total from t_result;
select label, note from t_result where not passed;
