import { isIP } from "node:net";
import { NextRequest, NextResponse } from "next/server";

import {
  BETA_ACCESS_COOKIE_NAME,
  isBetaAccessEnabled,
  verifyBetaAccessCookieValue,
} from "@/lib/beta-access";
import type { CountryCode, ErrorResponse } from "@/lib/contracts";

export const SESSION_COOKIE_NAME = "commerce_ai_sessions";
export const FRONTEND_APP_VERSION = "0.1.0-rc3";

const SESSION_COOKIE_MAX_AGE_SECONDS = 86_400;
const VALID_MARKETS = new Set<CountryCode>(["EG", "SA", "AE"]);
const ALL_MARKETS_LIST: CountryCode[] = ["EG", "SA", "AE"];
const BETA_PROTECTED_V1_ROUTES = new Set([
  "chat",
  "chat/stream",
  "search",
  "feedback",
  "session-reset",
]);

const DEFAULT_BACKEND_API_URL = "http://127.0.0.1:8000";
const REQUEST_ID_RE = /^[A-Za-z0-9._:-]{1,128}$/;
const DEFAULT_V1_TIMEOUT_MS = 12_000;
const MIN_PROXY_TIMEOUT_MS = 1_000;
const MAX_PROXY_TIMEOUT_MS = 60_000;
const HEALTH_TIMEOUT_MS = 3_500;
const HEALTH_CACHE_TTL_MS = 5_000;
const HEALTH_ERROR_CACHE_TTL_MS = 1_000;
const SESSION_RESET_TIMEOUT_MS = 5_000;
const MAX_POST_BODY_BYTES = 65_536;

interface AllowedRouteSpec {
  method: "GET" | "POST";
  upstreamPath: string;
  allowSse?: boolean;
}

const ALLOWED_V1_ROUTES: Record<string, AllowedRouteSpec> = {
  markets: { method: "GET", upstreamPath: "/api/v1/markets" },
  chat: { method: "POST", upstreamPath: "/api/v1/chat" },
  "chat/stream": { method: "POST", upstreamPath: "/api/v1/chat/stream", allowSse: true },
  search: { method: "POST", upstreamPath: "/api/v1/search" },
  feedback: { method: "POST", upstreamPath: "/api/v1/feedback" },
  "session-reset": { method: "POST", upstreamPath: "" },
};

interface CachedDeepHealthResult {
  status: number;
  body: string;
  cacheControl: string;
  expiresAtMs: number;
}

const deepHealthCacheByKey = new Map<string, CachedDeepHealthResult>();
const deepHealthInFlightByKey = new Map<string, Promise<CachedDeepHealthResult>>();

export function resetHealthCacheForTests(): void {
  deepHealthCacheByKey.clear();
  deepHealthInFlightByKey.clear();
}

export function resolveBackendApiUrl(): string {
  const raw = process.env.BACKEND_API_URL;
  const candidate = raw && raw.trim().length > 0 ? raw.trim() : DEFAULT_BACKEND_API_URL;
  return candidate.replace(/\/+$/, "");
}

export function resolveV1TimeoutMs(): number {
  const raw = process.env.BACKEND_PROXY_TIMEOUT_MS?.trim();
  if (!raw) {
    return DEFAULT_V1_TIMEOUT_MS;
  }
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) {
    return DEFAULT_V1_TIMEOUT_MS;
  }
  return Math.min(MAX_PROXY_TIMEOUT_MS, Math.max(MIN_PROXY_TIMEOUT_MS, Math.trunc(parsed)));
}

/**
 * Always mint a fresh server-side UUIDv4 (ignoring browser-supplied X-Request-ID)
 * so external clients cannot spoof feedback binding keys (`F-21`).
 */
function resolveRequestId(): string {
  return crypto.randomUUID();
}

function jsonErrorResponse(
  status: number,
  error: ErrorResponse & { code?: string },
  extraHeaders?: Record<string, string>,
): NextResponse {
  return new NextResponse(JSON.stringify(error), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "X-Request-ID": error.request_id,
      "Cache-Control": "no-store",
      ...(extraHeaders ?? {}),
    },
  });
}

function sanitizeHeaderValue(value: string | null): string | null {
  if (!value) {
    return null;
  }
  const cleaned = value.replace(/[\r\n\u0000-\u001F\u007F]/g, "").trim();
  return cleaned.length > 0 ? cleaned : null;
}

