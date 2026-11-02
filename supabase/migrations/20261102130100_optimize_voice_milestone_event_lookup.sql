drop index if exists public.community_member_events_voice_idx;
create index community_member_events_voice_idx
  on public.community_member_events (guild_id, occurred_at)
  where event_type in ('voice_start', 'voice_heartbeat', 'voice_end');