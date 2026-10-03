create table if not exists public.millionaire_questions (
  id uuid primary key default gen_random_uuid(),
  guild_id text null references public.guilds(guild_id) on delete cascade,
  category text not null check (category in ('f1','motogp','football','lore')),
  level smallint not null check (level between 1 and 20),
  question text not null,
  options jsonb not null,
  correct_index smallint not null check (correct_index >= 0),
  explanation text not null default '',
  source_url text null,
  enabled boolean not null default true,
  created_by text null,
  updated_by text null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check (jsonb_typeof(options) = 'array' and jsonb_array_length(options) >= 4),
  check (correct_index < jsonb_array_length(options))
);

create table if not exists public.millionaire_question_history (
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  user_id text not null,
  level smallint not null check (level between 1 and 20),
  question_id uuid not null references public.millionaire_questions(id) on delete cascade,
  seen_at timestamptz not null default now(),
  primary key (guild_id, user_id, level, question_id)
);

create table if not exists public.millionaire_runs (
  id uuid primary key default gen_random_uuid(),
  guild_id text not null references public.guilds(guild_id) on delete cascade,
  user_id text not null,
  mode text not null check (mode in ('mixed','f1','motogp','football')),
  current_level smallint not null default 1 check (current_level between 1 and 20),
  current_question_id uuid null references public.millionaire_questions(id) on delete set null,
  checkpoint_level smallint not null default 0 check (checkpoint_level in (0,5,10,15)),
  current_prize bigint not null default 0 check (current_prize between 0 and 1000000000),
  status text not null default 'active' check (status in ('active','won','lost','abandoned')),
  lifelines jsonb not null default '{"fifty_fifty":true,"hint":true,"switch":true}'::jsonb,
  used_question_ids jsonb not null default '[]'::jsonb,
  category_plan jsonb not null default '[]'::jsonb,
  started_at timestamptz not null default now(),
  finished_at timestamptz null
);

create index if not exists millionaire_questions_lookup_idx on public.millionaire_questions (category, level, enabled, guild_id);
create index if not exists millionaire_history_user_level_idx on public.millionaire_question_history (guild_id, user_id, level);
create index if not exists millionaire_runs_leaderboard_idx on public.millionaire_runs (guild_id, user_id, status, current_prize);

alter table public.millionaire_questions enable row level security;
alter table public.millionaire_question_history enable row level security;
alter table public.millionaire_runs enable row level security;

drop policy if exists millionaire_questions_no_client on public.millionaire_questions;
create policy millionaire_questions_no_client on public.millionaire_questions for all to anon, authenticated using (false) with check (false);
drop policy if exists millionaire_history_no_client on public.millionaire_question_history;
create policy millionaire_history_no_client on public.millionaire_question_history for all to anon, authenticated using (false) with check (false);
drop policy if exists millionaire_runs_no_client on public.millionaire_runs;
create policy millionaire_runs_no_client on public.millionaire_runs for all to anon, authenticated using (false) with check (false);