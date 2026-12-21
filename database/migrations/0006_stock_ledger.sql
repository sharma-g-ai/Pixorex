-- Domain 5: stock ledger (3 tables). Every movement is one insert-only row; a mistake is corrected
-- by a new adjustment. Liters are a snapshot at posting; misc items carry cans and null liters.

-- A scanned or counted item whose article number is not in the master list. The only place an
-- unknown article number is held. Not counted in stock until a PPG Admin matches it.
create table unrecognised_scan (
  id                 uuid primary key default gen_random_uuid(),
  vessel_id          uuid not null,
  device_id          uuid not null,
  sync_session_id    uuid not null,
  client_scan_id     uuid not null,
  scan_kind          text not null check (scan_kind in ('receipt', 'consumption', 'baseline')),
  checkin_id         uuid,
  line_no            integer,
  raw_article_number text not null check (has_text(raw_article_number)),
  raw_label_json     jsonb not null default '{}' check (jsonb_typeof(raw_label_json) = 'object'),
  quantity_cans      integer not null check (quantity_cans > 0),
  client_batch_id    uuid,
  batch_number       text,
  recorded_at        timestamptz not null,                 -- tablet clock
  status             text not null default 'open' check (status in ('open', 'matched')),
  matched_article_id uuid references article,
  matched_by         uuid references app_user,
  matched_at         timestamptz,
  created_at         timestamptz not null default now(),   -- server clock
  updated_at         timestamptz not null default now(),
  constraint scan_client_id unique (device_id, client_scan_id),
  constraint scan_device foreign key (device_id, vessel_id) references device (id, vessel_id),
  constraint scan_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint scan_checkin_line foreign key (checkin_id, line_no)
    references delivery_note_checkin_line (checkin_id, line_no),
  constraint scan_line_once unique (checkin_id, line_no),
  constraint scan_line_both check ((checkin_id is null) = (line_no is null)),
  constraint scan_receipt_line check ((scan_kind = 'receipt') = (checkin_id is not null)),
  constraint scan_matched_when check (
    (status = 'matched') = (matched_article_id is not null)
    and (status = 'matched') = (matched_by is not null)
    and (status = 'matched') = (matched_at is not null))
);
create index scan_open_idx on unrecognised_scan (vessel_id) where status = 'open';

create table inventory_transaction (
  id                   uuid primary key default gen_random_uuid(),
  vessel_id            uuid not null references vessel,
  article_id           uuid not null references article,
  txn_type             text not null check (txn_type in ('receipt', 'baseline', 'consumption', 'adjustment')),
  source               text not null check (source in ('checkin', 'label_scan', 'manual_entry', 'manual_adjustment', 'review_match')),
  origin               text not null check (origin in ('device', 'portal')),
  sync_session_id      uuid,
  device_id            uuid,
  quantity_cans        integer not null check (quantity_cans <> 0),
  unit_volume_liters   numeric(10, 3),                     -- copied from the article at posting; null for misc items
  volume_liters        numeric(12, 3) generated always as (quantity_cans * unit_volume_liters) stored,
  client_txn_id        uuid,
  client_batch_id      uuid,
  batch_number         text,
  reason               text check (has_text(reason)),
  checkin_id           uuid,
  checkin_line_no      integer,
  unrecognised_scan_id uuid references unrecognised_scan,
  recorded_by          uuid references app_user,
  recorded_at          timestamptz not null,               -- when the movement happened
  created_at           timestamptz not null default now(), -- when the server saved it
  constraint txn_client_id unique (device_id, client_txn_id),
  constraint txn_device foreign key (device_id, vessel_id) references device (id, vessel_id),
  constraint txn_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint txn_checkin_line_fk foreign key (checkin_id, checkin_line_no)
    references delivery_note_checkin_line (checkin_id, line_no),
  constraint txn_checkin_both check ((checkin_id is null) = (checkin_line_no is null)),
  constraint txn_origin check (
    (origin = 'device' and sync_session_id is not null and device_id is not null and recorded_by is null)
    or (origin = 'portal' and sync_session_id is null and device_id is null and recorded_by is not null)),
  constraint txn_type_rules check (
    (txn_type = 'receipt' and quantity_cans > 0 and checkin_id is not null
       and source in ('checkin', 'review_match'))
    or (txn_type = 'baseline' and quantity_cans > 0 and checkin_id is null
       and source in ('label_scan', 'manual_entry', 'review_match')
       and (client_batch_id is not null or unrecognised_scan_id is not null))
    or (txn_type = 'consumption' and quantity_cans < 0 and checkin_id is null
       and source in ('label_scan', 'manual_entry', 'review_match'))
    or (txn_type = 'adjustment' and checkin_id is null
       and source = 'manual_adjustment' and reason is not null)),
  constraint txn_review_match check ((source = 'review_match') = (unrecognised_scan_id is not null))
);
create unique index txn_one_per_line on inventory_transaction (checkin_id, checkin_line_no)
  where checkin_id is not null;
