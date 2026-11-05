# VML Discord notification receiver

Vreeobot receives signed VML events through the existing aiohttp service.

## Endpoint

- Method: POST
- Path: /webhooks/vml
- Public URL: https://<RAILWAY_PUBLIC_DOMAIN>/webhooks/vml
- Health check remains available at /health.

The receiver validates the HMAC-SHA256 signature against the exact raw request body. It also checks the source, event ID, and event header. A persistent `discord_delivery_log` row in the **Vreeobot Supabase project** makes repeated webhook requests idempotent.

## Database boundary

VML and Vreeobot are independent applications and must keep separate Supabase projects.

- VML owns its outbox and member notification data in the VML Supabase project.
- Vreeobot owns its delivery ledger (`discord_delivery_log`) in the Vreeobot Supabase project.
- VML sends signed webhook messages to Vreeobot. Vreeobot does not query or write VML tables.
- Never point Vreeobot's `SUPABASE_URL` at the VML project.

Apply `database/migrations/202611060001_vml_discord_delivery_log.sql` to the **Vreeobot Supabase project only**. This creates the local idempotency ledger required by the receiver. Do not apply this migration to VML's database.

## Railway environment

Set these variables on the existing Vreeobot worker:

- `VML_WEBHOOK_SECRET`: shared HMAC secret. It must exactly match Vercel's `DISCORD_BOT_WEBHOOK_SECRET`.
- `VML_DISPATCH_SECRET`: same value as Vercel's `DISCORD_DISPATCH_SECRET`; used by the bot's 30-second outbox poller.
- `VML_DISPATCH_URL`: optional; defaults to https://vreeo-monoposto-league.vercel.app/api/discord/dispatch.
- `SUPABASE_URL`: Vreeobot's own Supabase project URL.
- `SUPABASE_SERVICE_ROLE_KEY`: server-only service-role key belonging to the same Vreeobot Supabase project, never a public/browser key.
- `VML_SITE_URL`: optional; defaults to https://vreeo-monoposto-league.vercel.app.

The four channel IDs supplied by the VML owner are defaults in the receiver. They can be overridden with:

- `VML_ANNOUNCEMENT_CHANNEL_ID`
- `VML_SCHEDULE_CHANNEL_ID`
- `VML_RESULTS_CHANNEL_ID`
- `VML_SYSTEM_LOGS_CHANNEL_ID`

## Vercel environment

Set these server-only variables on the VML project:

- `DISCORD_BOT_WEBHOOK_URL`: https://<RAILWAY_PUBLIC_DOMAIN>/webhooks/vml
- `DISCORD_BOT_WEBHOOK_SECRET`: same value as Railway `VML_WEBHOOK_SECRET`.
- `DISCORD_DISPATCH_SECRET`: separate high-entropy secret used only to authorize the VML dispatch endpoint.
- `DISCORD_DISPATCH_NOT_BEFORE`: ISO-8601 timestamp marking the activation boundary.

Set the cutoff only after Railway and Vercel are configured and the receiver is healthy. Events created before the cutoff are intentionally excluded from dispatch, preventing the historical outbox backlog from being replayed.

## Routing

| Event | Destination |
|---|---|
| Driver registered, playoff closed, champion crowned | Announcement channel |
| Full schedule updated, match rescheduled | Schedule channel |
| Match result, playoff result, round completed | Result channel |
| New member notification | DM to the Discord account linked through VML OAuth2 |
| Standings changed | Consolidated; no separate channel post |

Every newly inserted member_notifications row becomes a personal outbox event. The receiver resolves the recipient by the Supabase Auth user ID in member_profiles.user_id, then reads the verified Discord ID from member_profiles.discord_id. It never uses display names or Discord usernames to select a DM recipient.

Schedule creation and match rescheduling also create personal schedule notifications for the affected drivers. A missing or ambiguous Discord identity is skipped and recorded in the System Logs channel; it is never redirected to a public channel.

## Deployment notes

The receiver is added to the existing cogs/web_dashboard.py aiohttp app, so it uses the existing Railway worker and port. Do not run a second aiohttp server on a separate port. The bot also polls the VML dispatch endpoint every 30 seconds so social, registration, and other member notifications are delivered even when the original UI action does not invoke dispatch directly.

The VML database migration creates the VML outbox and notification triggers. The separate Vreeobot migration creates only Vreeobot's delivery ledger. Apply each migration to its own project's database. Existing notifications and old outbox rows are not backfilled.
