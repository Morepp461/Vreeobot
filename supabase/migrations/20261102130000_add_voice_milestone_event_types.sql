alter table public.community_member_events
  drop constraint if exists community_member_events_event_type_check;

alter table public.community_member_events
  add constraint community_member_events_event_type_check
  check (event_type in ('join', 'leave', 'voice_start', 'voice_heartbeat', 'voice_end'));