/**
 * Walk `X-Forwarded-For` right-to-left and stop at the first non-IP/untrusted hop (`F-07`).
 * Preserves trusted proxy-appended client IPs even when an attacker prepends garbage on the left,
 * and never trusts spoofed entries to the left of an invalid hop.
 */
export function sanitizeTrustedForwardedFor(request: NextRequest): string | null {
  if (process.env.TRUST_PROXY_HEADERS !== "true") {
    return null;
  }
  const cleaned = sanitizeHeaderValue(request.headers.get("x-forwarded-for"));
  if (!cleaned) {
    return null;
  }
  const hops = cleaned.split(",").map((hop) => hop.trim());
  const validTrailingHops: string[] = [];
  for (let i = hops.length - 1; i >= 0; i -= 1) {
    const hop = hops[i];
    if (!hop || isIP(hop) === 0) {
      break;
    }
    validTrailingHops.unshift(hop);
  }
  if (validTrailingHops.length === 0) {
    return null;
  }
  return validTrailingHops.join(", ");
}

function isJsonContentType(rawContentType: string | null): boolean {
  if (!rawContentType) {
    return false;
  }
  const mediaType = rawContentType.split(";", 1)[0]?.trim().toLowerCase() ?? "";
  return mediaType === "application/json" || (mediaType.includes("/") && mediaType.endsWith("+json"));
}

function isSseContentType(rawContentType: string | null): boolean {
  if (!rawContentType) {
    return false;
  }
  const mediaType = rawContentType.split(";", 1)[0]?.trim().toLowerCase() ?? "";
  return mediaType === "text/event-stream";
}

function applySessionCookieUpdate(
  nextResponse: NextResponse,
  request: NextRequest,
  cookieState: ReturnType<typeof parseSessionCookieMap>,
  activeMarket: CountryCode,
  upstreamStatus: number,
  upstreamOk: boolean,
  upstreamSessionToken: string | null,
  allowSessionCookieWrite = true,
): void {
  if (upstreamStatus === 401) {
    if (cookieState.corrupted || cookieState.map[activeMarket] !== undefined) {
      const nextMap = { ...cookieState.map };
      delete nextMap[activeMarket];
      writeSessionCookie(nextResponse, request, nextMap);
    }
  } else if (allowSessionCookieWrite && upstreamOk && upstreamSessionToken) {
    if (cookieState.map[activeMarket] !== upstreamSessionToken || cookieState.corrupted) {
      const nextMap = { ...cookieState.map, [activeMarket]: upstreamSessionToken };
      writeSessionCookie(nextResponse, request, nextMap);
    }
  }
}

export function shouldUseSecureCookie(request: NextRequest): boolean {
  if (process.env.NODE_ENV === "production") {
    return true;
  }
  const forwardedProto = request.headers.get("x-forwarded-proto")?.split(",", 1)[0]?.trim().toLowerCase();
  if (forwardedProto === "https") {
    return true;
  }
  try {
    const parsedUrl = new URL(request.url);
    return parsedUrl.protocol === "https:";
  } catch {
    return false;
  }
}

function parseSessionCookieMap(rawValue: string | undefined): {
  map: Partial<Record<CountryCode, string>>;
  hadCookie: boolean;
  corrupted: boolean;
} {
  if (rawValue === undefined) {
    return { map: {}, hadCookie: false, corrupted: false };
  }
  if (!rawValue.trim()) {
    return { map: {}, hadCookie: true, corrupted: true };
  }
  try {
    const parsed: unknown = JSON.parse(rawValue);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return { map: {}, hadCookie: true, corrupted: true };
    }
    const map: Partial<Record<CountryCode, string>> = {};
    for (const [key, val] of Object.entries(parsed)) {
      if (VALID_MARKETS.has(key as CountryCode) && typeof val === "string") {
        const cleaned = sanitizeHeaderValue(val);
        if (cleaned) {
          map[key as CountryCode] = cleaned;
        }
      }
    }
    return { map, hadCookie: true, corrupted: false };
  } catch {
    return { map: {}, hadCookie: true, corrupted: true };
  }
}

function writeSessionCookie(
  response: NextResponse,
  request: NextRequest,
  sessionMap: Partial<Record<CountryCode, string>>,
): void {
  const secure = shouldUseSecureCookie(request);
  const entries = Object.entries(sessionMap).filter(
    (entry): entry is [CountryCode, string] =>
      VALID_MARKETS.has(entry[0] as CountryCode) && typeof entry[1] === "string" && entry[1].length > 0,
  );
  if (entries.length === 0) {
    response.cookies.set(SESSION_COOKIE_NAME, "", {
      httpOnly: true,
      sameSite: "lax",
      path: "/",
      secure,
      maxAge: 0,
    });
    return;
  }
  const serialized = JSON.stringify(Object.fromEntries(entries));
  response.cookies.set(SESSION_COOKIE_NAME, serialized, {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    secure,
    maxAge: SESSION_COOKIE_MAX_AGE_SECONDS,
  });
}

