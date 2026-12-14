# ds-botinok

Контейнеризированный Discord-бот с уведомлениями о Twitch-стримах. Бот подключается к Discord через Gateway, периодически опрашивает Twitch Helix API и хранит настройки и состояние уведомлений в SQLite.

## Архитектура на сервере

Бот разворачивается отдельным Deployment в namespace `ds-botinok`, с одним экземпляром и PVC `ds-botinok-data`. Входящий HTTP-трафик ему не нужен: контейнер не поднимает веб-сервер и не принимает Twitch EventSub webhook. NetworkPolicy запрещает входящие соединения и разрешает только DNS и HTTPS наружу.

Это намеренно не использует `bronyatenei.site`: в существующем `twitch-alarm-server` уже заняты маршруты `/eventsub/callback`, `/healthz` и `/v1/watchlists`. Делить один EventSub endpoint между независимыми приложениями не нужно и не следует. Если этот бот позже будет переведён на EventSub, ему понадобится отдельный путь и отдельная подписка/секрет, но для текущего polling-кода домен не требуется.

## Локальный запуск

```bash
cp .env.example .env
# заполнить .env
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python bot.py
```

Для глобальной регистрации slash-команд установи `SYNC_COMMANDS=true` на один запуск, затем верни `false`. Частая глобальная синхронизация ограничивается Discord.

## Docker

```bash
docker build -t ds-botinok .
docker run --rm --env-file .env -v ds-botinok-data:/data ds-botinok
```

## GitHub Actions

Workflow собирает образ `ghcr.io/bronyatenei/ds-botinok:<commit-sha>`, запускает Trivy и SBOM-проверки, затем по SSH обновляет секреты и Deployment в k3s.

Нужны GitHub Actions Secrets:

- `SERVER_HOST` — IP или DNS сервера;
- `SERVER_USER` — SSH-пользователь с passwordless `sudo`/доступом к `kubectl` или k3s;
- `SERVER_SSH_KEY` — приватный SSH-ключ этого пользователя;
- `GHCR_USERNAME` — пользователь GitHub для pull образа;
- `GHCR_PULL_TOKEN` — токен с `read:packages`;
- `DISCORD_TOKEN` — токен Discord-бота;
- `TWITCH_CLIENT_ID` — Client ID Twitch-приложения;
- `TWITCH_CLIENT_SECRET` — Client Secret Twitch-приложения;
- `SYNC_COMMANDS` — обычно `false`, временно `true` для регистрации команд.

Секреты приложения не коммитятся и создаются на сервере как Kubernetes Secret `ds-botinok-secrets`. База SQLite не находится в образе и сохраняется в PVC.

## Discord permissions

Для обычных уведомлений боту нужны View Channel, Send Messages, Embed Links и Read Message History в целевых каналах. Для `/twitch liverole` дополнительно нужен Manage Roles, а роль бота должна находиться выше выдаваемой роли.

## Требования к серверу

На сервере должны быть k3s/Kubernetes, рабочий kubeconfig для `SERVER_USER`, StorageClass для PVC и доступ контейнеров к DNS и HTTPS. Ingress, сертификат и DNS-запись для этого бота не нужны.