create unique index txn_scan_posts_once on inventory_transaction (unrecognised_scan_id)
  where unrecognised_scan_id is not null;
create index txn_vessel_time_idx on inventory_transaction (vessel_id, recorded_at desc);
create index txn_article_idx on inventory_transaction (article_id);

create table vessel_stock (
  vessel_id   uuid not null references vessel,
  article_id  uuid not null references article,
  cans        integer not null default 0,
  liters      numeric(14, 3),                              -- null for misc items
  last_txn_at timestamptz not null,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  primary key (vessel_id, article_id)
);
create index vessel_stock_negative_idx on vessel_stock (vessel_id) where cans < 0;

create trigger scan_updated before update on unrecognised_scan for each row execute function set_updated_at();
create trigger stock_updated before update on vessel_stock for each row execute function set_updated_at();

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

-- Copies the article's unit volume (the liters snapshot). A receipt must agree with its check-in
-- line. Once the first baseline has posted, a baseline from another batch is refused.
create function txn_prepare() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  line record;
  closed_batch uuid;
begin
  select unit_volume_liters into strict new.unit_volume_liters from article where id = new.article_id;
  -- Without a line, txn_type_rules refuses the receipt.
  if new.txn_type = 'receipt' and new.checkin_id is not null then
    select l.received_qty, l.article_id, c.vessel_id into strict line
      from delivery_note_checkin_line l join delivery_note_checkin c on c.id = l.checkin_id
     where l.checkin_id = new.checkin_id and l.line_no = new.checkin_line_no;
    if line.vessel_id <> new.vessel_id or line.received_qty <> new.quantity_cans
       or (new.unrecognised_scan_id is null and line.article_id is distinct from new.article_id) then
      raise exception 'receipt_differs_from_line' using errcode = 'P0001';
    end if;
  end if;
  if new.txn_type = 'baseline' and new.source <> 'review_match' then
    select baseline_batch_id into closed_batch from vessel where id = new.vessel_id;
    if closed_batch is not null and closed_batch <> new.client_batch_id then
      raise exception 'baseline_closed' using errcode = 'P0001';
    end if;
  end if;
  return new;
end $$;
create trigger txn_prepare before insert on inventory_transaction
  for each row execute function txn_prepare();

create trigger txn_insert_only before update or delete on inventory_transaction
  for each row execute function reject_change('ledger_insert_only');

-- Keeps the running total, and sets the baseline when the first batch posts. Liters stay null
-- while every row of the article had none (misc items); otherwise rows without liters count as 0.
create function txn_post() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  insert into vessel_stock as s (vessel_id, article_id, cans, liters, last_txn_at)
  values (new.vessel_id, new.article_id, new.quantity_cans, new.volume_liters, new.recorded_at)
  on conflict (vessel_id, article_id) do update
    set cans = s.cans + excluded.cans,
        liters = case when s.liters is null and excluded.liters is null then null
                      else coalesce(s.liters, 0) + coalesce(excluded.liters, 0) end,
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
