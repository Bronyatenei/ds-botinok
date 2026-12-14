import crypto from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import express from 'express';
import mysql from 'mysql2/promise';
import { createServer as createViteServer } from 'vite';
import { sameOrigin as exactSameOrigin, secureEquals, validDiscordId, validTwitchLogin } from './security.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(__dirname, '..');
const isProd = process.env.NODE_ENV === 'production';
const PORT = Number(process.env.PORT || 3000);
const OAUTH_ID = process.env.DISCORD_OAUTH_CLIENT_ID || '';
const OAUTH_SECRET = process.env.DISCORD_OAUTH_CLIENT_SECRET || '';
const BOT_TOKEN = process.env.DISCORD_BOT_TOKEN || '';
const API_TOKEN = process.env.DASHBOARD_API_TOKEN || '';
const SESSION_SECRET = process.env.DASHBOARD_SESSION_SECRET || '';
const REDIRECT_URI = process.env.DISCORD_REDIRECT_URI || '';
const PUBLIC_BASE_URL = process.env.PUBLIC_BASE_URL || '';
const DISCORD = 'https://discord.com/api/v10';
const TWITCH = 'https://api.twitch.tv/helix';

if (!OAUTH_ID || !OAUTH_SECRET || !BOT_TOKEN || !API_TOKEN || !SESSION_SECRET) {
  console.warn('Dashboard secrets are incomplete; protected operations will fail closed.');
}

const pool = mysql.createPool({
  uri: process.env.DATABASE_URL,
  ssl: process.env.DATABASE_SSL === 'true' ? { rejectUnauthorized: false } : undefined,
  connectionLimit: 5,
  maxIdle: 2,
  idleTimeout: 240000,
  enableKeepAlive: true,
});

const app = express();
app.disable('x-powered-by');
app.set('trust proxy', 1);
app.use(express.json({ limit: '32kb' }));
app.use((req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'same-origin');
  res.setHeader('Permissions-Policy', 'camera=(), microphone=(), geolocation=()');
  if (req.path.startsWith('/api/')) res.setHeader('Cache-Control', 'no-store');
  next();
});

const hash = (value) => crypto.createHash('sha256').update(value).digest('hex');
const random = (bytes = 32) => crypto.randomBytes(bytes).toString('base64url');
const now = () => new Date();
const cookieSecure = process.env.COOKIE_SECURE !== 'false';
const cookie = (name, value, maxAge) => `${name}=${encodeURIComponent(value)}; Max-Age=${maxAge}; Path=/; HttpOnly; SameSite=None${cookieSecure ? '; Secure' : ''}`;
const clearCookie = (name) => `${name}=; Max-Age=0; Path=/; HttpOnly; SameSite=None${cookieSecure ? '; Secure' : ''}`;

function baseUrl(req) {
  if (PUBLIC_BASE_URL) return PUBLIC_BASE_URL.replace(/\/$/, '');
  return `${req.protocol}://${req.get('host')}`;
}
function callbackUrl(req) {
  return REDIRECT_URI || `${baseUrl(req)}/api/auth/discord/callback`;
}
function parseCookies(req) {
  return Object.fromEntries((req.headers.cookie || '').split(';').filter(Boolean).map((part) => {
    const i = part.indexOf('='); return [part.slice(0, i).trim(), decodeURIComponent(part.slice(i + 1))];
  }));
}
function encrypt(value) {
  const key = crypto.createHash('sha256').update(SESSION_SECRET).digest();
  const iv = crypto.randomBytes(12); const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
  const data = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]);
  return [iv, cipher.getAuthTag(), data].map((x) => x.toString('base64url')).join('.');
}
function decrypt(value) {
  const [iv, tag, data] = value.split('.').map((x) => Buffer.from(x, 'base64url'));
  const key = crypto.createHash('sha256').update(SESSION_SECRET).digest();
  const decipher = crypto.createDecipheriv('aes-256-gcm', key, iv); decipher.setAuthTag(tag);
  return Buffer.concat([decipher.update(data), decipher.final()]).toString('utf8');
}

