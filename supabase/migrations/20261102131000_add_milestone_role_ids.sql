alter table public.community_milestone_settings
  add column if not exists milestone_role_ids jsonb not null default '{}'::jsonb;
