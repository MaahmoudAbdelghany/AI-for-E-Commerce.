import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { isIP } from "node:net";

export const BETA_ACCESS_COOKIE_NAME = "commerce_ai_beta_access";
export const BETA_ACCESS_COOKIE_MAX_AGE_SECONDS = 86_400 * 7;
export const MIN_BETA_INVITE_CODE_LENGTH = 16;
export const BETA_UNLOCK_WINDOW_MS = 10 * 60 * 1_000;
export const BETA_UNLOCK_MAX_INVALID_ATTEMPTS = 10;

const BETA_KEY_DERIVATION_CONTEXT = "commerce-ai:beta-access-cookie:v1";
const BETA_CODE_FINGERPRINT_CONTEXT = "commerce-ai:beta-code-fp:v1:";
const BETA_TOKEN_SIG_CONTEXT = "commerce-ai:beta-token-sig:v1:";
const BETA_RL_IP_CONTEXT = "commerce-ai:beta-rl-ip:v1:";
const MAX_CLOCK_SKEW_FUTURE_SECONDS = 300;
const MAX_TRACKED_IP_BUCKETS = 2_000;
const COOKIE_TOKEN_RE = /^v1\.([0-9a-f]{16})\.(\d{1,12})\.([0-9a-f]{64})$/;

let ephemeralNonProdSigningKey: Buffer | null = null;
const failedUnlockAttemptsByIpHash = new Map<string, number[]>();

export function resetBetaAttemptLimiterForTests(): void {
  failedUnlockAttemptsByIpHash.clear();
}

export function getBetaAttemptBucketKeysForTests(): string[] {
  return Array.from(failedUnlockAttemptsByIpHash.keys());
}

export function isBetaAccessEnabled(): boolean {
  return process.env.BETA_ACCESS_ENABLED?.trim().toLowerCase() === "true";
}

/**
 * Enforce minimum closed-beta invite code entropy (`>= 16` chars, `>= 6` distinct chars,
 * and `>= 2` character classes) so weak/dictionary codes fail closed.
 */
export function hasSufficientInviteEntropy(code: string): boolean {
  const trimmed = code.trim();
  if (trimmed.length < MIN_BETA_INVITE_CODE_LENGTH) {
    return false;
  }
  const uniqueChars = new Set(trimmed);
  if (uniqueChars.size < 6) {
    return false;
  }
  let charClasses = 0;
  if (/[a-z]/.test(trimmed)) charClasses += 1;
  if (/[A-Z]/.test(trimmed)) charClasses += 1;
  if (/\d/.test(trimmed)) charClasses += 1;
  if (/[^A-Za-z0-9]/.test(trimmed)) charClasses += 1;
  return charClasses >= 2;
}

export function getConfiguredBetaInviteCodes(): string[] {
  const raw = process.env.BETA_INVITE_CODES;
  if (!raw) {
    return [];
  }
  return raw
    .split(",")
    .map((entry) => entry.trim())
    .filter((entry) => hasSufficientInviteEntropy(entry));
}

function resolveBetaSigningKey(): Buffer | null {
  const rawSecret =
    process.env.BETA_ACCESS_SIGNING_SECRET?.trim() ||
    process.env.SESSION_SIGNING_SECRET?.trim() ||
    "";
  if (rawSecret.length > 0) {
    return createHmac("sha256", rawSecret).update(BETA_KEY_DERIVATION_CONTEXT, "utf8").digest();
  }
  if (process.env.NODE_ENV === "production") {
    return null;
  }
  if (!ephemeralNonProdSigningKey) {
    ephemeralNonProdSigningKey = randomBytes(32);
  }
  return ephemeralNonProdSigningKey;
}

function constantTimeEqualStrings(a: string, b: string): boolean {
  const digestA = createHash("sha256").update(a, "utf8").digest();
  const digestB = createHash("sha256").update(b, "utf8").digest();
  return timingSafeEqual(digestA, digestB);
}

/**
 * Keyed, domain-separated HMAC fingerprint preventing offline dictionary attacks
 * against a captured cookie value.
 */
function computeKeyedCodeFingerprint(code: string, signingKey: Buffer): string {
  return createHmac("sha256", signingKey)
    .update(`${BETA_CODE_FINGERPRINT_CONTEXT}${code}`, "utf8")
    .digest("hex")
    .slice(0, 16);
}

