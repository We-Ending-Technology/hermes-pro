-- Protected delivery for Kiwify ebooks. Buyer email is stored only as an HMAC fingerprint.
create table if not exists public.hermes_ebook_delivery_products (
    id uuid primary key default gen_random_uuid(),
    hermes_product_id uuid not null references public.hermes_products(id) on delete restrict,
    provider text not null default 'kiwify',
    external_product_id text not null,
    slug text not null unique,
    title text not null,
    storage_bucket text not null,
    storage_path text not null,
    enabled boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (provider, external_product_id)
);

create table if not exists public.hermes_ebook_access (
    id uuid primary key default gen_random_uuid(),
    provider text not null,
    external_order_id text not null,
    external_product_id text not null,
    customer_email_hash text,
    status text not null check (status in ('active', 'refunded', 'chargeback')),
    last_event_type text not null,
    approved_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (provider, external_order_id)
);

create index if not exists idx_hermes_ebook_access_lookup
    on public.hermes_ebook_access(provider, external_product_id, customer_email_hash, status);

create table if not exists public.hermes_ebook_download_tokens (
    id uuid primary key default gen_random_uuid(),
    purchase_id uuid not null references public.hermes_ebook_access(id) on delete cascade,
    token_hash text not null unique,
    expires_at timestamptz not null,
    used_at timestamptz,
    created_at timestamptz not null default now()
);

create index if not exists idx_hermes_ebook_download_token_expiry
    on public.hermes_ebook_download_tokens(expires_at) where used_at is null;

alter table public.hermes_ebook_delivery_products enable row level security;
alter table public.hermes_ebook_access enable row level security;
alter table public.hermes_ebook_download_tokens enable row level security;

revoke all on public.hermes_ebook_delivery_products from anon, authenticated;
revoke all on public.hermes_ebook_access from anon, authenticated;
revoke all on public.hermes_ebook_download_tokens from anon, authenticated;
grant all on public.hermes_ebook_delivery_products to service_role;
grant all on public.hermes_ebook_access to service_role;
grant all on public.hermes_ebook_download_tokens to service_role;

insert into public.hermes_ebook_delivery_products (
    hermes_product_id, provider, external_product_id, slug, title, storage_bucket, storage_path, enabled
)
values (
    'ac5b03ac-f953-41d1-b175-7efc9e1ebf77',
    'kiwify',
    '5d26c440-e1e8-11f1-86ee-cd8ca2b32ea2',
    'gestao-inteligente-de-estoque',
    'Gestão Inteligente de Estoque',
    'ebooks',
    'ac5b03ac-f953-41d1-b175-7efc9e1ebf77/gest-o-inteligente-de-estoque/ebook.pdf',
    true
)
on conflict (provider, external_product_id) do update set
    hermes_product_id = excluded.hermes_product_id,
    slug = excluded.slug,
    title = excluded.title,
    storage_bucket = excluded.storage_bucket,
    storage_path = excluded.storage_path,
    enabled = excluded.enabled,
    updated_at = now();