function resolveCountryFromJsonBody(rawBody: string | undefined): CountryCode {
  if (!rawBody) {
    return "EG";
  }
  try {
    const parsed: unknown = JSON.parse(rawBody);
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      const candidate = (parsed as Record<string, unknown>).country;
      if (typeof candidate === "string" && VALID_MARKETS.has(candidate as CountryCode)) {
        return candidate as CountryCode;
      }
    }
  } catch {
    // Let backend validate malformed JSON body as usual.
  }
  return "EG";
}

async function bestEffortDeleteBackendSession(
  request: NextRequest,
  marketToken: string,
  requestId: string,
  verifiedBetaInviteCode: string | null = null,
): Promise<void> {
  const backendBase = resolveBackendApiUrl();
  let targetUrl: string;
  try {
    const parsed = new URL("/api/v1/session", `${backendBase}/`);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return;
    }
    targetUrl = parsed.toString();
  } catch {
    return;
  }

  const forwardHeaders = new Headers();
  forwardHeaders.set("Accept", "application/json");
  forwardHeaders.set("X-Request-ID", requestId);
  forwardHeaders.set("X-Session-Token", marketToken);
  if (verifiedBetaInviteCode) {
    forwardHeaders.set("X-Beta-Invite-Code", verifiedBetaInviteCode);
  }

  const forwardedFor = sanitizeTrustedForwardedFor(request);
  if (forwardedFor) {
    forwardHeaders.set("X-Forwarded-For", forwardedFor);
  }

  const timeoutMs = Math.min(resolveV1TimeoutMs(), SESSION_RESET_TIMEOUT_MS);
  const { signal, cleanup } = createUpstreamAbortSignal(timeoutMs, request.signal);
  try {
    const res = await fetch(targetUrl, {
      method: "DELETE",
      headers: forwardHeaders,
      cache: "no-store",
      redirect: "error",
      signal,
    });
    await res.body?.cancel().catch(() => {});
  } catch {
    // Best-effort: cookie clearing must still succeed cleanly even on backend outage/timeout.
  } finally {
    cleanup();
  }
}

async function handleLocalSessionReset(
  request: NextRequest,
  requestId: string,
  verifiedBetaInviteCode: string | null = null,
): Promise<NextResponse> {
  const bounded = await readBoundedPostBody(request);
  if (!bounded.ok) {
    return jsonErrorResponse(413, {
      error_code: "payload_too_large",
      message: "Request body exceeds the maximum allowed size of 64 KiB.",
      retriable: false,
      request_id: requestId,
      details: null,
    });
  }

  let country: CountryCode = "EG";
  let allMarkets = false;
  const trimmed = bounded.body.trim();
  if (trimmed.length > 0) {
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
        return jsonErrorResponse(422, {
          error_code: "validation_error",
          message: "Request validation failed.",
          retriable: false,
          request_id: requestId,
          details: null,
        });
      }
      const record = parsed as Record<string, unknown>;
      if (record.all_markets !== undefined) {
        if (typeof record.all_markets !== "boolean") {
          return jsonErrorResponse(422, {
            error_code: "validation_error",
            message: "all_markets must be a boolean.",
            retriable: false,
            request_id: requestId,
            details: null,
          });
        }
        allMarkets = record.all_markets;
      }
      const rawCountry = record.country;
      if (rawCountry !== undefined) {
        if (typeof rawCountry !== "string" || !VALID_MARKETS.has(rawCountry as CountryCode)) {
          return jsonErrorResponse(422, {
            error_code: "validation_error",
            message: "Unsupported country code.",
            retriable: false,
            request_id: requestId,
            details: null,
          });
        }
        country = rawCountry as CountryCode;
      }
    } catch {
      return jsonErrorResponse(422, {
        error_code: "validation_error",
        message: "Malformed JSON body.",
        retriable: false,
        request_id: requestId,
        details: null,
      });
    }
  }

  const cookieState = parseSessionCookieMap(request.cookies.get(SESSION_COOKIE_NAME)?.value);

  if (allMarkets) {
    const tokensToDelete = Object.values(cookieState.map).filter(
      (token): token is string => typeof token === "string" && token.length > 0,
    );
    if (tokensToDelete.length > 0) {
      await Promise.allSettled(
        tokensToDelete.map((token) =>
          bestEffortDeleteBackendSession(
            request,
            token,
            crypto.randomUUID(),
            verifiedBetaInviteCode,
          ),
        ),
      );
    }

    const response = new NextResponse(
      JSON.stringify({ ok: true, all_markets: true, cleared_markets: ALL_MARKETS_LIST }),
      {
        status: 200,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "X-Content-Type-Options": "nosniff",
          "X-Request-ID": requestId,
          "Cache-Control": "no-store",
        },
      },
    );
    if (cookieState.hadCookie) {
      writeSessionCookie(response, request, {});
    }
    return response;
  }

  const marketToken = cookieState.map[country];
  if (marketToken) {
    await bestEffortDeleteBackendSession(request, marketToken, requestId, verifiedBetaInviteCode);
  }

  const nextMap: Partial<Record<CountryCode, string>> = { ...cookieState.map };
  delete nextMap[country];

  const response = new NextResponse(JSON.stringify({ ok: true, country }), {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "X-Request-ID": requestId,
      "Cache-Control": "no-store",
    },
  });
  if (cookieState.hadCookie) {
    writeSessionCookie(response, request, nextMap);
  }
  return response;
}