function computeTokenSignature(payload: string, signingKey: Buffer): string {
  return createHmac("sha256", signingKey)
    .update(`${BETA_TOKEN_SIG_CONTEXT}${payload}`, "utf8")
    .digest("hex");
}

function canonicalizeIpForBucket(rawIp: string): string {
  let ip = rawIp.trim().toLowerCase();
  const family = isIP(ip);
  if (family === 4) {
    return ip;
  }
  if (family !== 6) {
    return "unknown-client";
  }

  const zoneIdx = ip.indexOf("%");
  if (zoneIdx !== -1) {
    ip = ip.slice(0, zoneIdx);
  }
  const lastColon = ip.lastIndexOf(":");
  if (ip.includes(".") && lastColon !== -1) {
    const ipv4Part = ip.slice(lastColon + 1);
    if (isIP(ipv4Part) === 4) {
      if (ip.startsWith("::ffff:") && ip.slice("::ffff:".length) === ipv4Part) {
        return ipv4Part;
      }
      const octets = ipv4Part.split(".").map((o) => Number.parseInt(o, 10));
      const g1 = ((octets[0]! << 8) | octets[1]!).toString(16);
      const g2 = ((octets[2]! << 8) | octets[3]!).toString(16);
      ip = `${ip.slice(0, lastColon)}:${g1}:${g2}`;
    }
  }

  const halves = ip.split("::");
  if (halves.length > 2) {
    return "unknown-client";
  }
  const left = halves[0] ? halves[0].split(":").filter(Boolean) : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(":").filter(Boolean) : [];
  const missing = 8 - (left.length + right.length);
  if (missing < 0 || (halves.length === 1 && missing !== 0)) {
    return "unknown-client";
  }
  const groups = [
    ...left,
    ...Array.from({ length: missing }, () => "0"),
    ...right,
  ].map((group) => group.padStart(4, "0"));
  if (groups.length !== 8) {
    return "unknown-client";
  }
  return `${groups.slice(0, 4).join(":")}::/64`;
}

export function hasBetaSigningKey(): boolean {
  return resolveBetaSigningKey() !== null;
}

function hashClientIpKey(rawClientIp: string | null): string {
  const canonical = rawClientIp ? canonicalizeIpForBucket(rawClientIp) : "unknown-client";
  const signingKey =
    resolveBetaSigningKey() ??
    (ephemeralNonProdSigningKey ??= randomBytes(32));
  return createHmac("sha256", signingKey)
    .update(`${BETA_RL_IP_CONTEXT}${canonical}`, "utf8")
    .digest("hex")
    .slice(0, 32);
}

function pruneExpiredBuckets(nowMs: number): void {
  const cutoff = nowMs - BETA_UNLOCK_WINDOW_MS;
  for (const [key, timestamps] of failedUnlockAttemptsByIpHash.entries()) {
    const fresh = timestamps.filter((ts) => ts > cutoff);
    if (fresh.length === 0) {
      failedUnlockAttemptsByIpHash.delete(key);
    } else if (fresh.length !== timestamps.length) {
      failedUnlockAttemptsByIpHash.set(key, fresh);
    }
  }
}

export function checkBetaUnlockRateLimit(
  rawClientIp: string | null,
  nowMs: number = Date.now(),
): { allowed: boolean; retryAfterSeconds: number } {
  const key = hashClientIpKey(rawClientIp);
  const cutoff = nowMs - BETA_UNLOCK_WINDOW_MS;
  const existing = failedUnlockAttemptsByIpHash.get(key);
  if (!existing || existing.length === 0) {
    return { allowed: true, retryAfterSeconds: 0 };
  }
  const fresh = existing.filter((ts) => ts > cutoff);
  if (fresh.length === 0) {
    failedUnlockAttemptsByIpHash.delete(key);
    return { allowed: true, retryAfterSeconds: 0 };
  }
  if (fresh.length !== existing.length) {
    failedUnlockAttemptsByIpHash.set(key, fresh);
  }
  if (fresh.length >= BETA_UNLOCK_MAX_INVALID_ATTEMPTS) {
    const oldest = fresh[0]!;
    const retryAfterMs = Math.max(1_000, oldest + BETA_UNLOCK_WINDOW_MS - nowMs);
    return { allowed: false, retryAfterSeconds: Math.ceil(retryAfterMs / 1_000) };
  }
  return { allowed: true, retryAfterSeconds: 0 };
}

