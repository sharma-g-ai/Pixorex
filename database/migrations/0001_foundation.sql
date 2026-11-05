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

-- Same rule as isValidImo in web/src/data/queries.ts: 7 digits, weights 7 to 2, last digit is the check.
create function is_valid_imo(imo text) returns boolean language sql immutable as $$
  select case when imo ~ '^[0-9]{7}$' then
    (select sum(substr(imo, i, 1)::int * (8 - i)) % 10 from generate_series(1, 6) as i)
      = substr(imo, 7, 1)::int
  else false end
$$;

-- Not blank after trimming.
create function has_text(value text) returns boolean language sql immutable as $$
  select btrim(value) <> ''
$$;
