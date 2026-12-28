create table if not exists public.hermes_youtube_connections (
    id uuid primary key default gen_random_uuid(),
    google_email text not null unique,
    channel_id text not null,
    channel_title text,
    refresh_token_encrypted text not null,
    granted_scopes text[] not null default '{}',
    status text not null default 'connected'
        check (status in ('connected', 'disconnected', 'needs_reauth')),
    connected_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

alter table public.hermes_youtube_connections enable row level security;
revoke all privileges on table public.hermes_youtube_connections from anon, authenticated;
grant all privileges on table public.hermes_youtube_connections to service_role;

comment on table public.hermes_youtube_connections is
'Server-only YouTube OAuth connections. Refresh tokens are encrypted before storage; no public client access is granted.';
