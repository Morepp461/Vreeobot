-- Apply this migration to the Vreeobot Supabase project only.
-- Do not apply it to the VML Supabase project.
-- Vreeobot keeps its own delivery ledger so webhook retries are idempotent.

create table if not exists public.discord_delivery_log (
  event_id uuid primary key,
  event_type text not null,
  status text not null default 'processing'
    check (status in ('processing', 'sent', 'failed', 'skipped')),
  attempts integer not null default 1
    check (attempts >= 0),
  target text,
  last_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  sent_at timestamptz
);

create index if not exists discord_delivery_log_status_updated_idx
  on public.discord_delivery_log (status, updated_at);

alter table public.discord_delivery_log enable row level security;

revoke all on table public.discord_delivery_log from anon, authenticated;
grant all on table public.discord_delivery_log to service_role;

comment on table public.discord_delivery_log is
  'Vreeobot-local idempotency and delivery status ledger for VML webhook events. This table belongs to the Vreeobot Supabase project, not VML.';
