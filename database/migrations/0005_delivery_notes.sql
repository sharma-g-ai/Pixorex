-- Domain 4: delivery notes (3 tables). The server owns the note; the tablet owns the check-in, so
-- the work on board is two events in two tables: the check-in and its tally lines. Check-ins are
-- insert-only; a correction after confirming is a stock adjustment (FR-13).

-- One delivery note from the ERP, written by the server only. Unassigned (vessel_id null) means
-- flagged for an admin. Whether a note is unassigned, assigned or checked in is read from vessel_id
-- and its check-in row, not stored.
create table delivery_note (
  id                  uuid primary key default gen_random_uuid(),
  dn_number           text not null unique
                        check (dn_number <> '' and dn_number = regexp_replace(upper(dn_number), '\s', '', 'g')),
  dn_date             date,
  customer_reference  text,
  imo_on_note         text check (imo_on_note is null or (imo_on_note <> '' and imo_on_note = clean_imo(imo_on_note))),
  vessel_name_on_note text,
  extracted_json      jsonb not null check (jsonb_typeof(extracted_json) = 'object'),
  note_lines          jsonb not null check (jsonb_typeof(note_lines) = 'array'), -- expected lines read from the PDF
  document_key        text not null unique,                                       -- object storage key of the PDF
  document_sha256     text not null check (document_sha256 ~ '^[0-9a-f]{64}$'),
  vessel_id           uuid references vessel,
  assigned_by         uuid references app_user,
  assigned_at         timestamptz,
  created_at          timestamptz not null default now(),                         -- arrived from the ERP
  updated_at          timestamptz not null default now(),
  constraint dn_id_vessel unique (id, vessel_id),
  constraint dn_assigned_together check ((vessel_id is null) = (assigned_at is null))
);
create index dn_flagged on delivery_note (created_at) where vessel_id is null; -- unassigned = flagged
create index dn_for_vessel on delivery_note (vessel_id) where vessel_id is not null;

-- The check-in event: one tablet check-in of one note.
create table delivery_note_checkin (
  id               uuid primary key default gen_random_uuid(),
  delivery_note_id uuid not null unique,                   -- one check-in per note
  vessel_id        uuid not null,
  device_id        uuid not null,
  sync_session_id  uuid not null,
  started_at       timestamptz not null,                   -- tablet clock
  completed_at     timestamptz not null,
  created_at       timestamptz not null default now(),     -- server clock
  constraint checkin_completed_after_started check (completed_at >= started_at),
  constraint checkin_note foreign key (delivery_note_id, vessel_id) references delivery_note (id, vessel_id),
  constraint checkin_device foreign key (device_id, vessel_id) references device (id, vessel_id),
  constraint checkin_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id)
);
create index checkin_vessel_idx on delivery_note_checkin (vessel_id);

-- The tally: one counted line of a check-in.
create table delivery_note_checkin_line (
  checkin_id   uuid not null references delivery_note_checkin,
  line_no      integer not null check (line_no > 0),
  article_id   uuid references article,                    -- null = not in the master list
  note_qty     integer check (note_qty > 0),               -- from the note's note_lines; null = not on the note
  received_qty integer not null check (received_qty >= 0),
  result       text generated always as (case
                 when note_qty is null then 'not_on_note'
                 when received_qty = 0 then 'not_received'
                 when received_qty < note_qty then 'short'
                 when received_qty > note_qty then 'over'
                 else 'matched' end) stored,
  reason       text,
  batch_number text,
  primary key (checkin_id, line_no),
  constraint checkin_line_unlisted_received check (note_qty is not null or received_qty > 0),
  constraint checkin_line_reason check (note_qty is not distinct from received_qty or nullif(btrim(reason), '') is not null)
);
create index checkin_line_article_idx on delivery_note_checkin_line (article_id);

create trigger dn_updated before update on delivery_note for each row execute function set_updated_at();

-- The note's number, PDF and scan never change; once checked in, its vessel cannot change either.
create function dn_guard() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  if new.dn_number <> old.dn_number or new.document_key <> old.document_key
     or new.document_sha256 <> old.document_sha256 or new.extracted_json <> old.extracted_json
     or new.note_lines <> old.note_lines or new.created_at <> old.created_at then
    raise exception 'delivery_note_fixed' using errcode = 'P0001';
  end if;
  if new.vessel_id is distinct from old.vessel_id
     and exists (select from delivery_note_checkin where delivery_note_id = old.id) then
    raise exception 'note_checked_in' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger dn_guard before update on delivery_note for each row execute function dn_guard();

create trigger checkin_insert_only before update or delete on delivery_note_checkin
  for each row execute function reject_change('checkin_insert_only');
create trigger checkin_line_insert_only before update or delete on delivery_note_checkin_line
  for each row execute function reject_change('checkin_insert_only');
