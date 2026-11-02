insert into public.community_milestone_activity_daily (
  guild_id, day, user_id, message_count, hour_counts, channel_counts, updated_at
)
select
  guild_id, day, user_id, message_count, hour_counts, channel_counts, updated_at
from public.community_member_activity_daily
on conflict (guild_id, day, user_id) do nothing;