function createUpstreamAbortSignal(
  timeoutMs: number,
  requestSignal?: AbortSignal,
): { signal: AbortSignal; cleanup: () => void } {
  const timeoutSignal = AbortSignal.timeout(timeoutMs);
  if (!requestSignal) {
    return { signal: timeoutSignal, cleanup: () => {} };
  }
  if (typeof AbortSignal.any === "function") {
    try {
      return { signal: AbortSignal.any([timeoutSignal, requestSignal]), cleanup: () => {} };
    } catch {
      // Fallback below if cross-realm AbortSignal instances cannot be combined via AbortSignal.any.
    }
  }
  const controller = new AbortController();
  if (requestSignal.aborted) {
    controller.abort(requestSignal.reason);
    return { signal: controller.signal, cleanup: () => {} };
  }
  if (timeoutSignal.aborted) {
    controller.abort(timeoutSignal.reason);
    return { signal: controller.signal, cleanup: () => {} };
  }
  const onRequestAbort = () => controller.abort(requestSignal.reason);
  const onTimeoutAbort = () => controller.abort(timeoutSignal.reason);
  requestSignal.addEventListener("abort", onRequestAbort, { once: true });
  timeoutSignal.addEventListener("abort", onTimeoutAbort, { once: true });
  return {
    signal: controller.signal,
    cleanup: () => {
      requestSignal.removeEventListener("abort", onRequestAbort);
      timeoutSignal.removeEventListener("abort", onTimeoutAbort);
    },
  };
}

export async function readBoundedPostBody(
  request: NextRequest,
): Promise<{ ok: true; body: string } | { ok: false }> {
  const rawLength = request.headers.get("content-length")?.trim();
  if (rawLength && /^\d+$/.test(rawLength)) {
    const declaredBytes = Number(rawLength);
    if (Number.isFinite(declaredBytes) && declaredBytes > MAX_POST_BODY_BYTES) {
      return { ok: false };
    }
  }

  if (request.body) {
    const reader = request.body.getReader();
    const chunks: Uint8Array[] = [];
    let totalBytes = 0;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        if (value) {
          totalBytes += value.byteLength;
          if (totalBytes > MAX_POST_BODY_BYTES) {
            await reader.cancel().catch(() => {});
            return { ok: false };
          }
          chunks.push(value);
        }
      }
    } finally {
      reader.releaseLock();
    }

    const merged = new Uint8Array(totalBytes);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return { ok: true, body: new TextDecoder().decode(merged) };
  }

  const text = await request.text();
  if (Buffer.byteLength(text, "utf8") > MAX_POST_BODY_BYTES) {
    return { ok: false };
  }
  return { ok: true, body: text };
}

