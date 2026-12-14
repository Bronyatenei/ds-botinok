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
- `DASHBOARD_API_TOKEN` — тот же bearer-токен, что сохранён в WebDev Secrets dashboard; нужен только для исходящего sync-запроса;

Опционально для dashboard sync задаётся Actions Variable `DASHBOARD_API_URL` (или Secret с тем же именем). Если URL или токен не заданы, бот продолжает работать со slash-командами без dashboard sync.

## Self-hosted dashboard

Dashboard разворачивается самостоятельно в том же k3s-кластере отдельными Deployment и Service, без WebDev custom-domain hosting. Production hostname: `ds-botinok-dashboard.bronyatenei.site`. Входящий трафик проходит через существующий Traefik Ingress, а база MySQL доступна только внутри namespace `ds-botinok`; бот по-прежнему не открывает inbound HTTP-порт.

Для workflow `Build and deploy dashboard` нужны дополнительные GitHub Actions Secrets:

- `DISCORD_OAUTH_CLIENT_ID` и `DISCORD_OAUTH_CLIENT_SECRET` — Discord OAuth2 application;
- `DASHBOARD_SESSION_SECRET` — отдельный случайный секрет сессий;
- `DASHBOARD_API_TOKEN` — тот же bearer-токен, который получает бот;
- `DASHBOARD_DB_PASSWORD` — случайная строка минимум 24 символа, только ASCII-буквы и цифры;
- `DASHBOARD_DB_ROOT_PASSWORD` — другой случайный пароль с теми же требованиями.

В Discord OAuth2 Redirects должен быть добавлен точный URL:

`https://ds-botinok-dashboard.bronyatenei.site/api/auth/discord/callback`

DNS-поддомен должен указывать A-записью на тот же сервер, что и `bronyatenei.site`, либо CNAME на основной hostname. Manifest использует ClusterIssuer `letsencrypt-prod`; перед deployment проверь, что cert-manager и Traefik уже работают в k3s.

Секреты приложения не коммитятся и создаются на сервере как Kubernetes Secret `ds-botinok-secrets`. База SQLite не находится в образе и сохраняется в PVC.

## Discord permissions

Для обычных уведомлений боту нужны View Channel, Send Messages, Embed Links и Read Message History в целевых каналах. Для `/twitch liverole` и live-роли из dashboard дополнительно нужен Manage Roles, а роль бота должна находиться выше выдаваемой роли. Dashboard не открывает inbound-порт бота: он только делает исходящий HTTPS polling API.

## Требования к серверу

На сервере должны быть k3s/Kubernetes, рабочий kubeconfig для `SERVER_USER`, StorageClass для PVC и доступ контейнеров к DNS и HTTPS. Ingress, сертификат и DNS-запись для этого бота не нужны.

## Диагностика и проверка после деплоя

Workflow `Diagnose ds-botinok on k3s` запускается вручную из Actions и показывает Pods, PVC, ReplicaSets, namespace events и логи. Он не читает значения Kubernetes Secrets.

Основной workflow ждёт готовности Discord, а не только запуска контейнера: бот обновляет локальный readiness-маркер при готовом Discord Gateway, доступной БД и работающем poll-loop. Затем workflow запускает `scripts/smoke-test.py` внутри контейнера. Проверяются SQLite `quick_check`, Discord REST, наличие глобальных `/twitch` команд и Twitch Helix API. Токены не выводятся. Отсутствие глобальных команд даёт предупреждение: это может быть нормальным, если используются guild-команды.

Проверки вручную на сервере:

```bash
export KUBECONFIG="$HOME/.kube/config"
kubectl -n ds-botinok get pods,pvc
kubectl -n ds-botinok logs deployment/ds-botinok --tail=100
kubectl -n ds-botinok get events --sort-by=.lastTimestamp
# Из локальной копии репозитория на сервере:
kubectl -n ds-botinok exec -i deployment/ds-botinok -- python - < scripts/smoke-test.py
```

Если `kubectl` работает только с root/k3s, используй эквивалент `sudo k3s kubectl ...`.

### Проверка в Discord

1. Не запускай одновременно прежнюю локальную копию того же бота.
2. Убедись, что бот онлайн и доступен `/twitch list` (команды требуют Manage Server/Manage Guild по умолчанию).
3. Установи тестовый канал командой `/twitch channel`.
4. Добавь тестового стримера через `/twitch add`.
5. Для уже идущего эфира уведомление должно появиться после успешного цикла polling, обычно в пределах примерно 30 секунд. API/сеть могут увеличить задержку.
6. Измени название или игру эфира: embed должен обновиться.
7. После завершения эфира сообщение меняется на «закончил стрим» после первого обнаружения оффлайна и `OFFLINE_GRACE=60` секунд (плюс дискретность polling и сетевые задержки).
8. При настройке `/twitch liverole` проверь выдачу и снятие роли на тестовом участнике.
9. Для проверки сохранности данных перезапусти Deployment, затем снова вызови `/twitch list`. В этот момент активные уведомления могут быть кратко недоступны.

### Kyverno allowlist

В установленном `zero-trust-baseline` ранее разрешались только `zero-trust*` и `twitch-alarm-server*`. Скрипт `scripts/allow-bot-image.py` формирует guarded JSON Patch: добавляет `ghcr.io/bronyatenei/ds-botinok:` и `ghcr.io/bronyatenei/ds-botinok@sha256:` **только для namespace `ds-botinok`**. Политика остаётся Enforce; проверки non-root, ресурсов и запрета latest не отключаются. Требуется право patch на ClusterPolicy; скрипт не повышает привилегии и отказывается перезаписывать неожиданно изменённое правило.

Перед первой правкой сохраняется резервная копия политики в `~/.local/state/ds-botinok/` на сервере. Повторное применение исходного файла политики из `zero-trust` уберёт добавленное разрешение; эту точечную правку следует также учитывать при дальнейшем обслуживании исходного security-контура.

### Дополнительные параметры

`SERVER_KNOWN_HOSTS` — необязательный, но рекомендуемый GitHub Secret с заранее проверенным SSH host key сервера в формате known_hosts. Без него workflow сохраняет прежний first-use `ssh-keyscan`, что не защищает первое подключение от MITM.

`SYNC_COMMANDS` можно хранить как обычную Actions Variable или как Secret: workflow поддерживает оба варианта, Variable имеет приоритет. Эта проверка уже была в приложенном исходном коде бота; для отсутствующего значения используется `false`.
