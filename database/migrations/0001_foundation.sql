-- Shared pieces every other file reuses. Target: PostgreSQL 16 or later.

do $$
begin
  if not exists (select from pg_roles where rolname = 'seastock_api') then
    create role seastock_api nologin;
  end if;
  if not exists (select from pg_roles where rolname = 'seastock_tablet') then
    create role seastock_tablet nologin;
  end if;
end $$;

-- Keeps updated_at current on every mutable table.
create function set_updated_at() returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;

-- Refuses a change to anything insert-only or final. TG_ARGV[0] names the rule.
create function reject_change() returns trigger language plpgsql as $$
begin
  raise exception '%', coalesce(TG_ARGV[0], 'insert_only') using errcode = 'P0001';
end $$;

-- Not blank after trimming.
create function has_text(value text) returns boolean language sql immutable as $$
  select btrim(value) <> ''
$$;

-- The one clean form of an IMO number (Data Models v5): upper case, with spaces, punctuation and an
-- "IMO" prefix removed, so "IMO 9074729" and "9074729" are the same vessel. No check-digit rule,
-- because IMO formatting is inconsistent. The vessel check, the delivery note intake and the API
-- all use this function, so the rule lives in one place.
create function clean_imo(value text) returns text language sql immutable as $$
  select regexp_replace(upper(value), '^IMO|[^A-Z0-9]', '', 'g')
$$;