async function migrate() {
  await pool.query(`CREATE TABLE IF NOT EXISTS dashboard_sessions (
    token_hash CHAR(64) PRIMARY KEY, user_id VARCHAR(32) NOT NULL, access_token TEXT NOT NULL,
    username VARCHAR(100) NOT NULL, avatar VARCHAR(255), expires_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, INDEX(expires_at)
  )`);
  await pool.query(`CREATE TABLE IF NOT EXISTS dashboard_oauth_states (
    state_hash CHAR(64) PRIMARY KEY, nonce_hash CHAR(64) NOT NULL, expires_at DATETIME NOT NULL
  )`);
  await pool.query(`CREATE TABLE IF NOT EXISTS dashboard_guild_settings (
    guild_id VARCHAR(32) PRIMARY KEY, default_channel_id VARCHAR(32), updated_by VARCHAR(32) NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
  )`);
  await pool.query(`CREATE TABLE IF NOT EXISTS dashboard_streamers (
    guild_id VARCHAR(32) NOT NULL, twitch_id VARCHAR(32) NOT NULL, login VARCHAR(25) NOT NULL,
    display_name VARCHAR(100) NOT NULL, color CHAR(6) NOT NULL DEFAULT '9146Ff',
    channel_id VARCHAR(32), ping_role_id VARCHAR(32), live_role_id VARCHAR(32), live_member_id VARCHAR(32),
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY(guild_id, twitch_id), INDEX(guild_id)
  )`);
  await pool.query(`CREATE TABLE IF NOT EXISTS dashboard_audit (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, user_id VARCHAR(32) NOT NULL, guild_id VARCHAR(32),
    action VARCHAR(80) NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, INDEX(created_at)
  )`);
}

async function discord(pathname, options = {}, token = BOT_TOKEN) {
  const response = await fetch(`${DISCORD}${pathname}`, { ...options, headers: { Authorization: `Bot ${token}`, ...(options.headers || {}) } });
  if (!response.ok) throw new Error(`Discord API ${response.status}`);
  return response.status === 204 ? null : response.json();
}
async function oauthToken(code, req) {
  const body = new URLSearchParams({ client_id: OAUTH_ID, client_secret: OAUTH_SECRET, grant_type: 'authorization_code', code, redirect_uri: callbackUrl(req) });
  const response = await fetch(`${DISCORD}/oauth2/token`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body });
  if (!response.ok) throw new Error('OAuth exchange failed');
  return response.json();
}
async function userRequest(pathname, accessToken) {
  const response = await fetch(`${DISCORD}${pathname}`, { headers: { Authorization: `Bearer ${accessToken}` } });
  if (!response.ok) throw new Error(`Discord user API ${response.status}`);
  return response.json();
}

const buckets = new Map();
function rateLimit(req, res, next) {
  const key = `${req.ip}:${req.path}`; const t = Date.now(); const current = buckets.get(key) || { start: t, count: 0 };
  if (t - current.start > 60000) { current.start = t; current.count = 0; }
  current.count += 1; buckets.set(key, current);
  if (current.count > 120) return res.status(429).json({ error: 'too_many_requests' });
  next();
}
app.use('/api', rateLimit);

async function session(req, res, next) {
  const token = parseCookies(req).dashboard_session;
  if (!token) return res.status(401).json({ error: 'login_required' });
  const [rows] = await pool.query('SELECT * FROM dashboard_sessions WHERE token_hash=? AND expires_at>UTC_TIMESTAMP()', [hash(token)]);
  if (!rows.length) return res.status(401).json({ error: 'login_required' });
  req.user = rows[0]; req.sessionToken = token; next();
}
function sameOrigin(req, res, next) {
  if (!['POST', 'PUT', 'PATCH', 'DELETE'].includes(req.method)) return next();
  const origin = req.get('origin');
  if (!exactSameOrigin(origin, baseUrl(req))) return res.status(403).json({ error: 'origin_forbidden' });
  next();
}
app.use('/api', sameOrigin);

async function allowedGuild(req, guildId) {
  const guilds = await userRequest('/users/@me/guilds', decrypt(req.user.access_token));
  const guild = guilds.find((g) => g.id === guildId);
  if (!guild) return null;
  const permissions = BigInt(guild.permissions || '0');
  if ((permissions & 0x8n) === 0n && (permissions & 0x20n) === 0n) return null;
  const botGuilds = await discord('/users/@me/guilds');
  return botGuilds.some((g) => g.id === guildId) ? guild : null;
}
async function audit(userId, guildId, action) {
  await pool.query('INSERT INTO dashboard_audit(user_id,guild_id,action) VALUES(?,?,?)', [userId, guildId, action]);
}

