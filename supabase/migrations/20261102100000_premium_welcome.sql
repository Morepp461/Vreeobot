alter table public.welcome_configs
    add column if not exists welcome_text text,
    add column if not exists embed_title text,
    add column if not exists embed_description text,
    add column if not exists guide_channels jsonb not null default '[]'::jsonb;

comment on column public.welcome_configs.guide_channels is
    'Ordered channel guide entries rendered as Discord channel mentions by Vreeobot.';
