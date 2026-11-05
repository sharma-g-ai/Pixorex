-- Domain 2: tablets, enrolment and sync (5 tables).

create table device (
  id                  uuid primary key default gen_random_uuid(),
  install_id          text not null unique check (has_text(install_id)),
  public_key          text not null unique check (has_text(public_key)),
  credential_hash     text not null unique check (has_text(credential_hash)),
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
  constraint device_retired_when check ((status = 'retired') = (retired_at is not null)),
  constraint device_revoked_when check ((status = 'revoked') = (revoked_at is not null)),
  constraint device_revoke_reason check ((revoked_at is null) = (revoke_reason is null))
);

create table device_enrolment_code (
  id                uuid primary key default gen_random_uuid(),
  vessel_id         uuid not null references vessel,
  code_hash         text not null unique check (has_text(code_hash)),
  status            text not null default 'issued' check (status in ('issued', 'used', 'cancelled')),
  issued_by         uuid not null references app_user,
  issued_at         timestamptz not null default now(),
  expires_at        timestamptz not null default now() + interval '72 hours',
  used_at           timestamptz,
  used_by_device_id uuid unique references device,
  cancelled_at      timestamptz,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  constraint code_expires_later check (expires_at > issued_at),
  constraint code_used_when check ((status = 'used') = (used_at is not null)),
  constraint code_used_by_when check ((status = 'used') = (used_by_device_id is not null)),
  constraint code_cancelled_when check ((status = 'cancelled') = (cancelled_at is not null))
);
create unique index code_one_open on device_enrolment_code (vessel_id) where status = 'issued';

create table vessel_device_assignment (
  id                uuid primary key default gen_random_uuid(),
  vessel_id         uuid not null references vessel,
  device_id         uuid not null unique references device,
  enrolment_code_id uuid not null unique references device_enrolment_code,
  assigned_at       timestamptz not null default now(),
  unassigned_at     timestamptz,
  unassign_reason   text check (unassign_reason in ('device_retired', 'device_revoked')),
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  constraint assignment_ended_when check ((unassigned_at is null) = (unassign_reason is null)),
  -- The target of every row a tablet uploads.
  constraint assignment_device_vessel unique (device_id, vessel_id)
);
create unique index assignment_one_active on vessel_device_assignment (vessel_id) where unassigned_at is null;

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
  constraint sync_enrolment foreign key (device_id, vessel_id)
    references vessel_device_assignment (device_id, vessel_id),
  constraint sync_session_scope unique (id, device_id, vessel_id),
  constraint sync_completed_when check ((status = 'in_progress') = (completed_at is null)),
  constraint sync_succeeded_counts check (
    status <> 'succeeded'
    or (events_rejected = 0
        and events_applied + events_duplicate + events_quarantined = events_received))
);
create unique index sync_one_open on sync_session (device_id) where status = 'in_progress';

create table quarantined_event (
  id              uuid primary key default gen_random_uuid(),
  vessel_id       uuid not null,
  device_id       uuid not null,
  sync_session_id uuid not null,
  client_event_id uuid not null,
  event_type      text not null check (event_type in ('delivery_note', 'item', 'adjustment', 'unknown')),
  payload         jsonb not null check (jsonb_typeof(payload) = 'object'),
  error_code      text not null check (has_text(error_code)),
  error_detail    text,
  status          text not null default 'open' check (status in ('open', 'resolved', 'dismissed')),
  resolved_by     uuid references app_user,
  resolved_at     timestamptz,
  resolution_note text check (has_text(resolution_note)),
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  constraint quarantined_client_id unique (device_id, client_event_id),
  constraint quarantined_session foreign key (sync_session_id, device_id, vessel_id)
    references sync_session (id, device_id, vessel_id),
  constraint quarantined_closed_when check (
    (status = 'open') = (resolved_at is null)
    and (status = 'open') = (resolved_by is null)
    and (status = 'open') = (resolution_note is null))
);
create index quarantined_open_idx on quarantined_event (vessel_id) where status = 'open';

create trigger device_updated before update on device for each row execute function set_updated_at();
create trigger code_updated before update on device_enrolment_code for each row execute function set_updated_at();
create trigger assignment_updated before update on vessel_device_assignment for each row execute function set_updated_at();
create trigger sync_updated before update on sync_session for each row execute function set_updated_at();
create trigger quarantined_updated before update on quarantined_event for each row execute function set_updated_at();

-- Tablet life: install ID and key never change, end states are final, retirement is requested once.
create function device_guard() returns trigger language plpgsql as $$
begin
  if old.status <> 'active' then
    raise exception 'device_final' using errcode = 'P0001';
  end if;
  if new.install_id <> old.install_id or new.public_key <> old.public_key then
    raise exception 'device_identity_fixed' using errcode = 'P0001';
  end if;
  if new.retire_requested_at is distinct from old.retire_requested_at
     and old.retire_requested_at is not null then
    raise exception 'device_retire_requested_once' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger device_guard before update on device for each row execute function device_guard();

-- Either end state ends the tablet's assignment.
create function device_end_assignment() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  update vessel_device_assignment
     set unassigned_at = now(),
         unassign_reason = case new.status when 'retired' then 'device_retired' else 'device_revoked' end
   where device_id = new.id and unassigned_at is null;
  return new;
end $$;
create trigger device_end_assignment after update of status on device
  for each row when (new.status <> 'active') execute function device_end_assignment();

-- A used or cancelled code is final.
create trigger code_final before update on device_enrolment_code
  for each row when (old.status <> 'issued') execute function reject_change('code_final');

-- Only an active tablet on an active vessel, with a code issued for that vessel.
create function assignment_admit() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  if not exists (select from device where id = new.device_id and status = 'active') then
    raise exception 'device_not_active' using errcode = 'P0001';
  end if;
  if not exists (select from vessel where id = new.vessel_id and status = 'active') then
    raise exception 'vessel_inactive' using errcode = 'P0001';
  end if;
  if not exists (select from device_enrolment_code where id = new.enrolment_code_id and vessel_id = new.vessel_id) then
    raise exception 'code_other_vessel' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger assignment_admit before insert on vessel_device_assignment
  for each row execute function assignment_admit();

-- Vessel, tablet, code and start never change, and an ended assignment never reopens.
create function assignment_guard() returns trigger language plpgsql as $$
begin
  if new.vessel_id <> old.vessel_id or new.device_id <> old.device_id
     or new.enrolment_code_id <> old.enrolment_code_id or new.assigned_at <> old.assigned_at
     or old.unassigned_at is not null then
    raise exception 'assignment_fixed' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger assignment_guard before update on vessel_device_assignment
  for each row execute function assignment_guard();
create trigger assignment_no_delete before delete on vessel_device_assignment
  for each row execute function reject_change('assignment_fixed');

-- Closes whatever session the tablet left open.
create function fail_open_sync(p_device uuid, p_reason text) returns void language sql
security definer set search_path = public, pg_temp as $$
  update sync_session
     set status = 'failed', completed_at = now(), error_detail = jsonb_build_object('reason', p_reason)
   where device_id = p_device and status = 'in_progress'
$$;

-- Admits only an active tablet on its active assignment. A repeated start inserts nothing;
-- a new start fails any session the tablet left open.
create function sync_admit() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  if exists (select from sync_session where device_id = new.device_id and client_sync_id = new.client_sync_id) then
    return null;
  end if;
  if not exists (
    select from device d
    join vessel_device_assignment a on a.device_id = d.id
    where d.id = new.device_id and d.status = 'active'
      and a.vessel_id = new.vessel_id and a.unassigned_at is null) then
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
