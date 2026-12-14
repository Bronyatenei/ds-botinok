# DS Botinok Dashboard — architecture

## Product shape

Русскоязычный dashboard для владельцев Discord-серверов. Пользователь входит через Discord OAuth2, видит только серверы, где у него есть `Manage Guild` или `Administrator`, выбирает сервер и управляет настройками Twitch-уведомлений.

## Security boundaries

- OAuth client secret, bot token, session secret and bot-sync bearer token are server-only environment values.
- Browser receives only derived guild/channel/role/config data; never Discord OAuth tokens or bot token.
- Sessions use random opaque tokens stored as SHA-256 hashes in MySQL; OAuth access tokens are encrypted at rest with AES-256-GCM using `DASHBOARD_SESSION_SECRET`.
- OAuth state is single-use, short-lived and bound to an HttpOnly cookie.
- Mutations require an authenticated session, guild permission re-check, origin/CSRF validation and a per-IP/user rate limit.
- The bot reads configuration over HTTPS with `Authorization: Bearer ...`; the dashboard never opens an inbound port on the bot server.
- Audit events store action, guild and user IDs only; no tokens or request bodies.

## Runtime topology

```text
Browser -> Traefik HTTPS Ingress -> Dashboard (k3s Node.js + MySQL)
             | Discord OAuth2 / Discord REST with bot token
             | HTTPS /api/bot/config with DASHBOARD_API_TOKEN
             v
         ds-botinok on k3s -> Discord Gateway + Twitch Helix
```

Production hosting is self-managed in the `ds-botinok` Kubernetes namespace. The dashboard and MySQL use separate Deployments, MySQL has a PVC and a ClusterIP-only Service, and Traefik terminates HTTPS for `ds-botinok-dashboard.bronyatenei.site` with the existing `letsencrypt-prod` ClusterIssuer. WebDev Preview remains useful for development but is not a production dependency.

The bot keeps a local SQLite cache for operational state and periodically reconciles dashboard configuration. Existing slash commands remain as a fallback, while dashboard-managed rows become authoritative when dashboard sync is configured.

## Design movement

- **Quiet operator console** (0.04): compact monochrome admin tool with no personality.
- **Night-stream control room** (0.07): dark observability surface, live-state accents, dense operational rhythm.
- **Soft SaaS settings** (0.06): bright cards, rounded controls, generic productivity tone.

Chosen: **Night-stream control room**.

### Design principles

- Dark graphite canvas with warm off-white type and electric violet as the brand anchor.
- Live-state colors are semantic only: green for active, red for ended, amber for attention.
- A left rail establishes server context; the main panel uses split settings and preview rather than a generic centered grid.
- Forms feel operational: explicit save state, permission notes, and no hidden destructive action.

### Typography and voice

Use Inter/system sans with tabular figures for IDs and status values. Headlines are direct and calm: “Настройки уведомлений”, “Выбери сервер и собери поток без команд”. Microcopy explains permissions and consequences without marketing filler.

### Signature elements

A violet vertical signal rail, small status dots, and a live preview card that mirrors Discord embeds.
