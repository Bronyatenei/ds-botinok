"""Run inside the running container. Never prints credentials or API error bodies."""
import asyncio
import os
import sqlite3
import sys
import time
from pathlib import Path

import aiohttp


async def main():
    ready = Path('/tmp/ds-botinok.ready')
    assert ready.exists() and 0 <= time.time() - float(ready.read_text()) < 45, 'Discord readiness marker is missing or stale'
    print('Discord Gateway readiness: OK')
    db_path = Path(os.environ.get('DB_PATH', '/data/bot.db'))
    assert db_path.is_file(), 'Database is missing'
    with sqlite3.connect(f'{db_path.as_uri()}?mode=ro', uri=True, timeout=10) as db:
        assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'SQLite quick_check failed'
        counts = {table: db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ('guilds', 'streamers', 'live_notifications')}
    print(f'SQLite quick_check: OK; row counts: {counts}')
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        discord_headers = {'Authorization': f"Bot {os.environ['DISCORD_TOKEN']}"}
        async with session.get('https://discord.com/api/v10/users/@me', headers=discord_headers) as response:
            assert response.status == 200, f'Discord user API returned HTTP {response.status}'
            user = await response.json()
        print(f"Discord REST authentication: OK; bot user id={user['id']}")
        async with session.get('https://discord.com/api/v10/oauth2/applications/@me', headers=discord_headers) as response:
            assert response.status == 200, f'Discord application API returned HTTP {response.status}'
            application = await response.json()
        async with session.get(f"https://discord.com/api/v10/applications/{application['id']}/commands", headers=discord_headers) as response:
            assert response.status == 200, f'Discord commands API returned HTTP {response.status}'
            commands = await response.json()
        twitch_command = next((item for item in commands if item['name'] == 'twitch'), None)
        if twitch_command:
            names = [option['name'] for option in twitch_command.get('options', [])]
            print(f'Discord global /twitch commands registered: {names}')
        else:
            print('WARNING: Global /twitch commands not registered; use SYNC_COMMANDS=true once if no guild commands exist.')
        async with session.post('https://id.twitch.tv/oauth2/token', data={
            'client_id': os.environ['TWITCH_CLIENT_ID'],
            'client_secret': os.environ['TWITCH_CLIENT_SECRET'],
            'grant_type': 'client_credentials',
        }) as response:
            assert response.status == 200, f'Twitch token endpoint returned HTTP {response.status}'
            token = (await response.json())['access_token']
        headers = {'Client-Id': os.environ['TWITCH_CLIENT_ID'], 'Authorization': f'Bearer {token}'}
        async with session.get('https://api.twitch.tv/helix/streams', params={'first': '1'}, headers=headers) as response:
            assert response.status == 200, f'Twitch Helix returned HTTP {response.status}'
            data = await response.json()
            assert isinstance(data.get('data'), list), 'Invalid Twitch response'
        print('Twitch app credentials / Helix / DNS / HTTPS egress: OK')


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as error:
        # HTTP headers and response bodies may contain sensitive values.
        print(f'Smoke test failed: {type(error).__name__}: {error if isinstance(error, AssertionError) else "runtime/network failure"}', file=sys.stderr)
        raise SystemExit(1)
