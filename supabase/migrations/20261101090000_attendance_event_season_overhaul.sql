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
grant usage, select on sequence public.attendance_event_members_id_seq, public.absences_id_seq to service_role;
revoke all on public.attendance_seasons,public.attendance_events,public.attendance_event_members from anon,authenticated;


-- Atomic check-in: the database verifies eligibility, event state and deadline
-- in the same statement that inserts the attendance row.
create or replace function public.attendance_checkin(
  p_event_id uuid,
  p_discord_user_id text,
  p_nickname text,
  p_username text
) returns text
language plpgsql
security invoker
set search_path = public
as $$
declare
  inserted_id bigint;
begin
  insert into public.absences (
    guild_id, event_id, season_id, absen_day, attendance_date, attendance_time,
    nickname, username, discord_user_id, role_name
  )
  select
    e.guild_id, e.id, e.season_id, e.id::text,
    timezone('Asia/Jakarta', now())::date,
    timezone('Asia/Jakarta', now())::time,
    p_nickname, p_username, p_discord_user_id,
    coalesce((
      select string_agg(r.role_name, ', ')
      from jsonb_array_elements_text(m.role_names) as r(role_name)
    ), '-')
  from public.attendance_events e
  join public.attendance_event_members m on m.event_id = e.id
  where e.id = p_event_id
    and e.status = 'OPEN'
    and e.closes_at > now()
    and m.discord_user_id = p_discord_user_id
  on conflict (event_id, discord_user_id) where event_id is not null do nothing
  returning id into inserted_id;

  if inserted_id is not null then
    return 'success';
  end if;
  if exists (
    select 1 from public.absences
    where event_id = p_event_id and discord_user_id = p_discord_user_id
  ) then
    return 'duplicate';
  end if;
  if exists (
    select 1 from public.attendance_events
    where id = p_event_id and status = 'OPEN' and closes_at > now()
  ) then
    return 'not_eligible';
  end if;
  return 'closed';
end;
$$;

revoke all on function public.attendance_checkin(uuid, text, text, text) from public, anon, authenticated;
grant execute on function public.attendance_checkin(uuid, text, text, text) to service_role;
