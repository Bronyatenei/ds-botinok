import importlib.util
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault('DISCORD_TOKEN', 'offline-test-placeholder')
os.environ.setdefault('TWITCH_CLIENT_ID', 'offline-test-placeholder')
os.environ.setdefault('TWITCH_CLIENT_SECRET', 'offline-test-placeholder')
os.environ['SYNC_COMMANDS'] = 'false'

import bot
import aiosqlite
import jmespath

spec = importlib.util.spec_from_file_location('allow_image', Path(__file__).parents[1] / 'scripts/allow-bot-image.py')
allow_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(allow_image)


def sample_policy(key):
    return {'metadata': {'name': 'zero-trust-baseline', 'resourceVersion': '123'}, 'spec': {'rules': [{'name': 'require-trusted-registry', 'validate': {'foreach': [{'list': 'request.object.spec.containers[]', 'deny': {'conditions': {'any': [{'key': key, 'operator': 'Equals', 'value': False}]}}}]}}]}}


class PolicyTests(unittest.TestCase):
    def test_guarded_patch(self):
        ops = allow_image.make_patch(sample_policy(allow_image.EXPECTED))
        self.assertEqual([op['op'] for op in ops], ['test', 'test', 'replace'])
        self.assertEqual(ops[-1]['value'], allow_image.UPDATED)

    def test_idempotent(self):
        self.assertEqual(allow_image.make_patch(sample_policy(allow_image.UPDATED)), [])

    def test_migrate_existing_bot_only_allowlist(self):
        ops = allow_image.make_patch(sample_policy(allow_image.OLD_UPDATED))
        self.assertEqual([op['op'] for op in ops], ['test', 'test', 'replace'])
        self.assertEqual(ops[-1]['value'], allow_image.UPDATED)

    def test_migrate_legacy_dashboard_db_allowlist(self):
        ops = allow_image.make_patch(sample_policy(allow_image.LEGACY_UPDATED))
        self.assertEqual([op['op'] for op in ops], ['test', 'test', 'replace'])
        self.assertEqual(ops[-1]['value'], allow_image.UPDATED)

    def test_refuse_changed_policy(self):
        with self.assertRaises(AssertionError):
            allow_image.make_patch(sample_policy('{{ true }}'))

    def test_scoped_allowlist(self):
        expression = allow_image.UPDATED[3:-3]
        for namespace, image, expected in (
            ('ds-botinok', 'ghcr.io/bronyatenei/ds-botinok:abc', True),
            ('ds-botinok', 'ghcr.io/bronyatenei/ds-botinok@sha256:abc', True),
            ('ds-botinok', 'ghcr.io/bronyatenei/ds-botinok-dashboard:abc', True),
            ('ds-botinok', 'ghcr.io/bronyatenei/ds-botinok-dashboard:db-abc', True),
            ('other', 'ghcr.io/bronyatenei/ds-botinok:abc', False),
            ('other', 'ghcr.io/bronyatenei/ds-botinok-dashboard:abc', False),
            ('ds-botinok', 'ghcr.io/bronyatenei/ds-botinok-evil:abc', False),
            ('ds-botinok', 'docker.io/evil/bot:abc', False),
            ('twitch-alarm', 'ghcr.io/bronyatenei/twitch-alarm-server:abc', True),
            ('zero-trust-demo', 'ghcr.io/bronyatenei/zero-trust:abc', True),
        ):
            with self.subTest(namespace=namespace, image=image):
                result = jmespath.search(expression, {'request': {'object': {'metadata': {'namespace': namespace}}}, 'element': {'image': image}})
                self.assertIs(result, expected)


class BotTests(unittest.IsolatedAsyncioTestCase):
    def test_live_and_offline_embed_status_markers(self):
        live_row = {
            'display_name': 'Streamer',
            'login': 'streamer',
            'color': 0x9146FF,
            'avatar': 'https://example.test/avatar.png',
        }
        stream = {'title': 'Live', 'started_at': '2026-12-14T10:00:00Z', 'game_name': 'Game'}
        self.assertEqual(bot.live_embed(live_row, stream).title, '🟢 Streamer сейчас в эфире!')

        offline_row = {
            **live_row,
            'offline_since': 120.0,
            'n_started': 0.0,
            'n_title': 'Live',
            'n_game': 'Game',
        }
        self.assertEqual(bot.offline_embed(offline_row).title, '🔴 Streamer закончил стрим')

    async def test_health_marker(self):
        client = bot.TwitchBot()
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'ready'
            client.db = await aiosqlite.connect(':memory:')
            try:
                with patch.object(bot, 'READY_PATH', marker), patch.object(client, 'is_ready', return_value=True), patch.object(client.poll, 'is_running', return_value=True), patch.object(client.poll, 'failed', return_value=False):
                    await client.health.coro(client)
                    self.assertTrue(marker.is_file())
                    await client.on_disconnect()
                    self.assertFalse(marker.exists())
                    await client.health.coro(client)
                    self.assertTrue(marker.is_file())
                with patch.object(bot, 'READY_PATH', marker), patch.object(client, 'is_ready', return_value=False):
                    await client.health.coro(client)
                    self.assertFalse(marker.exists())
            finally:
                await client.db.close()

    async def test_setup_schema_without_network(self):
        client = bot.TwitchBot()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'bot.db')
            with patch.object(bot, 'DB_PATH', path), patch.object(bot, 'READY_PATH', Path(directory) / 'ready'), patch.object(client.twitch, 'start', new_callable=AsyncMock), patch.object(client.poll, 'start'), patch.object(client.health, 'start'):
                await client.setup_hook()
                async with client.db.execute('PRAGMA quick_check') as cursor:
                    self.assertEqual((await cursor.fetchone())[0], 'ok')
                await client.db.close()
            with sqlite3.connect(path) as database:
                for table in ('guilds', 'streamers', 'live_notifications'):
                    self.assertEqual(database.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    async def test_dashboard_reconciliation_preserves_slash_rows(self):
        client = bot.TwitchBot()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'bot.db')
            with patch.object(bot, 'DB_PATH', path), patch.object(bot, 'READY_PATH', Path(directory) / 'ready'), patch.object(client.twitch, 'start', new_callable=AsyncMock), patch.object(client.poll, 'start'), patch.object(client.health, 'start'):
                await client.setup_hook()
                await client.db.execute(
                    "INSERT INTO streamers(guild_id,twitch_id,login,display_name,color) VALUES(?,?,?,?,?)",
                    (1, '111', 'slash', 'Slash', bot.DEFAULT_COLOR),
                )
                await client.db.commit()
                await client._reconcile_dashboard({'guilds': [{'guildId': '1', 'channelId': '222', 'streamers': [{'twitchId': '333', 'login': 'web', 'displayName': 'Web', 'color': 0x123456, 'channelId': '444', 'pingRoleId': '555', 'liveRoleId': '666', 'liveMemberId': '777'}]}]})
                rows = await client.db.execute_fetchall('SELECT twitch_id,dashboard_managed FROM streamers WHERE guild_id=1 ORDER BY twitch_id')
                self.assertEqual([(row[0], row[1]) for row in rows], [('111', 0), ('333', 1)])
                guild = await client.db.execute_fetchall('SELECT channel_id FROM guilds WHERE guild_id=1')
                self.assertEqual(guild[0][0], 222)
                await client.db.close()


if __name__ == '__main__':
    unittest.main()
