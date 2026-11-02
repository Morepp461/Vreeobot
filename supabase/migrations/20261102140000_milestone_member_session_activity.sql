create table if not exists public.community_milestone_activity_daily (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  day date not null,
  user_id text not null,
  message_count bigint not null default 0,
  hour_counts jsonb not null default '{}'::jsonb,
  channel_counts jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now(),
  primary key (guild_id, day, user_id)
);

create index if not exists community_milestone_activity_daily_user_idx
  on public.community_milestone_activity_daily (guild_id, user_id, day);

alter table public.community_milestone_activity_daily enable row level security;
revoke all on public.community_milestone_activity_daily from anon, authenticated;
grant all on public.community_milestone_activity_daily to service_role;
