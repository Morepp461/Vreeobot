alter table public.development_configs
  add column if not exists premio_team_cap numeric,
  add column if not exists zwei_team_cap numeric;

update public.development_configs
set
  premio_team_cap = coalesce(premio_team_cap, team_cap, 80),
  zwei_team_cap = coalesce(zwei_team_cap, team_cap, 80)
where premio_team_cap is null or zwei_team_cap is null;

alter table public.development_configs
  alter column premio_team_cap set default 80,
  alter column zwei_team_cap set default 80;

alter table public.development_configs
  alter column premio_team_cap set not null,
  alter column zwei_team_cap set not null;
