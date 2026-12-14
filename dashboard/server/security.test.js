import test from 'node:test';
import assert from 'node:assert/strict';
import { secureEquals, sameOrigin, validDiscordId, validTwitchLogin } from './security.js';

test('secureEquals rejects different lengths and mismatches', () => {
  assert.equal(secureEquals('Bearer secret', 'Bearer secret'), true);
  assert.equal(secureEquals('Bearer secret', 'Bearer Secret'), false);
  assert.equal(secureEquals('Bearer secret', 'Bearer secretx'), false);
});

test('sameOrigin requires an exact non-empty origin', () => {
  assert.equal(sameOrigin('https://dashboard.example', 'https://dashboard.example'), true);
  assert.equal(sameOrigin('', 'https://dashboard.example'), false);
  assert.equal(sameOrigin('https://evil.example', 'https://dashboard.example'), false);
  assert.equal(sameOrigin('https://dashboard.example.evil', 'https://dashboard.example'), false);
});

test('resource identifiers accept only bounded Discord snowflakes', () => {
  assert.equal(validDiscordId('123456789'), true);
  assert.equal(validDiscordId('x123'), false);
  assert.equal(validDiscordId('1'.repeat(33)), false);
  assert.equal(validDiscordId(null), true);
});

test('Twitch login validation rejects URL and injection-shaped values', () => {
  assert.equal(validTwitchLogin('streamer_1'), true);
  assert.equal(validTwitchLogin('https://twitch.tv/streamer'), false);
  assert.equal(validTwitchLogin('a'.repeat(26)), false);
  assert.equal(validTwitchLogin('name;drop'), false);
});