app.get('/api/auth/discord/start', async (req, res) => {
  if (!OAUTH_ID || !OAUTH_SECRET) return res.status(503).json({ error: 'oauth_not_configured' });
  const state = random(24); const nonce = random(24);
  await pool.query('INSERT INTO dashboard_oauth_states(state_hash,nonce_hash,expires_at) VALUES(?,?,DATE_ADD(UTC_TIMESTAMP(),INTERVAL 10 MINUTE))', [hash(state), hash(nonce)]);
  res.setHeader('Set-Cookie', cookie('dashboard_oauth_state', `${state}.${nonce}`, 600));
  const params = new URLSearchParams({ client_id: OAUTH_ID, redirect_uri: callbackUrl(req), response_type: 'code', scope: 'identify guilds', state });
  res.redirect(`${DISCORD}/oauth2/authorize?${params}`);
});
app.get('/api/auth/discord/callback', async (req, res) => {
  try {
    const state = String(req.query.state || ''); const code = String(req.query.code || '');
    const [saved] = await pool.query('SELECT * FROM dashboard_oauth_states WHERE state_hash=? AND expires_at>UTC_TIMESTAMP()', [hash(state)]);
    const bound = parseCookies(req).dashboard_oauth_state || '';
    const nonce = bound.split('.')[1] || '';
    if (!saved.length || !code || !bound.startsWith(`${state}.`) || !nonce || hash(nonce) !== saved[0].nonce_hash) return res.status(400).send('OAuth state expired or invalid');
    await pool.query('DELETE FROM dashboard_oauth_states WHERE state_hash=?', [hash(state)]);
    const tokens = await oauthToken(code, req); const user = await userRequest('/users/@me', tokens.access_token);
    const opaque = random(32);
    await pool.query('INSERT INTO dashboard_sessions(token_hash,user_id,access_token,username,avatar,expires_at) VALUES(?,?,?,?,?,DATE_ADD(UTC_TIMESTAMP(),INTERVAL 7 DAY))', [hash(opaque), user.id, encrypt(tokens.access_token), user.username, user.avatar ? `https://cdn.discordapp.com/avatars/${user.id}/${user.avatar}.png` : null]);
    res.setHeader('Set-Cookie', [cookie('dashboard_session', opaque, 604800), clearCookie('dashboard_oauth_state')]);
    res.redirect('/');
  } catch (error) { console.error('oauth callback', error.message); res.status(502).send('Discord login failed'); }
});
app.post('/api/auth/logout', session, async (req, res) => { await pool.query('DELETE FROM dashboard_sessions WHERE token_hash=?', [hash(req.sessionToken)]); res.setHeader('Set-Cookie', clearCookie('dashboard_session')); res.json({ ok: true }); });
app.get('/api/session', async (req, res) => {
  const token = parseCookies(req).dashboard_session; if (!token) return res.json({ authenticated: false });
  const [rows] = await pool.query('SELECT user_id,username,avatar FROM dashboard_sessions WHERE token_hash=? AND expires_at>UTC_TIMESTAMP()', [hash(token)]);
  res.json(rows.length ? { authenticated: true, user: rows[0] } : { authenticated: false });
});

app.get('/api/guilds', session, async (req, res) => {
  try {
    const userGuilds = await userRequest('/users/@me/guilds', decrypt(req.user.access_token)); const botGuilds = await discord('/users/@me/guilds');
    const botIds = new Set(botGuilds.map((g) => g.id));
    const result = userGuilds.filter((g) => botIds.has(g.id)).filter((g) => { const p = BigInt(g.permissions || '0'); return (p & 0x8n) !== 0n || (p & 0x20n) !== 0n; }).map((g) => ({ id: g.id, name: g.name, icon: g.icon, permissions: g.permissions }));
    res.json({ guilds: result });
  } catch (error) { res.status(502).json({ error: 'discord_unavailable' }); }
});

