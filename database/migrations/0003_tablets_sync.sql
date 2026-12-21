-- Domain 2: tablets, enrolment and sync (4 tables).

-- One-time code that binds a tablet to one vessel. 6 random digits; only a keyed hash is stored,
-- unique across the whole table whatever the status, so a clash is refused and the server draws
-- again. Who used a code, and when, is on device (enrolment_code_id, enrolled_at).
create table device_enrolment_code (
  id           uuid primary key default gen_random_uuid(),
  vessel_id    uuid not null references vessel,
  code_hash    text not null check (has_text(code_hash)),
  status       text not null default 'issued' check (status in ('issued', 'used', 'cancelled')),
  issued_by    uuid not null references app_user,
  issued_at    timestamptz not null default now(),
  expires_at   timestamptz not null default now() + interval '72 hours',
  cancelled_at timestamptz,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  constraint enrolment_code_hash_unique unique (code_hash),
  constraint code_expires_later check (expires_at > issued_at),
  constraint code_cancelled_when check ((status = 'cancelled') = (cancelled_at is not null))
);
create unique index code_one_open on device_enrolment_code (vessel_id) where status = 'issued';

-- Readable tablet names, TAB- and four digits, given at enrolment.
create sequence tablet_code_seq minvalue 1 maxvalue 9999 no cycle;

-- One registered tablet, enrolled once to one vessel. The key pair is its only credential.
create table device (
  id                  uuid primary key default gen_random_uuid(),
  vessel_id           uuid not null references vessel,
  enrolment_code_id   uuid not null unique references device_enrolment_code,
  tablet_code         text not null unique
                        default 'TAB-' || lpad(nextval('tablet_code_seq')::text, 4, '0')
                        check (tablet_code ~ '^TAB-[0-9]{4}$'),
  install_id          text not null unique check (has_text(install_id)),
  public_key          text not null unique check (has_text(public_key)),
  platform            text not null check (platform in ('android', 'ios')),
  model               text not null check (has_text(model)),
  model_supported     boolean not null,
  os_version          text not null,
  app_version         text not null,
  status              text not null default 'active' check (status in ('active', 'retired', 'revoked')),
  enrolled_at         timestamptz not null default now(),
  first_synced_at     timestamptz,
  retire_requested_at timestamptz,
  retired_at          timestamptz,
  revoked_at          timestamptz,
  revoke_reason       text check (has_text(revoke_reason)),
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now(),
  -- The target of every row a tablet uploads.
  constraint device_id_vessel unique (id, vessel_id),
  constraint device_retired_when check ((status = 'retired') = (retired_at is not null)),
  constraint device_revoked_when check ((status = 'revoked') = (revoked_at is not null)),
  constraint device_revoke_reason check ((revoked_at is null) = (revoke_reason is null))
);
create unique index device_one_active_per_vessel on device (vessel_id) where status = 'active';

create table sync_session (
  id                 uuid primary key default gen_random_uuid(),
  device_id          uuid not null,
  vessel_id          uuid not null,
  client_sync_id     uuid not null,
  status             text not null default 'in_progress' check (status in ('in_progress', 'succeeded', 'failed')),
  started_at         timestamptz not null default now(),
  completed_at       timestamptz,
  client_clock_at    timestamptz,
  events_received    integer not null default 0 check (events_received >= 0),
  events_applied     integer not null default 0 check (events_applied >= 0),
  events_duplicate   integer not null default 0 check (events_duplicate >= 0),
  events_quarantined integer not null default 0 check (events_quarantined >= 0),
  events_rejected    integer not null default 0 check (events_rejected >= 0),
  error_detail       jsonb,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  constraint sync_client_id unique (device_id, client_sync_id),
  constraint sync_device foreign key (device_id, vessel_id) references device (id, vessel_id),
  constraint sync_session_scope unique (id, device_id, vessel_id),
  constraint sync_completed_when check ((status = 'in_progress') = (completed_at is null)),
  constraint sync_succeeded_counts check (
    status <> 'succeeded'
    or (events_rejected = 0
        and events_applied + events_duplicate + events_quarantined = events_received))
);
create unique index sync_one_open on sync_session (device_id) where status = 'in_progress';

