create extension if not exists pgcrypto;

create table if not exists public.automod_rules (
  id uuid primary key default gen_random_uuid(),
  guild_id text not null,
  name text not null,
  enabled boolean not null default true,
  trigger_type text not null check (trigger_type in ('keyword','regex','invite','mention_spam')),
  pattern text not null default '',
  action text not null check (action in ('delete','warn','timeout','kick','ban')),
  duration_seconds integer,
  channel_ids jsonb not null default '[]'::jsonb,
  role_exemptions jsonb not null default '[]'::jsonb,
  channel_exemptions jsonb not null default '[]'::jsonb,
  created_by text not null,
  updated_by text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (guild_id, name)
);

create index if not exists automod_rules_guild_enabled_idx
  on public.automod_rules (guild_id, enabled);

alter table public.automod_rules enable row level security;