export function recordBetaUnlockFailure(
  rawClientIp: string | null,
  nowMs: number = Date.now(),
): void {
  const key = hashClientIpKey(rawClientIp);
  const cutoff = nowMs - BETA_UNLOCK_WINDOW_MS;
  const fresh = (failedUnlockAttemptsByIpHash.get(key) ?? []).filter((ts) => ts > cutoff);
  fresh.push(nowMs);

  if (
    !failedUnlockAttemptsByIpHash.has(key) &&
    failedUnlockAttemptsByIpHash.size >= MAX_TRACKED_IP_BUCKETS
  ) {
    pruneExpiredBuckets(nowMs);
    if (failedUnlockAttemptsByIpHash.size >= MAX_TRACKED_IP_BUCKETS) {
      const oldestKey = failedUnlockAttemptsByIpHash.keys().next().value;
      if (oldestKey !== undefined) {
        failedUnlockAttemptsByIpHash.delete(oldestKey);
      }
    }
  }

  failedUnlockAttemptsByIpHash.set(key, fresh);
}

export function verifyInviteCode(submittedCode: string): string | null {
  const trimmed = submittedCode.trim();
  if (!trimmed) {
    return null;
  }
  const configured = getConfiguredBetaInviteCodes();
  if (configured.length === 0) {
    return null;
  }

  let matched: string | null = null;
  for (const candidate of configured) {
    if (constantTimeEqualStrings(trimmed, candidate)) {
      matched = candidate;
    }
  }
  return matched;
}

export function mintBetaAccessCookieValue(
  validCode: string,
  nowMs: number = Date.now(),
): string | null {
  if (!hasSufficientInviteEntropy(validCode)) {
    return null;
  }
  const signingKey = resolveBetaSigningKey();
  if (!signingKey) {
    return null;
  }
  const fingerprint = computeKeyedCodeFingerprint(validCode, signingKey);
  const iatSec = Math.floor(nowMs / 1_000);
  const payload = `v1.${fingerprint}.${iatSec}`;
  const sig = computeTokenSignature(payload, signingKey);
  return `${payload}.${sig}`;
}

export function verifyBetaAccessCookieValue(
  rawCookieValue: string | undefined,
  nowMs: number = Date.now(),
): {
  valid: boolean;
  matchedCode: string | null;
} {
  if (!rawCookieValue) {
    return { valid: false, matchedCode: null };
  }
  const match = COOKIE_TOKEN_RE.exec(rawCookieValue.trim());
  if (!match) {
    return { valid: false, matchedCode: null };
  }
  const fingerprint = match[1]!;
  const iatRaw = match[2]!;
  const providedSigHex = match[3]!;

  const signingKey = resolveBetaSigningKey();
  if (!signingKey) {
    return { valid: false, matchedCode: null };
  }

  const payload = `v1.${fingerprint}.${iatRaw}`;
  const expectedSigHex = computeTokenSignature(payload, signingKey);
  const providedBuf = Buffer.from(providedSigHex, "hex");
  const expectedBuf = Buffer.from(expectedSigHex, "hex");
  if (providedBuf.length !== expectedBuf.length || !timingSafeEqual(providedBuf, expectedBuf)) {
    return { valid: false, matchedCode: null };
  }

  // Server-side expiry enforcement independent of browser cookie maxAge.
  const iatSec = Number.parseInt(iatRaw, 10);
  const nowSec = Math.floor(nowMs / 1_000);
  if (
    !Number.isSafeInteger(iatSec) ||
    nowSec - iatSec >= BETA_ACCESS_COOKIE_MAX_AGE_SECONDS ||
    iatSec - nowSec > MAX_CLOCK_SKEW_FUTURE_SECONDS
  ) {
    return { valid: false, matchedCode: null };
  }

  const configured = getConfiguredBetaInviteCodes();
  let matchedCode: string | null = null;
  for (const candidate of configured) {
    const candidateFingerprint = computeKeyedCodeFingerprint(candidate, signingKey);
    if (constantTimeEqualStrings(fingerprint, candidateFingerprint)) {
      matchedCode = candidate;
    }
  }

  if (matchedCode === null) {
    return { valid: false, matchedCode: null };
  }
  return { valid: true, matchedCode };
}