function hasPathTraversalOrBadEncoding(request: NextRequest, segments: string[]): boolean {
  const pathname = request.nextUrl?.pathname ?? "";
  const lowerPath = pathname.toLowerCase();
  if (
    lowerPath.includes("%2e") ||
    lowerPath.includes("%2f") ||
    lowerPath.includes("%5c") ||
    pathname.includes("\\") ||
    pathname.includes("..")
  ) {
    return true;
  }

  for (const segment of segments) {
    const trimmed = segment.trim();
    if (!trimmed || trimmed === "." || trimmed === ".." || trimmed.includes("\\")) {
      return true;
    }
    const lowerSeg = trimmed.toLowerCase();
    if (lowerSeg.includes("%2e") || lowerSeg.includes("%2f") || lowerSeg.includes("%5c")) {
      return true;
    }
  }
  return false;
}

async function forwardToBackend(
  request: NextRequest,
  upstreamPath: string,
  timeoutMs: number,
  requestId: string,
  options: {
    manageSessionCookie?: boolean;
    allowSessionCookieWrite?: boolean;
    allowSse?: boolean;
    verifiedBetaInviteCode?: string | null;
  } = {},
): Promise<NextResponse> {
  const backendBase = resolveBackendApiUrl();
  let targetUrl: string;
  try {
    const parsed = new URL(upstreamPath, `${backendBase}/`);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new Error("Invalid upstream protocol");
    }
    targetUrl = parsed.toString();
  } catch {
    return jsonErrorResponse(503, {
      error_code: "backend_unreachable",
      message: "Backend service is temporarily unavailable.",
      retriable: true,
      request_id: requestId,
      details: null,
    });
  }

  const forwardHeaders = new Headers();
  forwardHeaders.set("Accept", sanitizeHeaderValue(request.headers.get("accept")) ?? "application/json");
  forwardHeaders.set("X-Request-ID", requestId);

  // Strip any client-spoofed beta headers; inject strictly from server-verified cookie.
  forwardHeaders.delete("X-Beta-Invite-Code");
  forwardHeaders.delete("X-Beta-Access-Token");
  if (options.verifiedBetaInviteCode) {
    forwardHeaders.set("X-Beta-Invite-Code", options.verifiedBetaInviteCode);
  }

  const forwardedFor = sanitizeTrustedForwardedFor(request);
  if (forwardedFor) {
    forwardHeaders.set("X-Forwarded-For", forwardedFor);
  }

  const method = request.method.toUpperCase();
  let body: string | undefined;
  if (method === "POST") {
    forwardHeaders.set(
      "Content-Type",
      sanitizeHeaderValue(request.headers.get("content-type")) ?? "application/json",
    );
    const bounded = await readBoundedPostBody(request);
    if (!bounded.ok) {
      return jsonErrorResponse(413, {
        error_code: "payload_too_large",
        message: "Request body exceeds the maximum allowed size of 64 KiB.",
        retriable: false,
        request_id: requestId,
        details: null,
      });
    }
    body = bounded.body;
  }

  const manageCookie = options.manageSessionCookie === true;
  const activeMarket = manageCookie ? resolveCountryFromJsonBody(body) : "EG";
  const cookieState = manageCookie
    ? parseSessionCookieMap(request.cookies.get(SESSION_COOKIE_NAME)?.value)
    : { map: {}, hadCookie: false, corrupted: false };

  if (manageCookie) {
    // Strip any browser-supplied X-Session-Token and inject strictly from HttpOnly cookie map.
    forwardHeaders.delete("X-Session-Token");
    const marketToken = cookieState.map[activeMarket];
    if (marketToken) {
      forwardHeaders.set("X-Session-Token", marketToken);
    }
  }

  const { signal, cleanup } = createUpstreamAbortSignal(timeoutMs, request.signal);
  let upstreamResponse: Response;
  let deferCleanupToStream = false;
  try {
    upstreamResponse = await fetch(targetUrl, {
      method,
      headers: forwardHeaders,
      body,
      cache: "no-store",
      redirect: "error",
      signal,
    });

    const rawUpstreamRequestId = sanitizeHeaderValue(upstreamResponse.headers.get("x-request-id"));
    const effectiveRequestId =
      rawUpstreamRequestId && REQUEST_ID_RE.test(rawUpstreamRequestId)
        ? rawUpstreamRequestId
        : requestId;

    const degradedMode = sanitizeHeaderValue(upstreamResponse.headers.get("x-degraded-mode"));
    // Never expose X-Session-Token to browser JavaScript.
    const upstreamSessionToken = sanitizeHeaderValue(
      upstreamResponse.headers.get("x-session-token"),
    );

    if (
      options.allowSse &&
      upstreamResponse.status === 200 &&
      isSseContentType(upstreamResponse.headers.get("content-type")) &&
      upstreamResponse.body !== null
    ) {
      deferCleanupToStream = true;
      const upstreamBody = upstreamResponse.body;
      const reader = upstreamBody.getReader();
      let cleanedUp = false;
      const finalizeCleanup = () => {
        if (!cleanedUp) {
          cleanedUp = true;
          cleanup();
        }
      };

      const passthroughStream = new ReadableStream<Uint8Array>({
        async pull(controller) {
          try {
            const { done, value } = await reader.read();
            if (done) {
              finalizeCleanup();
              controller.close();
              return;
            }
            if (value && value.byteLength > 0) {
              controller.enqueue(value);
            }
          } catch (streamErr) {
            finalizeCleanup();
            controller.error(streamErr);
          }
        },
        async cancel(reason) {
          finalizeCleanup();
          await reader.cancel(reason).catch(() => {});
        },
      });

      const sseHeaders = new Headers();
      sseHeaders.set("Content-Type", "text/event-stream; charset=utf-8");
      sseHeaders.set("Cache-Control", "no-cache, no-store, no-transform");
      sseHeaders.set("X-Accel-Buffering", "no");
      sseHeaders.set("X-Content-Type-Options", "nosniff");
      sseHeaders.set("X-Request-ID", effectiveRequestId);
      if (degradedMode) {
        sseHeaders.set("X-Degraded-Mode", degradedMode);
      }

      const nextResponse = new NextResponse(passthroughStream, {
        status: 200,
        headers: sseHeaders,
      });

      if (manageCookie) {
        applySessionCookieUpdate(
          nextResponse,
          request,
          cookieState,
          activeMarket,
          upstreamResponse.status,
          upstreamResponse.ok,
          upstreamSessionToken,
          options.allowSessionCookieWrite !== false,
        );
      }
      return nextResponse;
    }

    const responseText = await upstreamResponse.text();

    let isValidJson = false;
    if (isJsonContentType(upstreamResponse.headers.get("content-type"))) {
      try {
        JSON.parse(responseText);
        isValidJson = true;
      } catch {
        isValidJson = false;
      }
    }

    if (!isValidJson) {
      const isUpstreamServerError = upstreamResponse.status >= 500;
      return jsonErrorResponse(isUpstreamServerError ? upstreamResponse.status : 502, {
        error_code: isUpstreamServerError ? "backend_unreachable" : "upstream_invalid_response",
        message: isUpstreamServerError
          ? "Backend service is temporarily unavailable."
          : "Backend service returned an invalid response.",
        retriable: true,
        request_id: effectiveRequestId,
        details: null,
      });
    }

    const responseHeaders = new Headers();
    responseHeaders.set("Content-Type", "application/json; charset=utf-8");
    responseHeaders.set("X-Content-Type-Options", "nosniff");
    responseHeaders.set("X-Request-ID", effectiveRequestId);
    responseHeaders.set("Cache-Control", "no-store");

    const retryAfter = sanitizeHeaderValue(upstreamResponse.headers.get("retry-after"));
    if (retryAfter) {
      responseHeaders.set("Retry-After", retryAfter);
    }

    if (degradedMode) {
      responseHeaders.set("X-Degraded-Mode", degradedMode);
    }

    const nextResponse = new NextResponse(responseText, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });

    if (manageCookie) {
      applySessionCookieUpdate(
        nextResponse,
        request,
        cookieState,
        activeMarket,
        upstreamResponse.status,
        upstreamResponse.ok,
        upstreamSessionToken,
        options.allowSessionCookieWrite !== false,
      );
    }

    return nextResponse;
  } catch {
    return jsonErrorResponse(503, {
      error_code: "backend_unreachable",
      message: "Backend service is temporarily unavailable.",
      retriable: true,
      request_id: requestId,
      details: null,
    });
  } finally {
    if (!deferCleanupToStream) {
      cleanup();
    }
  }
}