app.get('/api/guilds/:guildId/meta', session, async (req, res) => {
  try { if (!await allowedGuild(req, req.params.guildId)) return res.status(403).json({ error: 'guild_forbidden' }); const [channels, roles] = await Promise.all([discord(`/guilds/${req.params.guildId}/channels`), discord(`/guilds/${req.params.guildId}/roles`)]); res.json({ channels: channels.filter((x) => x.type === 0).map(({ id, name }) => ({ id, name })), roles: roles.filter((x) => !x.managed).map(({ id, name, color, position }) => ({ id, name, color, position })) }); } catch { res.status(502).json({ error: 'discord_unavailable' }); }
});

app.get('/api/guilds/:guildId/config', session, async (req, res) => {
  if (!await allowedGuild(req, req.params.guildId)) return res.status(403).json({ error: 'guild_forbidden' });
  const [settings] = await pool.query('SELECT default_channel_id FROM dashboard_guild_settings WHERE guild_id=?', [req.params.guildId]);
  const [streamers] = await pool.query('SELECT twitch_id,twitch_id AS id,login,display_name,color,channel_id,ping_role_id,live_role_id,live_member_id FROM dashboard_streamers WHERE guild_id=? ORDER BY login', [req.params.guildId]);
  res.json({ defaultChannelId: settings[0]?.default_channel_id || '', streamers });
});

function validateStreamer(s) {
  if (!s || !validTwitchLogin(String(s.login || ''))) throw new Error('invalid_twitch_login');
  if (!/^\d{1,32}$/.test(String(s.twitchId || ''))) throw new Error('invalid_twitch_id');
  if (!/^[0-9a-fA-F]{6}$/.test(String(s.color || ''))) throw new Error('invalid_color');
  for (const key of ['channelId', 'pingRoleId', 'liveRoleId', 'liveMemberId']) if (!validDiscordId(s[key])) throw new Error(`invalid_${key}`);
}
async function twitchLookup(logins) {
  const clientId = process.env.TWITCH_CLIENT_ID || '';
  const clientSecret = process.env.TWITCH_CLIENT_SECRET || '';
  if (!clientId || !clientSecret) throw new Error('twitch_not_configured');
  const tokenResponse = await fetch('https://id.twitch.tv/oauth2/token', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ client_id: clientId, client_secret: clientSecret, grant_type: 'client_credentials' }) });
  if (!tokenResponse.ok) throw new Error('twitch_auth_failed');
  const token = await tokenResponse.json();
  const response = await fetch(`${TWITCH}/users?${logins.map((login) => `login=${encodeURIComponent(login)}`).join('&')}`, { headers: { 'Client-Id': clientId, Authorization: `Bearer ${token.access_token}` } });
  if (!response.ok) throw new Error('twitch_lookup_failed');
  return (await response.json()).data || [];
}
app.put('/api/guilds/:guildId/config', session, async (req, res) => {
  const guildId = req.params.guildId;
  try {
    if (!await allowedGuild(req, guildId)) return res.status(403).json({ error: 'guild_forbidden' });
    const { defaultChannelId = '', streamers = [] } = req.body || {};
    if (defaultChannelId && !validDiscordId(defaultChannelId)) return res.status(400).json({ error: 'invalid_channel' });
    if (!Array.isArray(streamers) || streamers.length > 100) return res.status(400).json({ error: 'too_many_streamers' });
    const [discordChannels, discordRoles] = await Promise.all([discord(`/guilds/${guildId}/channels`), discord(`/guilds/${guildId}/roles`)]);
    const channelIds = new Set(discordChannels.filter((x) => x.type === 0).map((x) => x.id));
    const roleIds = new Set(discordRoles.filter((x) => !x.managed).map((x) => x.id));
    if (defaultChannelId && !channelIds.has(String(defaultChannelId))) return res.status(400).json({ error: 'channel_not_in_guild' });
    for (const streamer of streamers) validateStreamer(streamer);
    const twitchUsers = streamers.length ? await twitchLookup(streamers.map((streamer) => String(streamer.login).toLowerCase())) : [];
    const twitchByLogin = new Map(twitchUsers.map((user) => [user.login.toLowerCase(), user]));
    for (const streamer of streamers) {
      const twitchUser = twitchByLogin.get(String(streamer.login).toLowerCase());
      if (!twitchUser || twitchUser.id !== String(streamer.twitchId)) return res.status(400).json({ error: 'twitch_identity_mismatch' });
    }
    for (const streamer of streamers) {
      if (streamer.channelId && !channelIds.has(String(streamer.channelId))) return res.status(400).json({ error: 'channel_not_in_guild' });
      for (const roleKey of ['pingRoleId', 'liveRoleId']) if (streamer[roleKey] && !roleIds.has(String(streamer[roleKey]))) return res.status(400).json({ error: 'role_not_in_guild' });
    }
    const connection = await pool.getConnection();
    try {
      await connection.beginTransaction();
      await connection.query('INSERT INTO dashboard_guild_settings(guild_id,default_channel_id,updated_by) VALUES(?,?,?) ON DUPLICATE KEY UPDATE default_channel_id=VALUES(default_channel_id),updated_by=VALUES(updated_by)', [guildId, defaultChannelId || null, req.user.user_id]);
      await connection.query('DELETE FROM dashboard_streamers WHERE guild_id=?', [guildId]);
      for (const s of streamers) await connection.query('INSERT INTO dashboard_streamers(guild_id,twitch_id,login,display_name,color,channel_id,ping_role_id,live_role_id,live_member_id) VALUES(?,?,?,?,?,?,?,?,?)', [guildId, s.twitchId, s.login.toLowerCase(), s.displayName || s.login, s.color.toUpperCase(), s.channelId || null, s.pingRoleId || null, s.liveRoleId || null, s.liveMemberId || null]);
      await connection.commit();
    } catch (error) { await connection.rollback(); throw error; } finally { connection.release(); }
    await audit(req.user.user_id, guildId, 'config_saved'); res.json({ ok: true });
  } catch (error) { console.error('config save', error.message); const clientError = error.message.startsWith('invalid_') || error.message === 'twitch_identity_mismatch'; const status = error.message === 'twitch_not_configured' ? 503 : clientError ? 400 : 502; res.status(status).json({ error: clientError || error.message === 'twitch_not_configured' ? error.message : 'save_failed' }); }
});

