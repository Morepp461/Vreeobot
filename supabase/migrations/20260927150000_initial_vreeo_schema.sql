-- VreeoBot Supabase phase 2 schema
-- No legacy data is inserted here. This migration only creates the target schema.
-- Google Sheets remains the source of truth until the migration runner is validated.

create table if not exists public.guilds (
  guild_id text primary key,
  name text,
  created_at timestamptz not null default now()
);

create table if not exists public.seasons (
  id uuid primary key default gen_random_uuid(),
  season_number integer not null unique,
  created_at timestamptz not null default now()
);

create table if not exists public.members (
  discord_user_id text primary key,
  member_id text,
  name text not null,
  role text,
  team_name text,
  category text,
  status text,
  updated_at timestamptz not null default now()
);
create unique index if not exists members_member_id_uq on public.members(member_id) where member_id is not null and member_id <> '';

create table if not exists public.teams (
  id uuid primary key default gen_random_uuid(),
  team_key text not null unique,
  name text not null,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

create table if not exists public.drivers (
  id uuid primary key default gen_random_uuid(),
  driver_key text not null unique,
  current_name text not null,
  discord_user_id text references public.members(discord_user_id) on delete set null,
  team_id uuid references public.teams(id) on delete set null,
  division text,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.guild_seasons (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  season_id uuid not null references public.seasons(id) on delete cascade,
  current_round integer,
  primary key (guild_id, season_id)
);

create table if not exists public.races (
  race_id text primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  season_id uuid references public.seasons(id) on delete set null,
  round integer not null,
  circuit text not null,
  division text not null,
  fastest_lap_driver_id uuid references public.drivers(id) on delete set null,
  fastest_lap_time text,
  pole_driver_id uuid references public.drivers(id) on delete set null,
  pole_time text,
  driver_of_the_day_id uuid references public.drivers(id) on delete set null,
  source_filename text,
  import_hash text,
  imported_at timestamptz,
  created_at timestamptz not null default now(),
  unique (guild_id, season_id, round, division)
);
create index if not exists races_guild_season_round_idx on public.races(guild_id, season_id, round);

create table if not exists public.race_results (
  id bigint generated always as identity primary key,
  race_id text not null references public.races(race_id) on delete cascade,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  season_id uuid references public.seasons(id) on delete set null,
  round integer not null,
  circuit text,
  pos integer,
  driver_number text,
  driver_id uuid references public.drivers(id) on delete set null,
  driver_name text not null,
  team_id uuid references public.teams(id) on delete set null,
  team_name text,
  grid integer,
  time text,
  gap text,
  status text not null default 'FINISHED',
  tyres text,
  division text not null
);
create unique index if not exists race_results_race_driver_uq on public.race_results(race_id, lower(driver_name));
create index if not exists race_results_driver_idx on public.race_results(driver_id, season_id);
create index if not exists race_results_season_round_idx on public.race_results(season_id, round);

create table if not exists public.sessions (
  session_id text primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  season_id uuid references public.seasons(id) on delete set null,
  round integer not null,
  circuit text not null,
  session_type text not null,
  division text not null,
  fastest_lap_driver_id uuid references public.drivers(id) on delete set null,
  fastest_lap_time text,
  pole_driver_id uuid references public.drivers(id) on delete set null,
  pole_time text,
  source_filename text,
  import_hash text,
  imported_at timestamptz,
  created_at timestamptz not null default now(),
  unique (guild_id, season_id, round, session_type, division)
);
create index if not exists sessions_guild_season_round_idx on public.sessions(guild_id, season_id, round);

create table if not exists public.session_results (
  id bigint generated always as identity primary key,
  session_id text not null references public.sessions(session_id) on delete cascade,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  season_id uuid references public.seasons(id) on delete set null,
  round integer not null,
  circuit text,
  session_type text not null,
  division text not null,
  pos integer,
  driver_number text,
  driver_id uuid references public.drivers(id) on delete set null,
  driver_name text not null,
  team_id uuid references public.teams(id) on delete set null,
  team_name text,
  grid integer,
  time text,
  gap text,
  status text,
  tyres text
);
create unique index if not exists session_results_session_driver_uq on public.session_results(session_id, lower(driver_name));

create table if not exists public.season_scoring (
  season_id uuid primary key references public.seasons(id) on delete cascade,
  grand_prix_points jsonb not null,
  sprint_points jsonb not null,
  fastest_lap_bonus integer not null default 0,
  pole_bonus integer not null default 2
);

create table if not exists public.development_configs (
  season_id uuid primary key references public.seasons(id) on delete cascade,
  balancing_open boolean not null default false,
  current_period integer not null default 1,
  team_cap numeric not null default 80,
  driver_cap numeric not null default 55,
  updated_at timestamptz not null default now()
);

create table if not exists public.development_targets (
  id uuid primary key default gen_random_uuid(),
  season_id uuid not null references public.seasons(id) on delete cascade,
  target_type text not null,
  target_key text not null,
  target_name text not null,
  division text,
  team_name text,
  dev_points numeric not null default 0,
  used_points numeric not null default 0,
  available_points numeric generated always as (dev_points - used_points) stored,
  overall_skill numeric,
  raw_snapshot jsonb,
  unique(season_id, target_type, target_key)
);

create table if not exists public.development_skills (
  id bigint generated always as identity primary key,
  target_id uuid not null references public.development_targets(id) on delete cascade,
  skill_name text not null,
  category text,
  initial_value numeric,
  final_value numeric,
  source_row integer,
  unique(target_id, skill_name, category)
);

create table if not exists public.development_history (
  id bigint generated always as identity primary key,
  season_id uuid references public.seasons(id) on delete set null,
  period integer,
  event_timestamp timestamptz,
  scope text,
  target text,
  category text,
  item text,
  amount numeric,
  before_value numeric,
  after_value numeric,
  user_id text,
  user_name text
);

create table if not exists public.development_audit_log (
  id bigint generated always as identity primary key,
  event_timestamp timestamptz,
  action text,
  actor_id text,
  actor_name text,
  scope text,
  target text,
  details jsonb
);

create table if not exists public.season_archive (
  id bigint generated always as identity primary key,
  season_id uuid references public.seasons(id) on delete set null,
  archived_at timestamptz,
  record_type text,
  rank integer,
  team_name text,
  driver_name text,
  total_upgrade numeric
);

create table if not exists public.hall_of_fame (
  id bigint generated always as identity primary key,
  season_id uuid references public.seasons(id) on delete set null,
  record_type text,
  rank integer,
  team_name text,
  driver_name text,
  total_upgrade numeric,
  source text,
  recorded_at timestamptz
);

create table if not exists public.licenses (
  driver_id uuid primary key references public.drivers(id) on delete cascade,
  license_tier text,
  points numeric,
  raw_snapshot jsonb,
  updated_at timestamptz not null default now()
);

create table if not exists public.market_profiles (
  driver_id uuid primary key references public.drivers(id) on delete cascade,
  license_tier text,
  contract text,
  performance numeric,
  overall_skill numeric,
  achievement numeric,
  activity numeric,
  license_score numeric,
  contract_score numeric,
  mv_score numeric,
  market_value numeric,
  previous_market_value numeric,
  mv_change numeric,
  mv_adjustment numeric not null default 0,
  raw_snapshot jsonb,
  updated_at timestamptz not null default now()
);

create table if not exists public.market_updates (
  id bigint generated always as identity primary key,
  driver_id uuid references public.drivers(id) on delete set null,
  season_id uuid references public.seasons(id) on delete set null,
  source_type text not null,
  source_id text,
  previous_market_value numeric,
  new_market_value numeric,
  adjustment numeric,
  created_at timestamptz not null default now()
);

create table if not exists public.absences (
  id bigint generated always as identity primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  absen_day text,
  attendance_date date,
  attendance_time time,
  nickname text,
  username text,
  discord_user_id text,
  role_name text
);
create index if not exists absences_guild_date_idx on public.absences(guild_id, attendance_date);

create table if not exists public.guild_configs (
  guild_id text primary key references public.guilds(guild_id) on delete cascade,
  absen_channel_id text,
  target_role_id text,
  reminder_hour integer,
  reminder_minute integer,
  reminder_enabled boolean,
  absen_message text,
  current_round integer,
  highlight_channel_id text,
  onboarding_enabled boolean,
  onboarding_message text,
  updated_at timestamptz not null default now()
);

create table if not exists public.autoreact_configs (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  channel_id text not null,
  emojis jsonb not null default '[]'::jsonb,
  primary key (guild_id, channel_id)
);

create table if not exists public.calendar (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  round integer not null,
  circuit text,
  primary key (guild_id, round)
);

create table if not exists public.highlight_configs (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  channel_id text primary key,
  threshold integer
);

create table if not exists public.ticket_configs (
  guild_id text primary key references public.guilds(guild_id) on delete cascade,
  ticket_channel_id text
);

create table if not exists public.ticket_categories (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  category text not null,
  emoji text,
  primary key (guild_id, category)
);

create table if not exists public.ticket_category_roles (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  category text not null,
  role_id text not null,
  primary key (guild_id, category, role_id),
  foreign key (guild_id, category) references public.ticket_categories(guild_id, category) on delete cascade
);

create table if not exists public.ticket_logs (
  id bigint generated always as identity primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  thread_id text not null,
  category text,
  opened_by_id text,
  opened_by text,
  opened_at timestamptz,
  closed_by_id text,
  closed_by text,
  closed_at timestamptz,
  unique(guild_id, thread_id)
);

create table if not exists public.paddock_configs (
  guild_id text primary key references public.guilds(guild_id) on delete cascade,
  fia_channel_id text,
  news_channel_id text
);

create table if not exists public.paddock_channels (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  channel_id text not null,
  direction text not null,
  label text,
  enabled boolean not null default true,
  primary key (guild_id, channel_id, direction)
);

create table if not exists public.paddock_stories (
  story_id text primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  source_type text,
  source_channel_id text,
  source_message_id text,
  team_name text,
  title text,
  body text,
  has_image boolean not null default false,
  status text,
  created_at timestamptz,
  published_at timestamptz
);

create table if not exists public.race_news_logs (
  id bigint generated always as identity primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  race_id text,
  session_id text,
  story_type text not null,
  published_at timestamptz,
  message_ids jsonb,
  channel_ids jsonb
);

create table if not exists public.race_news_queue (
  id bigint generated always as identity primary key,
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  source_id text,
  story_type text,
  article jsonb not null,
  queued_at timestamptz not null default now()
);

create table if not exists public.spy_states (
  user_id text primary key,
  next_available timestamptz,
  cooldown_days integer,
  last_target text,
  daily_count integer not null default 0,
  count_date date
);

create index if not exists market_profiles_mv_idx on public.market_profiles(market_value desc);
create index if not exists development_history_target_idx on public.development_history(target, season_id);
create index if not exists news_queue_guild_time_idx on public.race_news_queue(guild_id, queued_at);
create index if not exists news_logs_guild_time_idx on public.race_news_logs(guild_id, published_at);

-- Backend-only database: keep public Data API roles closed until explicit API policies are designed.
alter default privileges in schema public revoke all on tables from anon, authenticated;
alter default privileges in schema public revoke all on sequences from anon, authenticated;

do $$
declare
  t text;
begin
  foreach t in array array[
    'guilds','seasons','members','teams','drivers','guild_seasons','races','race_results',
    'sessions','session_results','season_scoring','development_configs','development_targets',
    'development_skills','development_history','development_audit_log','season_archive',
    'hall_of_fame','licenses','market_profiles','market_updates','absences','guild_configs',
    'autoreact_configs','calendar','highlight_configs','ticket_configs','ticket_categories',
    'ticket_category_roles','ticket_logs','paddock_configs','paddock_channels','paddock_stories',
    'race_news_logs','race_news_queue','spy_states'
  ] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('grant all on table public.%I to service_role', t);
  end loop;
end $$;
