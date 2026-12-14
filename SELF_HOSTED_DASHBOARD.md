# Self-hosted dashboard

Production dashboard не зависит от WebDev hosting. Он разворачивается в k3s в namespace `ds-botinok`:

```text
Browser -> Traefik -> ds-botinok-dashboard Service -> Node/Express dashboard -> MySQL ClusterIP
                                      |
                                      +-> Discord OAuth2 / Discord REST / Twitch Helix

Discord/Twitch bot -> исходящий HTTPS GET /api/bot/config
```

Production hostname:

```text
https://ds-botinok-dashboard.bronyatenei.site
```

## DNS

Сейчас `ds-botinok-dashboard.bronyatenei.site` уже резолвится на `201.24.125.118`, как и основной домен. Если это wildcard/A record, отдельную DNS-запись добавлять не нужно. Если DNS-панель не использует wildcard, создайте запись:

```text
Type: A
Name: ds-botinok-dashboard
Value: 201.24.125.118
```

CNAME на `bronyatenei.site` также допустим, если DNS-провайдер предпочитает CNAME для поддоменов. Не создавайте одновременно A и CNAME для одного имени.

## Discord OAuth2

В Discord Developer Portal → Application → OAuth2 → Redirects добавьте точно:

```text
https://ds-botinok-dashboard.bronyatenei.site/api/auth/discord/callback
```

В production workflow этот URL и `PUBLIC_BASE_URL` уже задаются серверной конфигурацией. Preview/WebDev URL для production не используется.

## GitHub Actions secrets

Существующие secrets сохраняются: `SERVER_HOST`, `SERVER_USER`, `SERVER_SSH_KEY`, `SERVER_KNOWN_HOSTS` (рекомендуется), `GHCR_USERNAME`, `GHCR_PULL_TOKEN`, `DISCORD_TOKEN`, `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET`.

Добавьте новые repository secrets:

- `DISCORD_OAUTH_CLIENT_ID` — Discord OAuth application Client ID;
- `DISCORD_OAUTH_CLIENT_SECRET` — Discord OAuth application Client Secret;
- `DASHBOARD_API_TOKEN` — тот же bearer-токен, который передаётся боту;
- `DASHBOARD_SESSION_SECRET` — новый отдельный случайный секрет, не повторять другие токены;
- `DASHBOARD_DB_PASSWORD` — случайная ASCII-строка длиной не менее 24 символов;
- `DASHBOARD_DB_ROOT_PASSWORD` — другая случайная ASCII-строка длиной не менее 24 символов.

Для паролей удобно использовать локально:

```bash
python3 -c "import secrets,string; print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(32)))"
```

Запустите команду два раза. Значения не вставляйте в Git, YAML или чат.

## Deployment

После добавления secrets запустите GitHub Actions → `Build and deploy dashboard` → `Run workflow` → `main`.

Workflow:

1. тестирует dashboard и собирает Vite bundle;
2. сканирует исходники Trivy;
3. собирает dashboard image и pinned MySQL image;
4. сканирует оба image;
5. отправляет их в GHCR;
6. обновляет namespace Secret без вывода значений;
7. при необходимости guarded-патчем добавляет оба image в Kyverno allowlist только для `ds-botinok`;
8. создаёт Deployment, Service, PVC, NetworkPolicies и Traefik Ingress;
9. ждёт MySQL и dashboard rollout;
10. проверяет `/healthz` изнутри pod.

Перед deployment remote script проверяет наличие:

```text
IngressClass traefik
ClusterIssuer letsencrypt-prod
```

После успешного rollout cert-manager должен выпустить сертификат для `ds-botinok-dashboard.bronyatenei.site`.

## Bot sync

После первого успешного dashboard deployment добавьте repository variable:

```text
DASHBOARD_API_URL=https://ds-botinok-dashboard.bronyatenei.site
```

Затем запустите обычный `Build and deploy Discord bot`, чтобы Kubernetes Secret бота получил URL и уже добавленный `DASHBOARD_API_TOKEN`.

Проверки:

```bash
kubectl -n ds-botinok get pods,pvc,ingress
kubectl -n ds-botinok get certificate,certificaterequest,order,challenge
kubectl -n ds-botinok logs deployment/ds-botinok-dashboard --tail=100
kubectl -n ds-botinok logs deployment/ds-botinok-dashboard-db --tail=100
```

Сначала проверяйте:

```bash
curl -i https://ds-botinok-dashboard.bronyatenei.site/healthz
```

Ожидается HTTP 200 и JSON `{"ok":true,"service":"dsboard"}`.

## Container image security note

Dashboard runtime uses `node:22-alpine` only as a runtime base; npm, npx и Corepack удаляются из финального image. Build tooling (`vite` и `@vitejs/plugin-react`) находится в `devDependencies` и удаляется командой `pnpm prune --prod` до копирования runtime layer.

Dashboard-to-MySQL traffic enables MySQL TLS (`DATABASE_SSL=true`). The official MySQL entrypoint creates a per-database self-signed CA, so the Node client encrypts the in-cluster connection without trusting arbitrary public CAs; NetworkPolicy still limits the database to dashboard traffic only.

The database image is pinned to `mysql:8.0.46-bookworm` and runs as UID 999. The official Docker Hub tag listing currently exposes MySQL 8.4 only in Oracle Linux variants, while the 8.0.46 Bookworm variant is available at [Docker Hub MySQL tags](https://hub.docker.com/_/mysql/tags?name=8.0.46). The inherited image contains `/usr/local/bin/gosu`; the Dockerfile replaces it with gosu v1.19 rebuilt from the official source using `golang:1.26.10-bookworm`, because the upstream gosu release was built with an older Go stdlib. The workflow scans both final images with Trivy before pushing; no image is deployed when a HIGH or CRITICAL finding remains.
