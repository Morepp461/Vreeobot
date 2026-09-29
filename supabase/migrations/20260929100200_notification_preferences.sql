create table if not exists public.notification_preferences (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  user_id text not null,
  race_results boolean not null default false,
  championship boolean not null default false,
  market boolean not null default false,
  paddock boolean not null default false,
  schedule boolean not null default false,
  last_race_key text,
  last_market_key text,
  last_paddock_key text,
  last_schedule_key text,
  updated_at timestamptz not null default now(),
  primary key (guild_id, user_id)
);

create index if not exists notification_preferences_guild_idx
  on public.notification_preferences(guild_id);

alter table public.notification_preferences enable row level security;
grant all on table public.notification_preferences to service_role;