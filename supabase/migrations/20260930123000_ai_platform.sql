create extension if not exists pgcrypto;

create table if not exists public.ai_settings (
 guild_id text primary key,
 enabled boolean not null default true,
 onboarding_enabled boolean not null default false,
 brain_enabled boolean not null default true,
 updated_by text not null,
 updated_at timestamptz not null default now()
);
create table if not exists public.ai_agents (
 id uuid primary key default gen_random_uuid(),
 guild_id text not null,
 name text not null,
 description text not null default '',
 instructions text not null,
 knowledge jsonb not null default '[]'::jsonb,
 actions jsonb not null default '["reply"]'::jsonb,
 trigger_mode text not null default 'manual',
 channel_ids jsonb not null default '[]'::jsonb,
 enabled boolean not null default true,
 created_by text not null,
 created_at timestamptz not null default now(),
 updated_at timestamptz not null default now(),
 unique(guild_id,name)
);
create index if not exists ai_agents_guild_enabled_idx on public.ai_agents(guild_id,enabled);
alter table public.ai_settings enable row level security;
alter table public.ai_agents enable row level security;
