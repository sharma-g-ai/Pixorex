-- Domain 4: delivery notes (2 tables). Both are insert-only; a correction is a stock adjustment.

create table delivery_note (
  id                  uuid primary key default gen_random_uuid(),
  vessel_id           uuid not null,
  device_id           uuid not null,
  sync_session_id     uuid not null,
  client_dn_id        uuid not null,
  dn_number           text not null check (has_text(dn_number)),
  dn_number_key       text generated always as (upper(btrim(dn_number))) stored,
  dn_date             date,
  imo_on_note         text,
  vessel_name_on_note text,
  customer_reference  text,
  imo_check           text not null check (imo_check in ('match', 'mismatch', 'not_read')),
  extracted_json      jsonb not null default '{}' check (jsonb_typeof(extracted_json) = 'object'),
  captured_at         timestamptz not null,
  confirmed_at        timestamptz not null,
  received_at         timestamptz not null default now(),
  created_at          timestamptz not null default now(),
  constraint dn_client_id unique (device_id, client_dn_id),
  constraint dn_number_per_vessel unique (vessel_id, dn_number_key),
  constraint dn_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint dn_confirmed_after_captured check (confirmed_at >= captured_at)
);
create index dn_imo_review_idx on delivery_note (vessel_id) where imo_check <> 'match';

create table delivery_note_line (
  id                uuid primary key default gen_random_uuid(),
  delivery_note_id  uuid not null references delivery_note,
  line_no           integer not null check (line_no > 0),
  article_number    text not null check (has_text(article_number)),
  article_id        uuid references article,
  note_qty_cans     integer check (note_qty_cans > 0),
  received_qty_cans integer not null check (received_qty_cans >= 0),
  result            text generated always as (
    case
      when note_qty_cans is null then 'not_on_note'
      when received_qty_cans = 0 then 'not_received'
      when received_qty_cans = note_qty_cans then 'matched'
      when received_qty_cans < note_qty_cans then 'short'
      else 'over'
    end) stored,
  reason            text check (has_text(reason)),
  batch_number      text,
  created_at        timestamptz not null default now(),
  constraint dn_line_no unique (delivery_note_id, line_no),
  constraint dn_line_unlisted_received check (note_qty_cans is not null or received_qty_cans > 0),
  constraint dn_line_reason check (received_qty_cans is not distinct from note_qty_cans or reason is not null)
);

-- The IMO is checked, never used to choose the vessel. The server clock stamps the receipt.
create function dn_stamp() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
declare
  digits text := regexp_replace(coalesce(new.imo_on_note, ''), '[^0-9]', '', 'g');
begin
  new.received_at := now();
  new.imo_check := case
    when digits = '' then 'not_read'
    when digits = (select imo_number from vessel where id = new.vessel_id) then 'match'
    else 'mismatch'
  end;
  return new;
end $$;
create trigger dn_stamp before insert on delivery_note for each row execute function dn_stamp();

-- Exact lookup only; no match on product or shade (FR-02 is deferred).
create function dn_line_match_article() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  new.article_id := (select id from article where article_number = new.article_number);
  return new;
end $$;
create trigger dn_line_match_article before insert on delivery_note_line
  for each row execute function dn_line_match_article();

create trigger dn_insert_only before update or delete on delivery_note
  for each row execute function reject_change('delivery_note_insert_only');
create trigger dn_line_insert_only before update or delete on delivery_note_line
  for each row execute function reject_change('delivery_note_insert_only');
