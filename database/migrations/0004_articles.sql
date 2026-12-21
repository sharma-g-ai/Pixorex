-- Domain 3: article master (1 table). Never deleted; the number never changes; a PPG Admin edits
-- and retires articles, and a retired article still matches scans. Liters only.

create table article (
  id                 uuid primary key default gen_random_uuid(),
  article_number     text not null unique check (article_number ~ '^[0-9]{5,8}$'),
  product_name       text not null check (btrim(product_name) <> ''), -- = the article description
  item_class         text not null default 'paint' check (item_class in ('paint', 'misc')),
  shade              text,
  component_type     text check (component_type in ('base', 'hardener', 'thinner', 'set', 'other')),
  unit_volume_liters numeric(10, 3) check (unit_volume_liters > 0), -- null for misc items
  status             text not null default 'active' check (status in ('active', 'retired')),
  retired_at         timestamptz,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  constraint article_retired_when check ((status = 'retired') = (retired_at is not null))
);

-- retired_at is set on retirement and cleared if the article is made active again.
create function article_status_dates() returns trigger language plpgsql as $$
begin
  if new.status = 'retired' and (tg_op = 'INSERT' or old.status <> 'retired') then
    new.retired_at := now();
  elsif new.status = 'active' then
    new.retired_at := null;
  end if;
  return new;
end $$;
create trigger article_status_dates before insert or update on article
  for each row execute function article_status_dates();

create function article_number_fixed() returns trigger language plpgsql as $$
begin
  if new.article_number <> old.article_number then
    raise exception 'article_number_fixed' using errcode = 'P0001';
  end if;
  return new;
end $$;
create trigger article_number_fixed before update on article
  for each row execute function article_number_fixed();

create trigger article_updated before update on article for each row execute function set_updated_at();
create trigger article_no_delete before delete on article
  for each row execute function reject_change('article_never_deleted');
