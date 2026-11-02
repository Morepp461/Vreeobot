ALTER TABLE public.community_milestone_settings
    ADD COLUMN IF NOT EXISTS lifetime_role_ids jsonb NOT NULL DEFAULT '{}'::jsonb;
