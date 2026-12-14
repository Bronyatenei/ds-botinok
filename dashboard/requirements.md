# Requirements

## User-facing

- Discord OAuth2 login.
- Show only Discord guilds where the user has Administrator or Manage Guild.
- Select an active guild.
- Configure default notification channel.
- Configure per-streamer Twitch login, embed color, optional notification role, optional live role and Discord member.
- Add, edit and remove tracked streamers.
- Validate Twitch login through Twitch Helix before saving.
- Preview online/offline embeds with green/red indicator.
- Explain missing bot permissions and save errors clearly.

## Bot behavior

- On stream start, post an embed with `🟢` and optionally mention the configured notification role.
- While live, assign the configured live role to the configured Discord member.
- On stream end, edit the embed with `🔴` and remove the live role.
- Dashboard settings are synchronized over authenticated HTTPS polling; no inbound HTTP endpoint is added to the bot server.
- Existing slash commands remain available for recovery and compatibility.

## Security

- No application secrets in Git or browser bundles.
- Server-side session and OAuth token storage only.
- Single-use OAuth state, CSRF/origin validation, rate limiting, input validation and permission re-check on every mutation.
- Audit log excludes tokens and message bodies.
- Bot sync endpoint requires a separate bearer token.