export async function proxyV1Request(
  request: NextRequest,
  context: { params: Promise<{ path?: string[] }> },
): Promise<NextResponse> {
  const requestId = resolveRequestId();
  const resolvedParams = await context.params;
  const segments = resolvedParams.path ?? [];

  const isAllowedSegmentCount =
    segments.length === 1 ||
    (segments.length === 2 && segments[0] === "chat" && segments[1] === "stream");

  if (hasPathTraversalOrBadEncoding(request, segments) || !isAllowedSegmentCount) {
    return jsonErrorResponse(404, {
      error_code: "route_not_found",
      message: "Requested API route was not found.",
      retriable: false,
      request_id: requestId,
      details: null,
    });
  }

  const routeKey = segments.join("/");
  const routeSpec = Object.prototype.hasOwnProperty.call(ALLOWED_V1_ROUTES, routeKey)
    ? ALLOWED_V1_ROUTES[routeKey]
    : undefined;

  if (!routeSpec) {
    return jsonErrorResponse(404, {
      error_code: "route_not_found",
      message: "Requested API route was not found.",
      retriable: false,
      request_id: requestId,
      details: null,
    });
  }

  const method = request.method.toUpperCase();
  if (method !== routeSpec.method) {
    return jsonErrorResponse(
      405,
      {
        error_code: "method_not_allowed",
        message: `Method ${method} is not allowed on this route.`,
        retriable: false,
        request_id: requestId,
        details: null,
      },
      { Allow: routeSpec.method },
    );
  }

  let verifiedBetaInviteCode: string | null = null;
  if (isBetaAccessEnabled() && BETA_PROTECTED_V1_ROUTES.has(routeKey)) {
    const betaCookie = request.cookies.get(BETA_ACCESS_COOKIE_NAME)?.value;
    const verification = verifyBetaAccessCookieValue(betaCookie);
    if (!verification.valid || !verification.matchedCode) {
      return jsonErrorResponse(403, {
        code: "beta_invite_required",
        error_code: "beta_invite_required",
        message: "A valid closed-beta invite code is required to access this service.",
        retriable: false,
        request_id: requestId,
        details: null,
      });
    }
    verifiedBetaInviteCode = verification.matchedCode;
  }

  if (routeKey === "session-reset") {
    return handleLocalSessionReset(request, requestId, verifiedBetaInviteCode);
  }

  return forwardToBackend(request, routeSpec.upstreamPath, resolveV1TimeoutMs(), requestId, {
    manageSessionCookie:
      routeKey === "chat" ||
      routeKey === "chat/stream" ||
      routeKey === "search" ||
      routeKey === "feedback",
    allowSessionCookieWrite: routeKey !== "feedback",
    allowSse: routeSpec.allowSse === true,
    verifiedBetaInviteCode,
  });
}

