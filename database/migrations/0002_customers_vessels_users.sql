-- Domain 1: customers, vessels and users (4 tables).
-- Customers and the first users are seeded with a migration from PPG's lists, not imported.

create table customer (
  id            uuid primary key default gen_random_uuid(),
  customer_code text not null unique check (has_text(customer_code)),
  name          text not null check (has_text(name)),
  -- A label and filter only; it gives no access scope.
  region        text not null check (region in ('EMEA', 'APAC', 'USCA')),
  status        text not null default 'active' check (status in ('active', 'inactive')),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- vessel.id is the key every other table uses. The IMO number is a separate attribute: required,
-- never blank, unique, and stored in its one clean form.
create table vessel (
  id                   uuid primary key default gen_random_uuid(),
  customer_id          uuid not null references customer,
  imo_number           text not null unique,
  name                 text not null check (has_text(name)),
  status               text not null default 'active' check (status in ('active', 'inactive')),
  baseline_captured_at timestamptz,
  baseline_batch_id    uuid,
  last_synced_at       timestamptz,
  auth_subject         text unique,
  password_changed_at  timestamptz,
  last_sign_in_at      timestamptz,
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now(),
  constraint vessel_imo_clean check (imo_number = clean_imo(imo_number)),
  constraint vessel_imo_not_blank check (imo_number <> ''),
  constraint vessel_baseline_together
    check ((baseline_captured_at is null) = (baseline_batch_id is null))
);
create index vessel_customer_idx on vessel (customer_id);

create function vessel_customer_fixed() returns trigger language plpgsql as $$
begin
  if new.customer_id <> old.customer_id then
    raise exception 'vessel_customer_fixed' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger vessel_customer_fixed before update on vessel
  for each row execute function vessel_customer_fixed();

-- People only: PPG Admins and Customer Admins. Sign-in lives in SeaStock's Keycloak, which the API
-- matches to this row by e-mail (unique, lower case).
create table app_user (
  id              uuid primary key default gen_random_uuid(),
  role            text not null check (role in ('ppg_admin', 'customer_admin')),
  customer_id     uuid references customer,
  email           text not null unique check (has_text(email) and email = lower(email)),
  full_name       text not null check (has_text(full_name)),
  job_title       text,
  status          text not null default 'invited' check (status in ('invited', 'active', 'disabled')),
  last_sign_in_at timestamptz,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  constraint app_user_role_customer
    check ((role = 'ppg_admin') = (customer_id is null))
);
create index app_user_customer_idx on app_user (customer_id);

create table invite (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references app_user,
  token_hash  text not null unique check (has_text(token_hash)),
  status      text not null default 'pending' check (status in ('pending', 'accepted', 'expired', 'cancelled')),
  expires_at  timestamptz not null,
  accepted_at timestamptz,
  created_by  uuid references app_user,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  constraint invite_expires_later check (expires_at > created_at),
  constraint invite_accepted_when check ((status = 'accepted') = (accepted_at is not null))
);
create unique index invite_one_pending on invite (user_id) where status = 'pending';

create trigger customer_updated before update on customer for each row execute function set_updated_at();
create trigger vessel_updated before update on vessel for each row execute function set_updated_at();
create trigger app_user_updated before update on app_user for each row execute function set_updated_at();
create trigger invite_updated before update on invite for each row execute function set_updated_at();