-- An uploaded event the server could not apply, held for an admin. A single event is never
-- rejected: anything that cannot be applied is held, invalid_payload being the catch-all.
create table quarantined_event (
  id              uuid primary key default gen_random_uuid(),
  vessel_id       uuid not null,
  device_id       uuid not null,
  sync_session_id uuid not null,
  client_event_id uuid not null,
  event_type      text not null check (event_type in ('checkin', 'item', 'adjustment', 'unknown')),
  payload         jsonb not null,
  error_code      text not null,
  error_detail    jsonb,
  status          text not null default 'open' check (status in ('open', 'resolved', 'dismissed')),
  resolved_by     uuid references app_user,
  resolved_at     timestamptz,
  resolution_note text check (has_text(resolution_note)),
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  constraint quarantined_client_id unique (device_id, client_event_id),
  constraint quarantined_device foreign key (device_id, vessel_id) references device (id, vessel_id),
  constraint quarantined_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint qe_error_code_check check (error_code in (
    'checkin_exists', 'dn_not_assigned_to_vessel', 'baseline_closed',
    'reason_required', 'invalid_quantity',
    'invalid_line_no',   -- a line number repeated in a check-in
    'invalid_payload')), -- catch-all: any event the server cannot apply
  constraint quarantined_closed_when check (
    (status = 'open') = (resolved_at is null)
    and (status = 'open') = (resolved_by is null)
    and (status = 'open') = (resolution_note is null))
);
create index quarantined_open_idx on quarantined_event (vessel_id) where status = 'open';

create trigger code_updated before update on device_enrolment_code for each row execute function set_updated_at();
create trigger device_updated before update on device for each row execute function set_updated_at();
create trigger sync_updated before update on sync_session for each row execute function set_updated_at();
create trigger quarantined_updated before update on quarantined_event for each row execute function set_updated_at();

-- A used or cancelled code is final. (Unused expired or cancelled codes are deleted by the daily
-- cleanup in 0010; a used code stays, because its device points at it.)
create trigger code_final before update on device_enrolment_code
  for each row when (old.status <> 'issued') execute function reject_change('code_final');

-- Only an active vessel can enrol a tablet, and only with a code issued for that vessel.
create function device_admit() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  if not exists (select from vessel where id = new.vessel_id and status = 'active') then
    raise exception 'vessel_inactive' using errcode = 'P0001';
  end if;
  if not exists (select from device_enrolment_code where id = new.enrolment_code_id and vessel_id = new.vessel_id) then
    raise exception 'code_other_vessel' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger device_admit before insert on device for each row execute function device_admit();

-- Tablet life: identity, vessel, code and name never change; end states are final; retirement is
-- requested once.
create function device_guard() returns trigger language plpgsql as $$
begin
  if old.status <> 'active' then
    raise exception 'device_final' using errcode = 'P0001';
  end if;
  if new.install_id <> old.install_id or new.public_key <> old.public_key
     or new.vessel_id <> old.vessel_id or new.enrolment_code_id <> old.enrolment_code_id
     or new.tablet_code <> old.tablet_code or new.enrolled_at <> old.enrolled_at then
    raise exception 'device_identity_fixed' using errcode = 'P0001';
  end if;
  if new.retire_requested_at is distinct from old.retire_requested_at
     and old.retire_requested_at is not null then
    raise exception 'device_retire_requested_once' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger device_guard before update on device for each row execute function device_guard();
create trigger device_no_delete before delete on device
  for each row execute function reject_change('device_final');

-- Closes whatever session the tablet left open.
create function fail_open_sync(p_device uuid, p_reason text) returns void language sql
security definer set search_path = public, pg_temp as $$
  update sync_session
     set status = 'failed', completed_at = now(), error_detail = jsonb_build_object('reason', p_reason)
   where device_id = p_device and status = 'in_progress'
$$;

-- Admits only an active tablet, for the vessel it was enrolled to. A repeated start inserts
-- nothing; a new start fails any session the tablet left open.
create function sync_admit() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  if exists (select from sync_session where device_id = new.device_id and client_sync_id = new.client_sync_id) then
    return null;
  end if;
  if not exists (select from device where id = new.device_id and vessel_id = new.vessel_id and status = 'active') then
    raise exception 'device_not_active' using errcode = 'P0001';
  end if;
  perform fail_open_sync(new.device_id, 'replaced_by_new_session');
  return new;
end $$;
create trigger sync_admit before insert on sync_session for each row execute function sync_admit();

-- A finished session is final, and its identity never changes.
create function sync_guard() returns trigger language plpgsql as $$
begin
  if old.status <> 'in_progress'
     or new.device_id <> old.device_id or new.vessel_id <> old.vessel_id
     or new.client_sync_id <> old.client_sync_id then
    raise exception 'sync_final' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger sync_guard before update on sync_session for each row execute function sync_guard();

-- A held event is kept exactly as sent, and a closed one is final.
create function quarantined_guard() returns trigger language plpgsql as $$
begin
  if old.status <> 'open' or new.payload <> old.payload or new.client_event_id <> old.client_event_id
     or new.vessel_id <> old.vessel_id or new.device_id <> old.device_id then
    raise exception 'quarantined_final' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger quarantined_guard before update on quarantined_event
  for each row execute function quarantined_guard();
