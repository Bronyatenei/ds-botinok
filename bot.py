import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

import aiohttp
import aiosqlite
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
TWITCH_CLIENT_ID = os.environ["TWITCH_CLIENT_ID"]
TWITCH_CLIENT_SECRET = os.environ["TWITCH_CLIENT_SECRET"]

POLL_INTERVAL = 30            # как часто опрашивать тех, кто сейчас в эфире (сек)
DEAD_POLL_INTERVAL = POLL_INTERVAL   # как часто проверять тех, кто сейчас не в эфире (сек)
OFFLINE_GRACE = 2 * 30        # сколько ждать переподключения перед "оффлайн" (сек)
PROFILE_REFRESH = 10 * 60     # как часто обновлять ники/аватарки по id (сек)
DEFAULT_COLOR = 0x9146FF      # фирменный фиолетовый Twitch
DASHBOARD_API_URL = os.getenv("DASHBOARD_API_URL", "").rstrip("/")
DASHBOARD_API_TOKEN = os.getenv("DASHBOARD_API_TOKEN", "")
DASHBOARD_SYNC_INTERVAL = 60
DB_PATH = os.getenv("DB_PATH", "/data/bot.db")
READY_PATH = Path("/tmp/ds-botinok.ready")

log = logging.getLogger("twitch-bot")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


# --------------------------------------------------------------------------- #
# Twitch API
# --------------------------------------------------------------------------- #
class Twitch:
    API = "https://api.twitch.tv/helix"

    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.session: aiohttp.ClientSession | None = None
        self.token: str | None = None
        self.expires = 0.0

    async def start(self):
        self.session = aiohttp.ClientSession()

    async def close(self):
        if self.session:
            await self.session.close()

    async def _ensure_token(self, force: bool = False):
        if not force and self.token and time.time() < self.expires - 60:
            return
        async with self.session.post(
            "https://id.twitch.tv/oauth2/token",
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
            },
        ) as r:
            r.raise_for_status()
            data = await r.json()
        self.token = data["access_token"]
        self.expires = time.time() + data["expires_in"]

    async def _get(self, path: str, params: list[tuple[str, str]]) -> list[dict]:
        await self._ensure_token()
        for attempt in range(2):
            headers = {"Client-Id": self.client_id, "Authorization": f"Bearer {self.token}"}
            async with self.session.get(f"{self.API}{path}", params=params, headers=headers) as r:
                if r.status == 401 and attempt == 0:
                    await self._ensure_token(force=True)
                    continue
                r.raise_for_status()
                return (await r.json())["data"]
        return []

    async def get_users(self, logins: list[str] | None = None, ids: list[str] | None = None) -> list[dict]:
        key, values = ("login", logins) if logins else ("id", ids)
        result: list[dict] = []
        for i in range(0, len(values or []), 100):
            chunk = values[i:i + 100]
            result += await self._get("/users", [(key, v) for v in chunk])
        return result

    async def get_streams(self, ids: list[str]) -> list[dict]:
        result: list[dict] = []
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            result += await self._get("/streams", [("user_id", v) for v in chunk] + [("first", "100")])
        return result


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def parse_color(value: str) -> int | None:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", value.strip())
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h, 16)


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    return f"{h} ч {m} мин" if h else f"{m} мин"


def live_embed(row, stream: dict) -> discord.Embed:
    embed = discord.Embed(
        title=f"🟢 {row['display_name']} сейчас в эфире!",
        description=stream["title"] or "Без названия",
        url=f"https://twitch.tv/{row['login']}",
        color=row["color"],
        timestamp=datetime.fromisoformat(stream["started_at"].replace("Z", "+00:00")),
    )
    embed.add_field(name="Игра", value=stream.get("game_name") or "—", inline=True)
    embed.set_thumbnail(url=row["avatar"])
    embed.set_footer(text="Стрим начался")
    return embed