app.get('/api/twitch/lookup', session, async (req, res) => {
  const login = String(req.query.login || '').trim().toLowerCase(); if (!validTwitchLogin(login)) return res.status(400).json({ error: 'invalid_twitch_login' });
  try { const u = (await twitchLookup([login]))[0]; if (!u) return res.status(404).json({ error: 'streamer_not_found' }); res.json({ twitchId: u.id, login: u.login, displayName: u.display_name, color: '9146FF' }); } catch { res.status(502).json({ error: 'twitch_unavailable' }); }
});

app.get('/api/bot/config', async (req, res) => {
  const auth = req.get('authorization') || ''; const expected = `Bearer ${API_TOKEN}`;
  if (!API_TOKEN || !secureEquals(auth, expected)) return res.status(401).json({ error: 'unauthorized' });
  const [settings] = await pool.query('SELECT guild_id,default_channel_id FROM dashboard_guild_settings'); const [streamers] = await pool.query('SELECT * FROM dashboard_streamers ORDER BY guild_id,login');
  res.json({ version: Date.now(), guilds: settings.map((s) => ({ guildId: s.guild_id, channelId: s.default_channel_id, streamers: streamers.filter((x) => x.guild_id === s.guild_id).map((x) => ({ twitchId: x.twitch_id, login: x.login, displayName: x.display_name, color: parseInt(x.color, 16), channelId: x.channel_id, pingRoleId: x.ping_role_id, liveRoleId: x.live_role_id, liveMemberId: x.live_member_id })) })) });
});

app.get('/healthz', async (_req, res) => { try { await pool.query('SELECT 1'); res.json({ ok: true, service: 'dsboard' }); } catch { res.status(503).json({ ok: false }); } });

async function start() {
  await migrate();
  if (!isProd) { const vite = await createViteServer({ root, server: { middlewareMode: true }, appType: 'spa' }); app.use(vite.middlewares); }
  else { app.use(express.static(path.join(root, 'dist'), { index: false })); app.use((_req, res) => res.sendFile(path.join(root, 'dist/index.html'))); }
  app.listen(PORT, '0.0.0.0', () => console.log(`dsboard listening on ${PORT}`));
}
start().catch((error) => { console.error('startup failed', error.message); process.exit(1); });
