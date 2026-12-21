-- Domain 6: audit (1 table), partitioned by month. A row outside every partition is refused.
-- Each entry names the vessel and customer it is about, so a Customer Admin sees only their own
-- vessels' entries; customer-level entries have a customer and no vessel.

create table audit_log (
  id              uuid not null default gen_random_uuid(),
  occurred_at     timestamptz not null default now(),
  actor_type      text not null check (actor_type in ('user', 'device', 'system')),
  actor_user_id   uuid references app_user,
  actor_device_id uuid references device,
  vessel_id       uuid references vessel,
  customer_id     uuid references customer,
  category        text not null check (category in ('users', 'customers_vessels', 'devices', 'articles', 'delivery_notes', 'inventory', 'sync')),
  action          text not null check (has_text(action)),
  entity_type     text,
  entity_id       text,
  summary         text not null check (has_text(summary)),
  details         jsonb not null default '{}',
  primary key (occurred_at, id),
  constraint audit_actor check (
    (actor_type = 'user' and actor_user_id is not null and actor_device_id is null)
    or (actor_type = 'device' and actor_device_id is not null and vessel_id is not null and actor_user_id is null)
    or (actor_type = 'system' and actor_user_id is null and actor_device_id is null))
) partition by range (occurred_at);
create index audit_vessel_idx on audit_log (vessel_id, occurred_at desc);
create index audit_customer_idx on audit_log (customer_id, occurred_at desc);

create trigger audit_insert_only before update or delete on audit_log
  for each row execute function reject_change('audit_insert_only');

-- Safe to re-run. Creates the current month plus the months ahead; schedule it monthly.
create function ensure_audit_log_partitions(months_ahead integer default 17) returns integer
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  first_day date := date_trunc('month', now())::date;
  from_day date;
  part text;
  added integer := 0;
begin
  for i in 0 .. months_ahead loop
    from_day := first_day + make_interval(months => i);
    part := 'audit_log_' || to_char(from_day, 'YYYY_MM');
    if to_regclass(part) is null then
      execute format('create table %I partition of audit_log for values from (%L) to (%L)',
                     part, from_day, (from_day + interval '1 month')::date);
      added := added + 1;
    end if;
  end loop;
  return added;
end $$;

select ensure_audit_log_partitions();

-- The one place the database writes an audit row. The customer comes from the vessel unless a
-- customer-level entry names it.
create function write_audit(p_actor_type text, p_user uuid, p_device uuid, p_vessel uuid, p_category text,
                            p_action text, p_entity_type text, p_entity_id uuid, p_summary text,
                            p_details jsonb default '{}', p_customer uuid default null) returns void
language sql security definer set search_path = public, pg_temp as $$
  insert into audit_log (actor_type, actor_user_id, actor_device_id, vessel_id, customer_id, category, action,
                         entity_type, entity_id, summary, details)
  values (p_actor_type, p_user, p_device, p_vessel,
          coalesce(p_customer, (select customer_id from vessel where id = p_vessel)),
          p_category, p_action, p_entity_type, p_entity_id::text, p_summary, p_details)
$$;

-- Tablet events the database decides itself: a finished sync, and retiring after the final one.
create function sync_finished() returns trigger language plpgsql
security definer set search_path = public, pg_temp as $$
begin
  perform write_audit('device', null, new.device_id, new.vessel_id, 'sync', 'sync_' || new.status,
                      'sync_session', new.id,
                      format('Sync %s: %s of %s events applied.', new.status, new.events_applied, new.events_received));
  if new.status = 'succeeded' then
    update vessel set last_synced_at = new.completed_at where id = new.vessel_id;
    update device set first_synced_at = coalesce(first_synced_at, new.completed_at) where id = new.device_id;
    update device set status = 'retired', retired_at = now()
     where id = new.device_id and retire_requested_at is not null;
    if found then
      perform write_audit('device', null, new.device_id, new.vessel_id, 'devices', 'device_retired',
                          'device', new.device_id, 'Tablet retired after its final sync.');
    end if;
  end if;
  return new;
end $$;
create trigger sync_finished after update of status on sync_session
  for each row when (new.status <> 'in_progress') execute function sync_finished();
