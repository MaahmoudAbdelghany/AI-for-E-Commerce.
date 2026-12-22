import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";

export const BETA_ACCESS_COOKIE_NAME = "commerce_ai_beta_access";
export const BETA_ACCESS_COOKIE_MAX_AGE_SECONDS = 86_400 * 7;

const BETA_KEY_DERIVATION_CONTEXT = "commerce-ai:beta-access-cookie:v1";
const BETA_CODE_FINGERPRINT_PREFIX = "commerce-ai:beta-code:v1:";
const COOKIE_TOKEN_RE = /^v1\.([0-9a-f]{16})\.([0-9a-f]{64})$/;

let ephemeralNonProdSigningKey: Buffer | null = null;

export function isBetaAccessEnabled(): boolean {
  return process.env.BETA_ACCESS_ENABLED?.trim().toLowerCase() === "true";
}

export function getConfiguredBetaInviteCodes(): string[] {
  const raw = process.env.BETA_INVITE_CODES;
  if (!raw) {
    return [];
  }
  return raw
    .split(",")
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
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

function computeCodeFingerprint(code: string): string {
  return createHash("sha256")
    .update(`${BETA_CODE_FINGERPRINT_PREFIX}${code}`, "utf8")
    .digest("hex")
    .slice(0, 16);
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

export function mintBetaAccessCookieValue(validCode: string): string | null {
  const signingKey = resolveBetaSigningKey();
  if (!signingKey) {
    return null;
  }
  const fingerprint = computeCodeFingerprint(validCode);
  const payload = `v1.${fingerprint}`;
  const sig = createHmac("sha256", signingKey).update(payload, "utf8").digest("hex");
  return `${payload}.${sig}`;
}

export function verifyBetaAccessCookieValue(rawCookieValue: string | undefined): {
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
  const providedSigHex = match[2]!;

  const signingKey = resolveBetaSigningKey();
  if (!signingKey) {
    return { valid: false, matchedCode: null };
  }

  const expectedSigHex = createHmac("sha256", signingKey)
    .update(`v1.${fingerprint}`, "utf8")
    .digest("hex");
  const providedBuf = Buffer.from(providedSigHex, "hex");
  const expectedBuf = Buffer.from(expectedSigHex, "hex");
  if (providedBuf.length !== expectedBuf.length || !timingSafeEqual(providedBuf, expectedBuf)) {
    return { valid: false, matchedCode: null };
  }

  const configured = getConfiguredBetaInviteCodes();
  let matchedCode: string | null = null;
  for (const candidate of configured) {
    const candidateFingerprint = computeCodeFingerprint(candidate);
    if (constantTimeEqualStrings(fingerprint, candidateFingerprint)) {
      matchedCode = candidate;
    }
  }

  if (matchedCode === null) {
    return { valid: false, matchedCode: null };
  }
  return { valid: true, matchedCode };
}
