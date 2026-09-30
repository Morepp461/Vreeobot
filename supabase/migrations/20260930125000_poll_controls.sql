alter table public.polls
    add column if not exists allowed_role_id text,
    add column if not exists results_public boolean not null default true;
