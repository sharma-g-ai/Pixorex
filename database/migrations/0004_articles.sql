-- Domain 3: article master (1 table). The list only grows: never retired, never deleted.

create table article (
  id                 uuid primary key default gen_random_uuid(),
  article_number     text not null unique check (article_number ~ '^[0-9]{6}$'),
  product_name       text not null check (has_text(product_name)),
  shade              text,
  product_type       text not null check (product_type in ('1K', '2K')),
  component_type     text not null check (component_type in ('1K', 'base', 'hardener')),
  pack_size          text not null check (has_text(pack_size)),
  unit_volume_liters numeric(10, 3) not null check (unit_volume_liters > 0),
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  constraint article_component_fits_type check (
    (product_type = '1K' and component_type = '1K')
    or (product_type = '2K' and component_type in ('base', 'hardener')))
);

create trigger article_updated before update on article for each row execute function set_updated_at();
create trigger article_no_delete before delete on article
  for each row execute function reject_change('article_never_deleted');
