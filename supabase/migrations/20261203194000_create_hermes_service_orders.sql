-- Paid service fulfillment: one durable order per provider/order ID.
create table if not exists public.hermes_service_orders (
    id uuid primary key default gen_random_uuid(),
    provider text not null,
    external_order_id text not null,
    payment_event_id uuid references public.hermes_sales_events(id),
    service_id uuid not null references public.hermes_services(id),
    external_product_id text not null,
    customer_email text,
    amount numeric(12,2),
    currency text not null default 'BRL',
    status text not null default 'awaiting_brief'
        check (status in ('awaiting_brief','ready_for_execution','in_progress','validation_required','completed','delivered','payment_reversed','cancelled')),
    briefing text,
    execution_notes text,
    deliverable jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (provider, external_order_id)
);

create index if not exists idx_hermes_service_orders_status_created
    on public.hermes_service_orders(status, created_at desc);
create index if not exists idx_hermes_service_orders_service
    on public.hermes_service_orders(service_id);

alter table public.hermes_service_orders enable row level security;
