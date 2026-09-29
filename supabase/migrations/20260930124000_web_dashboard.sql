create extension if not exists pgcrypto;
create table if not exists public.dashboard_configs (
 guild_id text primary key,
 title text not null default 'Vreeobot Dashboard',
 description text not null default '',
 accent text not null default '#5865F2',
 widgets jsonb not null default '["wiki","activity","commands"]'::jsonb,
 access_token_hash text not null,
 enabled boolean not null default true,
 updated_by text not null,
 updated_at timestamptz not null default now()
);
alter table public.dashboard_configs enable row level security;
create index if not exists dashboard_configs_enabled_idx on public.dashboard_configs(guild_id,enabled);
