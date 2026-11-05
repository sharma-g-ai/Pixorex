-- Domain 5: stock ledger (3 tables).

create table unrecognised_scan (
  id                    uuid primary key default gen_random_uuid(),
  vessel_id             uuid not null,
  device_id             uuid not null,
  sync_session_id       uuid not null,
  client_scan_id        uuid not null,
  scan_kind             text not null check (scan_kind in ('receipt', 'consumption', 'baseline')),
  delivery_note_line_id uuid unique references delivery_note_line,
  raw_article_number    text not null check (has_text(raw_article_number)),
  raw_label_json        jsonb not null default '{}' check (jsonb_typeof(raw_label_json) = 'object'),
  quantity_cans         integer not null check (quantity_cans > 0),
  client_batch_id       uuid,
  batch_number          text,
  recorded_at           timestamptz not null,
  received_at           timestamptz not null default now(),
  status                text not null default 'open' check (status in ('open', 'matched')),
  matched_article_id    uuid references article,
  matched_by            uuid references app_user,
  matched_at            timestamptz,
  created_at            timestamptz not null default now(),
  updated_at            timestamptz not null default now(),
  constraint scan_client_id unique (device_id, client_scan_id),
  constraint scan_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint scan_receipt_line check ((scan_kind = 'receipt') = (delivery_note_line_id is not null)),
  constraint scan_matched_when check (
    (status = 'matched') = (matched_article_id is not null)
    and (status = 'matched') = (matched_by is not null)
    and (status = 'matched') = (matched_at is not null))
);
create index scan_open_idx on unrecognised_scan (vessel_id) where status = 'open';

create table inventory_transaction (
  id                    uuid primary key default gen_random_uuid(),
  vessel_id             uuid not null references vessel,
  article_id            uuid not null references article,
  txn_type              text not null check (txn_type in ('receipt', 'baseline', 'consumption', 'adjustment')),
  source                text not null check (source in ('dn_scan', 'label_scan', 'manual_entry', 'manual_adjustment', 'review_match')),
  origin                text not null check (origin in ('device', 'portal')),
  sync_session_id       uuid,
  device_id             uuid,
  quantity_cans         integer not null check (quantity_cans <> 0),
  unit_volume_liters    numeric(10, 3) not null,
  volume_liters         numeric(14, 3) not null,
  client_txn_id         uuid,
  client_batch_id       uuid,
  batch_number          text,
  reason                text check (has_text(reason)),
  delivery_note_line_id uuid references delivery_note_line,
  unrecognised_scan_id  uuid references unrecognised_scan,
  recorded_by           uuid references app_user,
  recorded_at           timestamptz not null,
  received_at           timestamptz not null default now(),
  created_at            timestamptz not null default now(),
  constraint txn_client_id unique (device_id, client_txn_id),
  constraint txn_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint txn_origin check (
    (origin = 'device' and sync_session_id is not null and device_id is not null and recorded_by is null)
    or (origin = 'portal' and sync_session_id is null and device_id is null and recorded_by is not null)),
  constraint txn_type_rules check (
    (txn_type = 'receipt' and quantity_cans > 0 and delivery_note_line_id is not null
       and source in ('dn_scan', 'review_match'))
    or (txn_type = 'baseline' and quantity_cans > 0 and delivery_note_line_id is null
       and source in ('label_scan', 'manual_entry', 'review_match')
       and (client_batch_id is not null or unrecognised_scan_id is not null))
    or (txn_type = 'consumption' and quantity_cans < 0 and delivery_note_line_id is null
       and source in ('label_scan', 'manual_entry', 'review_match'))
    or (txn_type = 'adjustment' and delivery_note_line_id is null
       and source = 'manual_adjustment' and reason is not null)),
  constraint txn_review_match check ((source = 'review_match') = (unrecognised_scan_id is not null))
);
create unique index txn_line_posts_once on inventory_transaction (delivery_note_line_id)
  where delivery_note_line_id is not null;
create unique index txn_scan_posts_once on inventory_transaction (unrecognised_scan_id)
  where unrecognised_scan_id is not null;
create index txn_vessel_time_idx on inventory_transaction (vessel_id, recorded_at desc);
create index txn_article_idx on inventory_transaction (article_id);

