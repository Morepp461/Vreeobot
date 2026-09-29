create extension if not exists pgcrypto;

create table if not exists public.custom_commands (
  id uuid primary key default gen_random_uuid(),
  guild_id text not null,
  trigger text not null,
  response text not null,
  enabled boolean not null default true,
  delete_trigger boolean not null default false,
  allowed_channel_ids jsonb not null default '[]'::jsonb,
  allowed_role_ids jsonb not null default '[]'::jsonb,
  cooldown_seconds integer not null default 0 check (cooldown_seconds between 0 and 86400),
  created_by text not null,
  updated_by text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique(guild_id, trigger)
);
create index if not exists custom_commands_guild_enabled_idx on public.custom_commands(guild_id, enabled);
alter table public.custom_commands enable row level security;