def offline_embed(row) -> discord.Embed:
    duration = (row["offline_since"] or time.time()) - row["n_started"]
    embed = discord.Embed(
        title=f"🔴 {row['display_name']} закончил стрим",
        description=row["n_title"] or "Без названия",
        url=f"https://twitch.tv/{row['login']}",
        color=row["color"],
    )
    embed.add_field(name="Игра", value=row["n_game"] or "—", inline=True)
    embed.add_field(name="Длительность", value=fmt_duration(duration), inline=True)
    embed.set_thumbnail(url=row["avatar"])
    embed.set_footer(text="Стрим завершён")
    return embed


# --------------------------------------------------------------------------- #
# Bot
# --------------------------------------------------------------------------- #
class TwitchBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.twitch = Twitch(TWITCH_CLIENT_ID, TWITCH_CLIENT_SECRET)
        self.db: aiosqlite.Connection | None = None
        self.last_profile_refresh = 0.0
        self.live_ids: set[str] = set()  # кто, по нашим данным, сейчас в эфире
        self._last_dead_poll = 0.0       # когда в последний раз проверяли не-эфирных

    async def setup_hook(self):
        READY_PATH.unlink(missing_ok=True)
        self.db = await aiosqlite.connect(DB_PATH)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS guilds (
                guild_id     INTEGER PRIMARY KEY,
                channel_id   INTEGER,
                ping_role_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS streamers (
                guild_id       INTEGER NOT NULL,
                twitch_id      TEXT    NOT NULL,
                login          TEXT    NOT NULL,
                display_name   TEXT    NOT NULL,
                avatar         TEXT,
                color          INTEGER NOT NULL,
                channel_id     INTEGER,
                ping_role_id   INTEGER,
                live_role_id   INTEGER,
                live_member_id INTEGER,
                dashboard_managed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, twitch_id)
            );
            CREATE TABLE IF NOT EXISTS live_notifications (
                guild_id      INTEGER NOT NULL,
                twitch_id     TEXT    NOT NULL,
                channel_id    INTEGER NOT NULL,
                message_id    INTEGER NOT NULL,
                title         TEXT,
                game          TEXT,
                started_at    REAL    NOT NULL,
                offline_since REAL,
                PRIMARY KEY (guild_id, twitch_id)
            );
            DROP TABLE IF EXISTS live_links;    -- остатки прошлой версии со ссылками
            DROP TABLE IF EXISTS link_pending;  -- остатки прошлой версии с кодами
            """
        )
        # миграции для баз, созданных предыдущими версиями
        for stmt in (
            "ALTER TABLE streamers ADD COLUMN ping_role_id INTEGER",
            "ALTER TABLE guilds ADD COLUMN ping_role_id INTEGER",
            "ALTER TABLE guilds ADD COLUMN live_role_id INTEGER",
            "ALTER TABLE streamers ADD COLUMN live_role_id INTEGER",
            "ALTER TABLE streamers ADD COLUMN live_member_id INTEGER",
            "ALTER TABLE streamers ADD COLUMN dashboard_managed INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                await self.db.execute(stmt)
            except aiosqlite.OperationalError:
                pass
        await self.db.commit()
        await self.twitch.start()
        self.tree.add_command(twitch_group)
        # Синк выполняем только по флагу: global sync лимитируется жёстко,
        # дергать его при каждом старте бота нельзя.
        if os.getenv("SYNC_COMMANDS", "").lower() in ("1", "true", "yes"):
            await self.tree.sync()
            log.info("Slash-commands синхронизированы глобально (SYNC_COMMANDS=1)")
        self.poll.start()
        if DASHBOARD_API_URL and DASHBOARD_API_TOKEN:
            self.dashboard_sync.start()
        elif DASHBOARD_API_URL or DASHBOARD_API_TOKEN:
            log.warning("Dashboard sync disabled: set both DASHBOARD_API_URL and DASHBOARD_API_TOKEN")
        self.health.start()

    async def close(self):
        self.health.cancel()
        READY_PATH.unlink(missing_ok=True)
        self.poll.cancel()
        self.dashboard_sync.cancel()
        await self.twitch.close()
        if self.db:
            await self.db.close()
        await super().close()

    async def on_ready(self):
        log.info("Logged in as %s", self.user)

    async def on_disconnect(self):
        READY_PATH.unlink(missing_ok=True)

    @tasks.loop(seconds=DASHBOARD_SYNC_INTERVAL)
    async def dashboard_sync(self):
        """Pull dashboard settings; dashboard never needs an inbound bot port."""
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with self.twitch.session.get(
                f"{DASHBOARD_API_URL}/api/bot/config",
                headers={"Authorization": f"Bearer {DASHBOARD_API_TOKEN}"},
                timeout=timeout,
            ) as response:
                if response.status != 200:
                    log.warning("Dashboard sync returned HTTP %s", response.status)
                    return
                payload = await response.json()
            await self._reconcile_dashboard(payload)
        except Exception:
            log.exception("Dashboard sync failed; retaining last known configuration")

    @dashboard_sync.before_loop
    async def before_dashboard_sync(self):
        await self.wait_until_ready()

    async def _reconcile_dashboard(self, payload: dict):
        guilds = payload.get("guilds")
        if not isinstance(guilds, list) or len(guilds) > 1000:
            raise ValueError("invalid dashboard payload")
        seen: dict[int, set[str]] = {}
        await self.db.execute("BEGIN")
        try:
            for guild in guilds:
                guild_id = int(guild["guildId"])
                channel_id = guild.get("channelId")
                if channel_id is not None:
                    channel_id = int(channel_id)
                await self.db.execute(
                    "INSERT INTO guilds(guild_id,channel_id) VALUES(?,?) "
                    "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id",
                    (guild_id, channel_id),
                )
                streamers = guild.get("streamers", [])
                if not isinstance(streamers, list) or len(streamers) > 100:
                    raise ValueError("invalid dashboard streamers")
                current: set[str] = set()
                for streamer in streamers:
                    twitch_id = str(streamer["twitchId"])
                    if not twitch_id.isdigit() or len(twitch_id) > 32:
                        raise ValueError("invalid dashboard twitch id")
                    current.add(twitch_id)
                    await self.db.execute(
                        "INSERT INTO streamers(guild_id,twitch_id,login,display_name,avatar,color,"
                        "channel_id,ping_role_id,live_role_id,live_member_id,dashboard_managed) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(guild_id,twitch_id) DO UPDATE SET "
                        "login=excluded.login,display_name=excluded.display_name,color=excluded.color,"
                        "channel_id=excluded.channel_id,ping_role_id=excluded.ping_role_id,"
                        "live_role_id=excluded.live_role_id,live_member_id=excluded.live_member_id,"
                        "dashboard_managed=1",
                        (
                            guild_id, twitch_id, str(streamer["login"]).lower(),
                            str(streamer.get("displayName") or streamer["login"]), None,
                            int(streamer.get("color", DEFAULT_COLOR)),
                            int(streamer["channelId"]) if streamer.get("channelId") else None,
                            int(streamer["pingRoleId"]) if streamer.get("pingRoleId") else None,
                            int(streamer["liveRoleId"]) if streamer.get("liveRoleId") else None,
                            int(streamer["liveMemberId"]) if streamer.get("liveMemberId") else None,
                        ),
                    )
                seen[guild_id] = current
            for guild_id, ids in seen.items():
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    await self.db.execute(
                        f"DELETE FROM streamers WHERE guild_id=? AND dashboard_managed=1 "
                        f"AND twitch_id NOT IN ({placeholders})",
                        (guild_id, *ids),
                    )
                else:
                    await self.db.execute(
                        "DELETE FROM streamers WHERE guild_id=? AND dashboard_managed=1", (guild_id,)
                    )
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise

    @tasks.loop(seconds=10)
    async def health(self):
        # Не открываем HTTP-порт: kubelet проверяет свежесть локального маркера.
        if self.is_ready() and self.db is not None and self.poll.is_running() and not self.poll.failed():
            async with self.db.execute("SELECT 1") as cursor:
                await cursor.fetchone()
            READY_PATH.write_text(str(time.time()))
        else:
            READY_PATH.unlink(missing_ok=True)

    async def on_guild_remove(self, guild: discord.Guild):
        for table in ("guilds", "streamers", "live_notifications"):
            await self.db.execute(f"DELETE FROM {table} WHERE guild_id = ?", (guild.id,))
        await self.db.commit()

    # ------------------------------ polling -------------------------------- #
    @tasks.loop(seconds=POLL_INTERVAL)
    async def poll(self):
        cur = await self.db.execute("SELECT DISTINCT twitch_id FROM streamers")
        ids = [r["twitch_id"] for r in await cur.fetchall()]
        if not ids:
            return

        try:
            # Обновляем логины/аватарки по id — так смена ника не ломает отслеживание
            if time.time() - self.last_profile_refresh > PROFILE_REFRESH:
                for u in await self.twitch.get_users(ids=ids):
                    await self.db.execute(
                        "UPDATE streamers SET login=?, display_name=?, avatar=? WHERE twitch_id=?",
                        (u["login"], u["display_name"], u["profile_image_url"], u["id"]),
                    )
                await self.db.commit()
                self.last_profile_refresh = time.time()

            # Живых проверяем каждый цикл, не-эфирных — реже: экономим запросы к Twitch.
            # NB: из-за этого обнаружение начала стрима может опоздать до DEAD_POLL_INTERVAL.
            now = time.time()
            if now - self._last_dead_poll >= DEAD_POLL_INTERVAL:
                to_check, self._last_dead_poll = ids, now
            else:
                to_check = [i for i in ids if i in self.live_ids]
            if not to_check:
                return
            streams = await self.twitch.get_streams(to_check)
            self.live_ids = {s["user_id"] for s in streams}
        except Exception:
            # Ошибка API ≠ стример оффлайн, поэтому просто пропускаем цикл
            log.exception("Twitch API error, skipping this cycle")
            return

        live = {s["user_id"]: s for s in streams}

        cur = await self.db.execute(
            """
            SELECT s.guild_id, s.twitch_id, s.login, s.display_name, s.avatar, s.color,
                   s.channel_id AS custom_channel,
                   g.channel_id AS default_channel, s.ping_role_id,
                   s.live_role_id, s.live_member_id,
                   n.channel_id AS n_channel, n.message_id, n.title AS n_title,
                   n.game AS n_game, n.started_at AS n_started, n.offline_since
            FROM streamers s
            LEFT JOIN guilds g ON g.guild_id = s.guild_id
            LEFT JOIN live_notifications n
                   ON n.guild_id = s.guild_id AND n.twitch_id = s.twitch_id
            """
        )
        for row in await cur.fetchall():
            try:
                await self.handle(row, live.get(row["twitch_id"]))
            except Exception:
                log.exception("Failed to process %s in guild %s", row["login"], row["guild_id"])

    @poll.before_loop
    async def before_poll(self):
        await self.wait_until_ready()

    async def handle(self, row, stream: dict | None):
        now = time.time()
        has_msg = row["message_id"] is not None

        if stream:
            if not has_msg:
                await self.send_live(row, stream)
                return
            # Стример вернулся в течение 5 минут: уведомление и live-роль остаются
            if row["offline_since"] is not None:
                await self.db.execute(
                    "UPDATE live_notifications SET offline_since=NULL WHERE guild_id=? AND twitch_id=?",
                    (row["guild_id"], row["twitch_id"]),
                )
                await self.db.commit()
            # Смена названия/игры: обновляем embed
            game = stream.get("game_name") or ""
            if (stream["title"] or "") != (row["n_title"] or "") or game != (row["n_game"] or ""):
                await self.edit_message(row, embed=live_embed(row, stream), view=None)
                await self.db.execute(
                    "UPDATE live_notifications SET title=?, game=? WHERE guild_id=? AND twitch_id=?",
                    (stream["title"], game, row["guild_id"], row["twitch_id"]),
                )
                await self.db.commit()
            return

        # Стрима нет
        if not has_msg:
            return
        if row["offline_since"] is None:
            await self.db.execute(
                "UPDATE live_notifications SET offline_since=? WHERE guild_id=? AND twitch_id=?",
                (now, row["guild_id"], row["twitch_id"]),
            )
            await self.db.commit()
        elif now - row["offline_since"] >= OFFLINE_GRACE:
            await self.edit_message(row, content=None, embed=offline_embed(row), view=None)
            await self.db.execute(
                "DELETE FROM live_notifications WHERE guild_id=? AND twitch_id=?",
                (row["guild_id"], row["twitch_id"]),
            )
            await self.db.commit()
            # стрим окончательно завершён — снимаем live-роль
            await self._apply_live_role(
                row["guild_id"], row["twitch_id"], row["live_role_id"], row["live_member_id"], add=False
            )

    # ------------------------------ messages ------------------------------- #
    async def _get_channel(self, channel_id: int):
        return self.get_channel(channel_id) or await self.fetch_channel(channel_id)

    async def send_live(self, row, stream: dict):
        channel_id = row["custom_channel"] or row["default_channel"]
        if not channel_id:
            return  # канал не настроен
        try:
            channel = await self._get_channel(channel_id)
            content = f"<@&{row['ping_role_id']}>" if row["ping_role_id"] else None
            msg = await channel.send(
                content=content,
                embed=live_embed(row, stream),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
        except discord.HTTPException as e:
            log.warning("Cannot send notification for %s: %s", row["login"], e)
            return
        started = datetime.fromisoformat(stream["started_at"].replace("Z", "+00:00")).timestamp()
        await self.db.execute(
            "INSERT OR REPLACE INTO live_notifications "
            "(guild_id, twitch_id, channel_id, message_id, title, game, started_at, offline_since) "
            "VALUES (?,?,?,?,?,?,?,NULL)",
            (row["guild_id"], row["twitch_id"], channel.id, msg.id,
             stream["title"], stream.get("game_name") or "", started),
        )
        await self.db.commit()
        # стрим начался — выдаём live-роль
        await self._apply_live_role(
            row["guild_id"], row["twitch_id"], row["live_role_id"], row["live_member_id"], add=True
        )

    async def edit_message(self, row, **kwargs) -> bool:
        try:
            channel = await self._get_channel(row["n_channel"])
            await channel.get_partial_message(row["message_id"]).edit(**kwargs)
            return True
        except discord.NotFound:
            # сообщение (или канал) удалили — сбрасываем запись,
            # чтобы на следующем цикле отправить уведомление заново
            await self.db.execute(
                "DELETE FROM live_notifications WHERE guild_id=? AND twitch_id=?",
                (row["guild_id"], row["twitch_id"]),
            )
            await self.db.commit()
            return False
        except discord.Forbidden:
            return False  # нет доступа
        except discord.HTTPException as e:
            log.warning("Edit failed for %s: %s", row["login"], e)
            return False

    # ------------------------------ live role ------------------------------ #
    async def _apply_live_role(self, guild_id: int, twitch_id: str,
                               role_id: int | None, member_id: int | None, *, add: bool):
        """Выдать/снять live-роль участнику стримера. Все ограничения — best effort."""
        if not role_id or not member_id:
            return
        guild = self.get_guild(guild_id)
        if guild is None:
            return
        role = guild.get_role(role_id)
        if role is None:
            return
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles or not role.is_assignable():
            if add:
                log.warning("Не могу выдавать роль %s в %s: нет права Manage Roles или роль не присваиваемая",
                            role.name, guild.name)
            return
        try:
            member = guild.get_member(member_id) or await guild.fetch_member(member_id)
        except discord.NotFound:
            return  # участник покинул сервер
        try:
            if add:
                # PUT идемпотентен: повторный add не ошибка
                await member.add_roles(role, reason="twitch-live: стрим в эфире")
            else:
                await member.remove_roles(role, reason="twitch-live: стрим завершён")
        except discord.HTTPException as e:
            log.warning("Live role %s for twitch_id=%s: %s", "add" if add else "remove", twitch_id, e)


bot = TwitchBot()


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
twitch_group = app_commands.Group(
    name="twitch",
    description="Уведомления о стримах Twitch",
    guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True),
)


async def streamer_autocomplete(interaction: discord.Interaction, current: str):
    if bot.db is None:  # взаимодействие может прилететь до конца setup_hook
        return []
    cur = await bot.db.execute(
        "SELECT login, display_name FROM streamers WHERE guild_id=? AND login LIKE ? LIMIT 25",
        (interaction.guild_id, f"{current.lower()}%"),
    )
    return [app_commands.Choice(name=r["display_name"], value=r["login"]) for r in await cur.fetchall()]


async def find_streamer(guild_id: int, nick: str):
    cur = await bot.db.execute(
        "SELECT * FROM streamers WHERE guild_id=? AND login=?", (guild_id, nick.strip().lower())
    )
    return await cur.fetchone()


async def is_live_now(guild_id: int, twitch_id: str) -> bool:
    cur = await bot.db.execute(
        "SELECT 1 FROM live_notifications WHERE guild_id=? AND twitch_id=?", (guild_id, twitch_id)
    )
    return await cur.fetchone() is not None


@twitch_group.command(name="liverole", description="Роль для стримера на время эфира (без параметров — отключить)")
@app_commands.describe(
    nick="Ник стримера",
    role="Роль, которую выдавать на время эфира",
    member="Discord-участник — владелец Twitch-канала",
)
@app_commands.autocomplete(nick=streamer_autocomplete)
async def liverole_cmd(
    interaction: discord.Interaction,
    nick: str,
    role: discord.Role | None = None,
    member: discord.Member | None = None,
):
    s = await find_streamer(interaction.guild_id, nick)
    if not s:
        return await interaction.response.send_message("Такого стримера нет в списке.", ephemeral=True)

    # включение или отключение — всегда обе настройки разом
    if role and not member:
        return await interaction.response.send_message(
            "Укажи и роль, и участника: кому выдавать роль, когда стрим начнётся.", ephemeral=True
        )
    if member and not role:
        return await interaction.response.send_message(
            "Укажи и роль, и участника: какую роль выдавать.", ephemeral=True
        )

    was_live = await is_live_now(interaction.guild_id, s["twitch_id"])

    if not role:
        # отключение: снять старую роль, если сейчас выдана
        if was_live:
            await bot._apply_live_role(
                interaction.guild_id, s["twitch_id"], s["live_role_id"], s["live_member_id"], add=False
            )
        await bot.db.execute(
            "UPDATE streamers SET live_role_id=NULL, live_member_id=NULL WHERE guild_id=? AND twitch_id=?",
            (interaction.guild_id, s["twitch_id"]),
        )
        await bot.db.commit()
        return await interaction.response.send_message(
            f"Live-роль для **{s['display_name']}** отключена.", ephemeral=True
        )

    if not role.is_assignable():
        return await interaction.response.send_message(
            "Эту роль нельзя выдавать: она интеграционная или выше моей роли.", ephemeral=True
        )
    if not interaction.guild.me.guild_permissions.manage_roles:
        return await interaction.response.send_message(
            "Мне нужно право **Управлять ролями**.", ephemeral=True
        )

    # смена на лету: снять старую роль, если стример в эфире
    if was_live and s["live_role_id"] and s["live_member_id"]:
        await bot._apply_live_role(
            interaction.guild_id, s["twitch_id"], s["live_role_id"], s["live_member_id"], add=False
        )

    await bot.db.execute(
        "UPDATE streamers SET live_role_id=?, live_member_id=? WHERE guild_id=? AND twitch_id=?",
        (role.id, member.id, interaction.guild_id, s["twitch_id"]),
    )
    await bot.db.commit()

    granted = ""
    if was_live:
        await bot._apply_live_role(interaction.guild_id, s["twitch_id"], role.id, member.id, add=True)
        granted = " — стрим уже идёт, роль выдана"

    await interaction.response.send_message(
        f"🎭 **{s['display_name']}**: на время эфира буду выдавать {role.mention} → {member.mention}{granted}.",
        allowed_mentions=discord.AllowedMentions.none(),
    )


@twitch_group.command(name="add", description="Добавить стримера по нику")
@app_commands.describe(
    nick="Ник на Twitch",
    color="HEX цвет embed, например #FF0000",
    channel="Канал для уведомлений (по умолчанию — общий)",
    role="Роль, которую пинговать при старте стрима",
)
async def add(
    interaction: discord.Interaction,
    nick: str,
    color: str | None = None,
    channel: discord.TextChannel | None = None,
    role: discord.Role | None = None,
):
    await interaction.response.defer(ephemeral=True)

    color_int = DEFAULT_COLOR
    if color:
        color_int = parse_color(color)
        if color_int is None:
            return await interaction.followup.send("Неверный HEX. Пример: `#FF0000`")

    cur = await bot.db.execute("SELECT channel_id FROM guilds WHERE guild_id=?", (interaction.guild_id,))
    g = await cur.fetchone()
    if not channel and not (g and g["channel_id"]):
        return await interaction.followup.send(
            "Сначала задай общий канал через `/twitch channel` или укажи канал в команде."
        )

    try:
        users = await bot.twitch.get_users(logins=[nick.strip().lower()])
    except Exception:
        log.exception("Twitch lookup failed")
        return await interaction.followup.send("Ошибка при обращении к Twitch, попробуй позже.")
    if not users:
        return await interaction.followup.send(f"Стример `{nick}` не найден на Twitch.")
    u = users[0]

    cur = await bot.db.execute(
        "SELECT 1 FROM streamers WHERE guild_id=? AND twitch_id=?", (interaction.guild_id, u["id"])
    )
    if await cur.fetchone():
        return await interaction.followup.send(f"**{u['display_name']}** уже добавлен.")

    await bot.db.execute(
        "INSERT INTO streamers "
        "(guild_id, twitch_id, login, display_name, avatar, color, channel_id, ping_role_id) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (interaction.guild_id, u["id"], u["login"], u["display_name"],
         u["profile_image_url"], color_int, channel.id if channel else None,
         role.id if role else None),
    )
    await bot.db.commit()
    await interaction.followup.send(
        f"✅ **{u['display_name']}** добавлен (цвет `#{color_int:06X}`"
        f"{', пинг ' + role.mention if role else ''}). "
        f"Id `{u['id']}` сохранён — смена ника ему не страшна.",
        allowed_mentions=discord.AllowedMentions.none(),
    )


@twitch_group.command(name="remove", description="Удалить стримера")
@app_commands.autocomplete(nick=streamer_autocomplete)
async def remove(interaction: discord.Interaction, nick: str):
    s = await find_streamer(interaction.guild_id, nick)
    if not s:
        return await interaction.response.send_message("Такого стримера нет в списке.", ephemeral=True)
    # если live-роль выдана — снимаем перед удалением
    await bot._apply_live_role(
        interaction.guild_id, s["twitch_id"], s["live_role_id"], s["live_member_id"], add=False
    )
    await bot.db.execute(
        "DELETE FROM streamers WHERE guild_id=? AND twitch_id=?", (interaction.guild_id, s["twitch_id"])
    )
    await bot.db.execute(
        "DELETE FROM live_notifications WHERE guild_id=? AND twitch_id=?",
        (interaction.guild_id, s["twitch_id"]),
    )
    await bot.db.commit()
    await interaction.response.send_message(f"🗑 **{s['display_name']}** удалён.", ephemeral=True)


@twitch_group.command(name="color", description="Сменить HEX цвет embed стримера")
@app_commands.describe(nick="Ник стримера", color="HEX цвет, например #FF0000")
@app_commands.autocomplete(nick=streamer_autocomplete)
async def color_cmd(interaction: discord.Interaction, nick: str, color: str):
    s = await find_streamer(interaction.guild_id, nick)
    if not s:
        return await interaction.response.send_message("Такого стримера нет в списке.", ephemeral=True)
    value = parse_color(color)
    if value is None:
        return await interaction.response.send_message("Неверный HEX. Пример: `#FF0000`", ephemeral=True)
    await bot.db.execute(
        "UPDATE streamers SET color=? WHERE guild_id=? AND twitch_id=?",
        (value, interaction.guild_id, s["twitch_id"]),
    )
    await bot.db.commit()
    await interaction.response.send_message(
        f"🎨 Цвет **{s['display_name']}**: `#{value:06X}`", ephemeral=True
    )


@twitch_group.command(name="channel", description="Общий канал для уведомлений")
async def channel_cmd(interaction: discord.Interaction, channel: discord.TextChannel):
    await bot.db.execute(
        "INSERT INTO guilds (guild_id, channel_id) VALUES (?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id",
        (interaction.guild_id, channel.id),
    )
    await bot.db.commit()
    await interaction.response.send_message(f"Уведомления будут в {channel.mention}", ephemeral=True)


@twitch_group.command(name="role", description="Роль для пинга у стримера (без роли — отключить пинг)")
@app_commands.describe(nick="Ник стримера", role="Роль для пинга (не указывай, чтобы убрать)")
@app_commands.autocomplete(nick=streamer_autocomplete)
async def role_cmd(interaction: discord.Interaction, nick: str, role: discord.Role | None = None):
    s = await find_streamer(interaction.guild_id, nick)
    if not s:
        return await interaction.response.send_message("Такого стримера нет в списке.", ephemeral=True)
    await bot.db.execute(
        "UPDATE streamers SET ping_role_id=? WHERE guild_id=? AND twitch_id=?",
        (role.id if role else None, interaction.guild_id, s["twitch_id"]),
    )
    await bot.db.commit()
    text = (
        f"Для **{s['display_name']}** буду пинговать {role.mention}"
        if role else f"Пинг для **{s['display_name']}** отключён"
    )
    await interaction.response.send_message(
        text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )


class StreamerListView(discord.ui.View):
    def __init__(self, pages: list[str], owner_id: int):
        super().__init__(timeout=300)
        self.pages = pages
        self.owner_id = owner_id
        self.page = 0
        self._update_buttons()

    def _update_buttons(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == len(self.pages) - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Эти кнопки доступны только тому, кто вызвал `/twitch list`.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self):
        self.previous.disabled = True
        self.next.disabled = True

    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page -= 1
        self._update_buttons()
        await interaction.response.edit_message(content=self.pages[self.page], view=self)

    @discord.ui.button(label="Вперёд", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        self._update_buttons()
        await interaction.response.edit_message(content=self.pages[self.page], view=self)


@twitch_group.command(name="list", description="Список отслеживаемых стримеров")
async def list_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    cur = await bot.db.execute(
        "SELECT twitch_id, login, display_name, color, channel_id, ping_role_id, live_role_id, live_member_id "
        "FROM streamers WHERE guild_id=? ORDER BY login",
        (interaction.guild_id,),
    )
    rows = await cur.fetchall()
    if not rows:
        return await interaction.followup.send(
            "Список пуст. Добавь стримера: `/twitch add`", ephemeral=True
        )
    live_cur = await bot.db.execute(
        "SELECT twitch_id FROM live_notifications WHERE guild_id=?", (interaction.guild_id,)
    )
    live_ids = {r["twitch_id"] for r in await live_cur.fetchall()}
    lines = []
    for r in rows:
        live = "🔴" if r["twitch_id"] in live_ids else "⚫"
        ch = f" → <#{r['channel_id']}>" if r["channel_id"] else ""
        role = f" · <@&{r['ping_role_id']}>" if r["ping_role_id"] else ""
        lrole = f" · 🎭<@&{r['live_role_id']}><@{r['live_member_id']}>" if r["live_role_id"] and r["live_member_id"] else ""
        lines.append(f"{live} **{r['display_name']}** `#{r['color']:06X}`{ch}{role}{lrole}")
    chunks = []
    current = ""
    for line in lines:
        if current and len(current) + len(line) + 1 > 1900:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}".strip()
    if current:
        chunks.append(current)
    view = StreamerListView(chunks, interaction.user.id) if len(chunks) > 1 else None
    await interaction.followup.send(
        chunks[0],
        ephemeral=True,
        view=view,
        allowed_mentions=discord.AllowedMentions.none(),
    )



if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