function isDeepHealthRequested(request: NextRequest): boolean {
  if (request.nextUrl?.searchParams?.get("deep") === "1") {
    return true;
  }
  try {
    return new URL(request.url).searchParams.get("deep") === "1";
  } catch {
    return false;
  }
}

async function fetchDeepHealthCached(
  requestId: string,
): Promise<CachedDeepHealthResult> {
  const isProd = process.env.NODE_ENV === "production";
  const backendBase = resolveBackendApiUrl();
  const cacheKey = `${backendBase}|${isProd ? "prod" : "dev"}`;
  const nowMs = Date.now();

  const cached = deepHealthCacheByKey.get(cacheKey);
  if (cached && cached.expiresAtMs > nowMs) {
    return cached;
  }

  const existingInFlight = deepHealthInFlightByKey.get(cacheKey);
  if (existingInFlight) {
    return existingInFlight;
  }

  const probePromise = (async (): Promise<CachedDeepHealthResult> => {
    let targetUrl: string;
    try {
      const parsed = new URL("/health", `${backendBase}/`);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
        throw new Error("Invalid upstream protocol");
      }
      targetUrl = parsed.toString();
    } catch {
      const errorEntry: CachedDeepHealthResult = {
        status: 503,
        body: JSON.stringify({
          error_code: "backend_unreachable",
          message: "Backend service is temporarily unavailable.",
          retriable: true,
          request_id: requestId,
          details: null,
        }),
        cacheControl: "no-store",
        expiresAtMs: Date.now() + HEALTH_ERROR_CACHE_TTL_MS,
      };
      deepHealthCacheByKey.set(cacheKey, errorEntry);
      return errorEntry;
    }

    const { signal, cleanup } = createUpstreamAbortSignal(HEALTH_TIMEOUT_MS);
    try {
      const upstreamResponse = await fetch(targetUrl, {
        method: "GET",
        headers: {
          Accept: "application/json",
          "X-Request-ID": requestId,
        },
        cache: "no-store",
        redirect: "error",
        signal,
      });

      const responseText = await upstreamResponse.text();
      let parsedBody: unknown = null;
      if (isJsonContentType(upstreamResponse.headers.get("content-type"))) {
        try {
          parsedBody = JSON.parse(responseText);
        } catch {
          parsedBody = null;
        }
      }

      if (
        !upstreamResponse.ok ||
        typeof parsedBody !== "object" ||
        parsedBody === null ||
        Array.isArray(parsedBody)
      ) {
        const errorStatus = upstreamResponse.status >= 500 ? upstreamResponse.status : 503;
        const errorEntry: CachedDeepHealthResult = {
          status: errorStatus,
          body: JSON.stringify({
            error_code: "backend_unreachable",
            message: "Backend service is temporarily unavailable.",
            retriable: true,
            request_id: requestId,
            details: null,
          }),
          cacheControl: "no-store",
          expiresAtMs: Date.now() + HEALTH_ERROR_CACHE_TTL_MS,
        };
        deepHealthCacheByKey.set(cacheKey, errorEntry);
        return errorEntry;
      }

      const record = parsedBody as Record<string, unknown>;
      const safeStatus = record.status === "ok" ? "ok" : "degraded";
      const safeVersion =
        typeof record.version === "string" && record.version.trim().length > 0
          ? record.version.trim()
          : FRONTEND_APP_VERSION;

      const sanitizedPayload = isProd
        ? {
            status: safeStatus,
            version: safeVersion,
          }
        : {
            ...record,
            status: safeStatus,
            version: safeVersion,
          };

      const okEntry: CachedDeepHealthResult = {
        status: 200,
        body: JSON.stringify(sanitizedPayload),
        cacheControl: "public, max-age=5",
        expiresAtMs: Date.now() + HEALTH_CACHE_TTL_MS,
      };
      deepHealthCacheByKey.set(cacheKey, okEntry);
      return okEntry;
    } catch {
      const errorEntry: CachedDeepHealthResult = {
        status: 503,
        body: JSON.stringify({
          error_code: "backend_unreachable",
          message: "Backend service is temporarily unavailable.",
          retriable: true,
          request_id: requestId,
          details: null,
        }),
        cacheControl: "no-store",
        expiresAtMs: Date.now() + HEALTH_ERROR_CACHE_TTL_MS,
      };
      deepHealthCacheByKey.set(cacheKey, errorEntry);
      return errorEntry;
    } finally {
      cleanup();
    }
  })();

  deepHealthInFlightByKey.set(cacheKey, probePromise);
  try {
    return await probePromise;
  } finally {
    if (deepHealthInFlightByKey.get(cacheKey) === probePromise) {
      deepHealthInFlightByKey.delete(cacheKey);
    }
  }
}

