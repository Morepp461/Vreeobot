create extension if not exists pgcrypto;

create table if not exists public.welcome_configs (
 guild_id text primary key,
 channel_id text,
 message text not null default 'Selamat datang {user} di {server}!',
 dm_message text,
 role_ids jsonb not null default '[]'::jsonb,
 enabled boolean not null default true,
 updated_by text not null,
 updated_at timestamptz not null default now()
);
create table if not exists public.custom_embeds (
 id uuid primary key default gen_random_uuid(),
 guild_id text not null,
 name text not null,
 payload jsonb not null default '{}'::jsonb,
 created_by text not null,
 updated_by text not null,
 created_at timestamptz not null default now(),
 updated_at timestamptz not null default now(),
 unique(guild_id,name)
);
create table if not exists public.polls (
 id uuid primary key default gen_random_uuid(),
 guild_id text not null,
 channel_id text not null,
 message_id text,
 question text not null,
 options jsonb not null default '[]'::jsonb,
 poll_type text not null default 'single',
 anonymous boolean not null default false,
 ends_at timestamptz,
 closed boolean not null default false,
 created_by text not null,
 created_at timestamptz not null default now()
);
create table if not exists public.poll_votes (
 poll_id uuid not null references public.polls(id) on delete cascade,
 user_id text not null,
 option_index integer not null,
 created_at timestamptz not null default now(),
 primary key(poll_id,user_id,option_index)
);
create index if not exists polls_guild_idx on public.polls(guild_id,created_at desc);
create index if not exists poll_votes_poll_idx on public.poll_votes(poll_id);
alter table public.welcome_configs enable row level security;
alter table public.custom_embeds enable row level security;
alter table public.polls enable row level security;
alter table public.poll_votes enable row level security;