create table vessel_stock (
  vessel_id   uuid not null references vessel,
  article_id  uuid not null references article,
  cans        integer not null default 0,
  liters      numeric(14, 3) not null default 0,
  last_txn_at timestamptz not null,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  primary key (vessel_id, article_id)
);
create index vessel_stock_negative_idx on vessel_stock (vessel_id) where cans < 0;

create trigger scan_updated before update on unrecognised_scan for each row execute function set_updated_at();
create trigger stock_updated before update on vessel_stock for each row execute function set_updated_at();

-- The server clock stamps a held scan.
create function scan_stamp() returns trigger language plpgsql as $$
begin
  new.received_at := now();
  return new;
end $$;
create trigger scan_stamp before insert on unrecognised_scan for each row execute function scan_stamp();

-- A matched scan is final. Only the match itself may change an open one.
create function scan_guard() returns trigger language plpgsql as $$
begin
  if old.status <> 'open' or new.status <> 'matched'
     or new.quantity_cans <> old.quantity_cans or new.vessel_id <> old.vessel_id
     or new.raw_article_number <> old.raw_article_number or new.scan_kind <> old.scan_kind then
    raise exception 'scan_final' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger scan_guard before update on unrecognised_scan for each row execute function scan_guard();
create trigger scan_no_delete before delete on unrecognised_scan
  for each row execute function reject_change('scan_final');

-- Liters are a snapshot taken at posting. A receipt must agree with its delivery note line.
create function txn_prepare() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  line record;
begin
  new.received_at := now();
  select unit_volume_liters into strict new.unit_volume_liters from article where id = new.article_id;
  new.volume_liters := new.quantity_cans * new.unit_volume_liters;
  if new.txn_type = 'receipt' then
    select l.received_qty_cans, l.article_id, n.vessel_id into strict line
      from delivery_note_line l join delivery_note n on n.id = l.delivery_note_id
     where l.id = new.delivery_note_line_id;
    if line.vessel_id <> new.vessel_id or line.received_qty_cans <> new.quantity_cans
       or (new.unrecognised_scan_id is null and line.article_id is distinct from new.article_id) then
      raise exception 'receipt_differs_from_line' using errcode = 'P0001';
    end if;
  end if;
  return new;
end $$;
create trigger txn_prepare before insert on inventory_transaction
  for each row execute function txn_prepare();

create trigger txn_insert_only before update or delete on inventory_transaction
  for each row execute function reject_change('ledger_insert_only');

-- Keeps the running total and closes the baseline when the first batch posts.
create function txn_post() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  insert into vessel_stock as s (vessel_id, article_id, cans, liters, last_txn_at)
  values (new.vessel_id, new.article_id, new.quantity_cans, new.volume_liters, new.recorded_at)
  on conflict (vessel_id, article_id) do update
    set cans = s.cans + excluded.cans,
        liters = s.liters + excluded.liters,
        last_txn_at = greatest(s.last_txn_at, excluded.last_txn_at);
  if new.txn_type = 'baseline' and new.source <> 'review_match' then
    update vessel
       set baseline_captured_at = new.recorded_at, baseline_batch_id = new.client_batch_id
     where id = new.vessel_id and baseline_batch_id is null;
  end if;
  return new;
end $$;
create trigger txn_post after insert on inventory_transaction
  for each row execute function txn_post();

-- Each line received posts once: a receipt if the article is known, otherwise a held scan.
create function dn_line_post() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  note delivery_note;
begin
  if new.received_qty_cans = 0 then
    return new;
  end if;
  select * into strict note from delivery_note where id = new.delivery_note_id;
  if new.article_id is null then
    insert into unrecognised_scan (vessel_id, device_id, sync_session_id, client_scan_id, scan_kind,
      delivery_note_line_id, raw_article_number, quantity_cans, batch_number, recorded_at)
    values (note.vessel_id, note.device_id, note.sync_session_id, new.id, 'receipt',
      new.id, new.article_number, new.received_qty_cans, new.batch_number, note.confirmed_at);
  else
    insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, sync_session_id,
      device_id, quantity_cans, client_txn_id, batch_number, delivery_note_line_id, recorded_at)
    values (note.vessel_id, new.article_id, 'receipt', 'dn_scan', 'device', note.sync_session_id,
      note.device_id, new.received_qty_cans, new.id, new.batch_number, new.id, note.confirmed_at);
  end if;
  return new;
end $$;
create trigger dn_line_post after insert on delivery_note_line
  for each row execute function dn_line_post();
