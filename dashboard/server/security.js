import crypto from 'node:crypto';

export function secureEquals(input, expected) {
  if (typeof input !== 'string' || typeof expected !== 'string') return false;
  const left = Buffer.from(input);
  const right = Buffer.from(expected);
  return left.length === right.length && crypto.timingSafeEqual(left, right);
}

export function sameOrigin(origin, expected) {
  return typeof origin === 'string' && origin.length > 0 && origin === expected;
}

export function validDiscordId(value) {
  return value == null || /^\d{1,32}$/.test(String(value));
}

export function validTwitchLogin(value) {
  return typeof value === 'string' && /^[a-z0-9_]{1,25}$/i.test(value);
}