export async function proxyHealthRequest(request: NextRequest): Promise<NextResponse> {
  const requestId = resolveRequestId();
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    return jsonErrorResponse(
      405,
      {
        error_code: "method_not_allowed",
        message: `Method ${method} is not allowed on this route.`,
        retriable: false,
        request_id: requestId,
        details: null,
      },
      { Allow: "GET, HEAD" },
    );
  }

  // Static lightweight cached response by default — zero unbounded backend fan-out (`F-75`/`F-82`).
  if (!isDeepHealthRequested(request)) {
    const headers = {
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "X-Request-ID": requestId,
      "Cache-Control": "public, max-age=5",
    };
    if (method === "HEAD") {
      return new NextResponse(null, { status: 200, headers });
    }
    return new NextResponse(
      JSON.stringify({ status: "ok", version: FRONTEND_APP_VERSION }),
      { status: 200, headers },
    );
  }

  const result = await fetchDeepHealthCached(requestId);
  const headers = {
    "Content-Type": "application/json; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "X-Request-ID": requestId,
    "Cache-Control": result.cacheControl,
  };
  if (method === "HEAD") {
    return new NextResponse(null, { status: result.status, headers });
  }
  return new NextResponse(result.body, { status: result.status, headers });
}

export async function handleLivezRequest(request: NextRequest): Promise<NextResponse> {
  const requestId = resolveRequestId();
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    return jsonErrorResponse(
      405,
      {
        error_code: "method_not_allowed",
        message: `Method ${method} is not allowed on this route.`,
        retriable: false,
        request_id: requestId,
        details: null,
      },
      { Allow: "GET, HEAD" },
    );
  }

  const headers = {
    "Content-Type": "application/json; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "X-Request-ID": requestId,
    "Cache-Control": "no-store",
  };
  if (method === "HEAD") {
    return new NextResponse(null, { status: 200, headers });
  }
  return new NextResponse(
    JSON.stringify({ status: "ok", version: FRONTEND_APP_VERSION }),
    { status: 200, headers },
  );
}
