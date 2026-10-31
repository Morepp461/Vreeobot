create table if not exists public.attendance_seasons (
 id uuid primary key default gen_random_uuid(),
 guild_id text not null references public.guilds(guild_id) on delete cascade,
 season_number integer not null,
 name text not null,
 is_active boolean not null default true,
 created_at timestamptz not null default now(),
 unique(guild_id, season_number)
);
create unique index if not exists attendance_one_active_season_per_guild
 on public.attendance_seasons(guild_id) where is_active;
create table if not exists public.attendance_events (
 id uuid primary key default gen_random_uuid(),
 guild_id text not null references public.guilds(guild_id) on delete cascade,
 season_id uuid not null references public.attendance_seasons(id) on delete cascade,
 channel_id text not null, message_id text, message text not null,
 role_ids jsonb not null default '[]'::jsonb, created_by text not null,
 status text not null default 'OPEN' check(status in ('OPEN','CLOSED')),
 closes_at timestamptz not null, closed_at timestamptz,
 reminder_sent boolean not null default false, created_at timestamptz not null default now()
);
create index if not exists attendance_events_guild_created_idx on public.attendance_events(guild_id,created_at desc);
create index if not exists attendance_events_open_close_idx on public.attendance_events(status,closes_at);
create table if not exists public.attendance_event_members (
 id bigint generated always as identity primary key,
 event_id uuid not null references public.attendance_events(id) on delete cascade,
 discord_user_id text not null, nickname text not null, username text not null,
 role_ids jsonb not null default '[]'::jsonb, role_names jsonb not null default '[]'::jsonb,
 created_at timestamptz not null default now(), unique(event_id,discord_user_id)
);
create index if not exists attendance_event_members_user_idx on public.attendance_event_members(discord_user_id,event_id);
alter table public.absences
 add column if not exists event_id uuid references public.attendance_events(id) on delete cascade,
 add column if not exists season_id uuid references public.attendance_seasons(id) on delete cascade;
create unique index if not exists absences_event_member_uq on public.absences(event_id,discord_user_id) where event_id is not null;
create index if not exists absences_season_event_idx on public.absences(season_id,event_id);
alter table public.guild_configs
 add column if not exists target_role_ids jsonb not null default '[]'::jsonb,
 add column if not exists attendance_season_number integer not null default 1;
update public.guild_configs set target_role_ids=jsonb_build_array(target_role_id)
 where target_role_id is not null and target_role_id<>'' and target_role_ids='[]'::jsonb;
alter table public.attendance_seasons enable row level security;
alter table public.attendance_events enable row level security;
alter table public.attendance_event_members enable row level security;
grant all on public.attendance_seasons,public.attendance_events,public.attendance_event_members,public.absences,public.guild_configs to service_role;
revoke all on public.attendance_seasons,public.attendance_events,public.attendance_event_members from anon,authenticated;
