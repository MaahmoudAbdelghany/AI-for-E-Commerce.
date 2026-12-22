import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  dynamic as betaAccessDynamic,
  GET as betaAccessGet,
  POST as betaAccessPost,
} from "@/app/api/beta-access/route";
import * as healthRouteModule from "@/app/api/health/route";
import {
  dynamic as healthDynamic,
  GET as healthGet,
  HEAD as healthHead,
} from "@/app/api/health/route";
import * as livezRouteModule from "@/app/api/livez/route";
import {
  dynamic as livezDynamic,
  GET as livezGet,
  HEAD as livezHead,
} from "@/app/api/livez/route";
import {
  DELETE as v1Delete,
  dynamic as v1Dynamic,
  GET as v1Get,
  HEAD as v1Head,
  PATCH as v1Patch,
  POST as v1Post,
  PUT as v1Put,
} from "@/app/api/v1/[...path]/route";
import {
  BETA_ACCESS_COOKIE_MAX_AGE_SECONDS,
  BETA_ACCESS_COOKIE_NAME,
  BETA_UNLOCK_MAX_INVALID_ATTEMPTS,
  getBetaAttemptBucketKeysForTests,
  mintBetaAccessCookieValue,
  resetBetaAttemptLimiterForTests,
} from "@/lib/beta-access";
import {
  FRONTEND_APP_VERSION,
  proxyHealthRequest,
  resetHealthCacheForTests,
  resolveV1TimeoutMs,
  sanitizeTrustedForwardedFor,
  SESSION_COOKIE_NAME,
} from "@/lib/proxy";
import nextConfig, { buildContentSecurityPolicy } from "../../next.config";

const UUID_V4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

describe("runtime proxy Route Handlers (integration & security)", () => {
  const originalBackendUrl = process.env.BACKEND_API_URL;
  const originalTrustProxyHeaders = process.env.TRUST_PROXY_HEADERS;
  const originalProxyTimeoutMs = process.env.BACKEND_PROXY_TIMEOUT_MS;
  const originalBetaEnabled = process.env.BETA_ACCESS_ENABLED;
  const originalBetaCodes = process.env.BETA_INVITE_CODES;
  const originalBetaSecret = process.env.BETA_ACCESS_SIGNING_SECRET;
  const originalSessionSecret = process.env.SESSION_SIGNING_SECRET;

  beforeEach(() => {
    delete process.env.TRUST_PROXY_HEADERS;
    delete process.env.BACKEND_PROXY_TIMEOUT_MS;
    delete process.env.BETA_ACCESS_ENABLED;
    delete process.env.BETA_INVITE_CODES;
    delete process.env.BETA_ACCESS_SIGNING_SECRET;
    delete process.env.SESSION_SIGNING_SECRET;
    resetHealthCacheForTests();
    resetBetaAttemptLimiterForTests();
  });

  afterEach(() => {
    if (originalBackendUrl === undefined) {
      delete process.env.BACKEND_API_URL;
    } else {
      process.env.BACKEND_API_URL = originalBackendUrl;
    }
    if (originalTrustProxyHeaders === undefined) {
      delete process.env.TRUST_PROXY_HEADERS;
    } else {
      process.env.TRUST_PROXY_HEADERS = originalTrustProxyHeaders;
    }
    if (originalProxyTimeoutMs === undefined) {
      delete process.env.BACKEND_PROXY_TIMEOUT_MS;
    } else {
      process.env.BACKEND_PROXY_TIMEOUT_MS = originalProxyTimeoutMs;
    }
    if (originalBetaEnabled === undefined) {
      delete process.env.BETA_ACCESS_ENABLED;
    } else {
      process.env.BETA_ACCESS_ENABLED = originalBetaEnabled;
    }
    if (originalBetaCodes === undefined) {
      delete process.env.BETA_INVITE_CODES;
    } else {
      process.env.BETA_INVITE_CODES = originalBetaCodes;
    }
    if (originalBetaSecret === undefined) {
      delete process.env.BETA_ACCESS_SIGNING_SECRET;
    } else {
      process.env.BETA_ACCESS_SIGNING_SECRET = originalBetaSecret;
    }
    if (originalSessionSecret === undefined) {
      delete process.env.SESSION_SIGNING_SECRET;
    } else {
      process.env.SESSION_SIGNING_SECRET = originalSessionSecret;
    }
    resetHealthCacheForTests();
    resetBetaAttemptLimiterForTests();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("emits full F-10 CSP (matching F-100 image CDNs), HSTS, and Permissions-Policy headers in next.config.ts", async () => {
    const headerRules = await nextConfig.headers?.();
    expect(headerRules).toBeDefined();
    const globalRule = headerRules?.find((rule) => rule.source === "/:path*");
    expect(globalRule).toBeDefined();
    const headerMap = new Map(globalRule!.headers.map((h) => [h.key, h.value]));

    expect(headerMap.get("X-Content-Type-Options")).toBe("nosniff");
    expect(headerMap.get("X-Frame-Options")).toBe("DENY");
    expect(headerMap.get("Referrer-Policy")).toBe("strict-origin-when-cross-origin");
    expect(headerMap.get("Strict-Transport-Security")).toBe(
      "max-age=31536000; includeSubDomains",
    );
    expect(headerMap.get("Permissions-Policy")).toBe(
      "camera=(), microphone=(), geolocation=(), payment=()",
    );

    const csp = headerMap.get("Content-Security-Policy") ?? "";
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("base-uri 'self'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("form-action 'self'");
    expect(csp).toContain("https://*.nooncdn.com");
    expect(csp).toContain("https://m.media-amazon.com");
    expect(csp).toContain("https://*.ssl-images-amazon.com");
    expect(csp).toContain("https://*.gstatic.com");
    expect(csp).toContain("https://*.googleusercontent.com");
    expect(csp).toContain("data:");

    const prodCsp = buildContentSecurityPolicy("production");
    expect(prodCsp).toContain("script-src 'self' 'unsafe-inline'");
    expect(prodCsp).not.toContain("'unsafe-eval'");
  });

  it("v1 proxy forwards allowlisted routes, always mints fresh server UUIDv4 X-Request-ID (F-21), and omits untrusted X-Forwarded-For by default", async () => {
    expect(v1Dynamic).toBe("force-dynamic");
    process.env.BACKEND_API_URL = "http://runtime-backend.internal:8080/";

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            markets: [],
            default_country: "EG",
            default_store: "both",
            request_id: "up-mkt-1",
          }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": "up-mkt-1",
            },
          },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error_code: "rate_limit_exceeded",
            message: "Rate limit exceeded. Please retry later.",
            retriable: true,
            request_id: "up-chat-429",
            details: null,
          }),
          {
            status: 429,
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": "up-chat-429",
              "Retry-After": "30",
            },
          },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error_code: "validation_error",
            message: "Request validation failed.",
            retriable: false,
            request_id: "up-search-422",
            details: [{ loc: ["body", "query"], msg: "blank" }],
          }),
          {
            status: 422,
            headers: {
              "Content-Type": "application/problem+json; charset=utf-8",
              "X-Request-ID": "up-search-422",
            },
          },
        ),
      );

    vi.stubGlobal("fetch", fetchMock);

    const marketsRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        method: "GET",
        headers: {
          Accept: "application/json",
          "X-Request-ID": "client-spoofed-req-1",
          "X-Forwarded-For": "203.0.113.5",
        },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );

    expect(marketsRes.status).toBe(200);
    expect(marketsRes.headers.get("x-request-id")).toBe("up-mkt-1");
    expect(marketsRes.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(marketsRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(await marketsRes.json()).toMatchObject({ request_id: "up-mkt-1" });

    const chatBody = JSON.stringify({ message: "سماعة أنكر" });
    const chatRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Request-ID": "client-spoofed-req-2",
        },
        body: chatBody,
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );

    expect(chatRes.status).toBe(429);
    expect(chatRes.headers.get("retry-after")).toBe("30");
    expect(chatRes.headers.get("x-request-id")).toBe("up-chat-429");
    expect(chatRes.headers.get("x-content-type-options")).toBe("nosniff");

    const searchBody = JSON.stringify({ query: "   " });
    const searchRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: searchBody,
      }),
      { params: Promise.resolve({ path: ["search"] }) },
    );

    expect(searchRes.status).toBe(422);
    expect(searchRes.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(searchRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(await searchRes.json()).toMatchObject({ error_code: "validation_error" });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "http://runtime-backend.internal:8080/api/v1/markets",
      expect.objectContaining({
        method: "GET",
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );
    const firstHeaders = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    expect(firstHeaders.get("accept")).toBe("application/json");
    // F-21: caller-supplied X-Request-ID must NEVER be forwarded; fresh UUIDv4 minted server-side
    expect(firstHeaders.get("x-request-id")).toMatch(UUID_V4_RE);
    expect(firstHeaders.get("x-request-id")).not.toBe("client-spoofed-req-1");
    expect(firstHeaders.get("x-forwarded-for")).toBeNull();

    const secondHeaders = fetchMock.mock.calls[1]?.[1]?.headers as Headers;
    expect(secondHeaders.get("content-type")).toBe("application/json");
    expect(secondHeaders.get("x-request-id")).toMatch(UUID_V4_RE);
    expect(secondHeaders.get("x-request-id")).not.toBe("client-spoofed-req-2");
    expect(secondHeaders.get("x-request-id")).not.toBe(firstHeaders.get("x-request-id"));

    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "http://runtime-backend.internal:8080/api/v1/search",
      expect.objectContaining({
        method: "POST",
        body: searchBody,
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );
  });

  it("sanitizeTrustedForwardedFor walks right-to-left stopping at first non-IP hop (F-07 / #8 trap #4)", () => {
    process.env.TRUST_PROXY_HEADERS = "true";

    // Attacker prepends garbage hop before ALB-appended client IP -> preserves client IP!
    expect(
      sanitizeTrustedForwardedFor(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          headers: { "X-Forwarded-For": "x, 203.0.113.5" },
        }),
      ),
    ).toBe("203.0.113.5");

    // Attacker prepends spoofed IP + garbage before ALB chain -> preserves ONLY trailing valid hops!
    expect(
      sanitizeTrustedForwardedFor(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          headers: { "X-Forwarded-For": "198.51.100.1, x, 203.0.113.5, 10.0.1.10" },
        }),
      ),
    ).toBe("203.0.113.5, 10.0.1.10");

    // Valid IPv4 + IPv6 chain preserved intact
    expect(
      sanitizeTrustedForwardedFor(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          headers: { "X-Forwarded-For": "203.0.113.5, 2001:db8::1" },
        }),
      ),
    ).toBe("203.0.113.5, 2001:db8::1");

    // Empty hop between attacker and real IP stops cleanly
    expect(
      sanitizeTrustedForwardedFor(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          headers: { "X-Forwarded-For": "x, , 203.0.113.5" },
        }),
      ),
    ).toBe("203.0.113.5");

    // Invalid rightmost hop returns null (never trusts left hop when proxy itself sent junk)
    expect(
      sanitizeTrustedForwardedFor(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          headers: { "X-Forwarded-For": "203.0.113.5, spoofed.host" },
        }),
      ),
    ).toBeNull();

    // Disabled by default when TRUST_PROXY_HEADERS !== "true"
    delete process.env.TRUST_PROXY_HEADERS;
    expect(
      sanitizeTrustedForwardedFor(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          headers: { "X-Forwarded-For": "x, 203.0.113.5" },
        }),
      ),
    ).toBeNull();
  });

  it("health route exports ONLY GET & HEAD (F-75), serves static cached non-fan-out default, coalesces ?deep=1 with prod redaction, and exposes /api/livez (F-82)", async () => {
    expect(healthDynamic).toBe("force-dynamic");
    expect(livezDynamic).toBe("force-dynamic");

    // F-75: POST, PUT, PATCH, DELETE must NOT be exported from /api/health/route.ts
    expect("GET" in healthRouteModule).toBe(true);
    expect("HEAD" in healthRouteModule).toBe(true);
    expect("POST" in healthRouteModule).toBe(false);
    expect("PUT" in healthRouteModule).toBe(false);
    expect("PATCH" in healthRouteModule).toBe(false);
    expect("DELETE" in healthRouteModule).toBe(false);

    expect("GET" in livezRouteModule).toBe(true);
    expect("HEAD" in livezRouteModule).toBe(true);
    expect("POST" in livezRouteModule).toBe(false);

    // Defensive check on proxyHealthRequest directly for non-GET/HEAD methods
    const badMethodRes = await proxyHealthRequest(
      new NextRequest("http://localhost:3000/api/health", { method: "POST" }),
    );
    expect(badMethodRes.status).toBe(405);
    expect(badMethodRes.headers.get("allow")).toBe("GET, HEAD");
    expect(badMethodRes.headers.get("x-request-id")).toMatch(UUID_V4_RE);

    process.env.BACKEND_API_URL = "http://secret-backend.internal:9123";
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    // 1. Default GET & HEAD /api/health -> static cached response, ZERO backend calls even under burst
    const burstStatic = await Promise.all(
      Array.from({ length: 10 }, () =>
        healthGet(new NextRequest("http://localhost:3000/api/health")),
      ),
    );
    for (const res of burstStatic) {
      expect(res.status).toBe(200);
      expect(res.headers.get("cache-control")).toBe("public, max-age=5");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      expect(res.headers.get("x-request-id")).toMatch(UUID_V4_RE);
      const body = (await res.json()) as Record<string, unknown>;
      expect(body).toEqual({ status: "ok", version: FRONTEND_APP_VERSION });
      expect(body.app_env).toBeUndefined();
      expect(body.catalog_mode).toBeUndefined();
      expect(body.llm_mode).toBeUndefined();
    }
    const headStatic = await healthHead(
      new NextRequest("http://localhost:3000/api/health", { method: "HEAD" }),
    );
    expect(headStatic.status).toBe(200);
    expect(await headStatic.text()).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();

    // 2. GET & HEAD /api/livez -> static no-store liveness with ZERO backend calls
    const livezRes = await livezGet(new NextRequest("http://localhost:3000/api/livez"));
    expect(livezRes.status).toBe(200);
    expect(livezRes.headers.get("cache-control")).toBe("no-store");
    expect(await livezRes.json()).toEqual({ status: "ok", version: FRONTEND_APP_VERSION });
    const livezHeadRes = await livezHead(
      new NextRequest("http://localhost:3000/api/livez", { method: "HEAD" }),
    );
    expect(livezHeadRes.status).toBe(200);
    expect(await livezHeadRes.text()).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();

    // 3. ?deep=1 uses 5s TTL + single-flight coalescing (10 concurrent calls -> strictly 1 backend call)
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          status: "ok",
          app_env: "development",
          catalog_mode: "seed",
          llm_mode: "fake",
          cache_backend: "memory",
          session_backend: "sqlite",
          version: "0.1.0-rc3",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const deepBurst = await Promise.all(
      Array.from({ length: 10 }, () =>
        healthGet(new NextRequest("http://localhost:3000/api/health?deep=1")),
      ),
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(await deepBurst[0]!.json()).toMatchObject({
      status: "ok",
      catalog_mode: "seed",
      version: "0.1.0-rc3",
    });

    // Repeat ?deep=1 within 5s TTL serves cached result with 0 extra upstream calls
    const deepCached = await healthGet(new NextRequest("http://localhost:3000/api/health?deep=1"));
    expect(deepCached.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 4. NODE_ENV === "production" strictly redacts internal backend modes even on ?deep=1 (F-82)
    vi.stubEnv("NODE_ENV", "production");
    resetHealthCacheForTests();
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          status: "degraded",
          app_env: "production",
          catalog_mode: "serper",
          llm_mode: "live",
          cache_backend: "redis",
          session_backend: "postgres",
          version: "0.1.0-rc3",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const prodDeepRes = await healthGet(new NextRequest("http://localhost:3000/api/health?deep=1"));
    expect(prodDeepRes.status).toBe(200);
    const prodDeepJson = (await prodDeepRes.json()) as Record<string, unknown>;
    expect(prodDeepJson).toEqual({ status: "degraded", version: "0.1.0-rc3" });
    expect(prodDeepJson.app_env).toBeUndefined();
    expect(prodDeepJson.catalog_mode).toBeUndefined();
    expect(prodDeepJson.llm_mode).toBeUndefined();
    expect(prodDeepJson.cache_backend).toBeUndefined();
    expect(prodDeepJson.session_backend).toBeUndefined();

    // 5. ?deep=1 outage returns sanitized 503 without leaking internal hostnames
    resetHealthCacheForTests();
    fetchMock.mockRejectedValueOnce(
      new Error("connect ECONNREFUSED http://secret-backend.internal:9123"),
    );
    const outageRes = await healthGet(new NextRequest("http://localhost:3000/api/health?deep=1"));
    expect(outageRes.status).toBe(503);
    expect(outageRes.headers.get("cache-control")).toBe("no-store");
    const outageJson = (await outageRes.json()) as {
      error_code: string;
      message: string;
      retriable: boolean;
      request_id: string;
      details: unknown;
    };
    expect(outageJson).toMatchObject({
      error_code: "backend_unreachable",
      retriable: true,
      details: null,
    });
    expect(outageJson.request_id).toMatch(UUID_V4_RE);
    expect(outageJson.message).not.toContain("secret-backend.internal");
    expect(outageJson.message).not.toContain("9123");
    expect(outageJson.message).not.toContain("ECONNREFUSED");
  });

  it("v1 proxy rejects empty/non-allowlisted paths, traversal segments, and wrong HTTP methods with server-minted UUIDv4 X-Request-ID", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    const notFoundCases: Array<{ url: string; path: string[] }> = [
      { url: "http://localhost:3000/api/v1", path: [] },
      { url: "http://localhost:3000/api/v1/admin", path: ["admin"] },
      { url: "http://localhost:3000/api/v1/openapi.json", path: ["openapi.json"] },
      { url: "http://localhost:3000/api/v1/..", path: [".."] },
      { url: "http://localhost:3000/api/v1/%2e%2e", path: ["%2e%2e"] },
      { url: "http://localhost:3000/api/v1/markets/extra", path: ["markets", "extra"] },
    ];

    for (const testCase of notFoundCases) {
      const res = await v1Get(
        new NextRequest(testCase.url, {
          method: "GET",
          headers: { "X-Request-ID": "spoofed-404-trace" },
        }),
        { params: Promise.resolve({ path: testCase.path }) },
      );
      expect(res.status).toBe(404);
      const headerId = res.headers.get("x-request-id") ?? "";
      expect(headerId).toMatch(UUID_V4_RE);
      expect(headerId).not.toBe("spoofed-404-trace");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      expect(await res.json()).toMatchObject({
        error_code: "route_not_found",
        retriable: false,
        request_id: headerId,
      });
    }

    const postMarkets = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        method: "POST",
        headers: { "X-Request-ID": "spoofed-405-mkt" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(postMarkets.status).toBe(405);
    expect(postMarkets.headers.get("allow")).toBe("GET");
    const mkt405Id = postMarkets.headers.get("x-request-id") ?? "";
    expect(mkt405Id).toMatch(UUID_V4_RE);
    expect(mkt405Id).not.toBe("spoofed-405-mkt");
    expect(await postMarkets.json()).toMatchObject({
      error_code: "method_not_allowed",
      request_id: mkt405Id,
    });

    const getChat = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/chat", { method: "GET" }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(getChat.status).toBe(405);
    expect(getChat.headers.get("allow")).toBe("POST");

    const patchChat = await v1Patch(
      new NextRequest("http://localhost:3000/api/v1/chat", { method: "PATCH" }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(patchChat.status).toBe(405);
    expect(patchChat.headers.get("allow")).toBe("POST");

    const deleteSearch = await v1Delete(
      new NextRequest("http://localhost:3000/api/v1/search", { method: "DELETE" }),
      { params: Promise.resolve({ path: ["search"] }) },
    );
    expect(deleteSearch.status).toBe(405);
    expect(deleteSearch.headers.get("allow")).toBe("POST");

    const putChat = await v1Put(
      new NextRequest("http://localhost:3000/api/v1/chat", { method: "PUT" }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(putChat.status).toBe(405);
    expect(putChat.headers.get("allow")).toBe("POST");

    const headChat = await v1Head(
      new NextRequest("http://localhost:3000/api/v1/chat", { method: "HEAD" }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(headChat.status).toBe(405);
    expect(headChat.headers.get("allow")).toBe("POST");

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("v1 proxy returns sanitized 503 backend_unreachable on timeout, connection failure, redirect error, or invalid BACKEND_API_URL scheme", async () => {
    process.env.BACKEND_API_URL = "http://secret-internal-host:8000";

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new Error("ECONNREFUSED http://secret-internal-host:8000/api/v1/chat"))
      .mockRejectedValueOnce(new DOMException("The operation was aborted due to timeout", "TimeoutError"))
      .mockRejectedValueOnce(new TypeError("redirect mode is set to error"));

    vi.stubGlobal("fetch", fetchMock);

    for (let i = 0; i < 3; i += 1) {
      const res = await v1Post(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: "anker" }),
        }),
        { params: Promise.resolve({ path: ["chat"] }) },
      );

      expect(res.status).toBe(503);
      const reqId = res.headers.get("x-request-id") ?? "";
      expect(reqId).toMatch(UUID_V4_RE);
      expect(res.headers.get("content-type")).toBe("application/json; charset=utf-8");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      const parsed = (await res.json()) as {
        error_code: string;
        message: string;
        retriable: boolean;
        request_id: string;
        details: unknown;
      };
      expect(parsed).toMatchObject({
        error_code: "backend_unreachable",
        retriable: true,
        request_id: reqId,
        details: null,
      });
      expect(parsed.message).not.toContain("secret-internal-host");
      expect(parsed.message).not.toContain("8000");
      expect(parsed.message).not.toContain("ECONNREFUSED");
      expect(parsed.message).not.toContain("TimeoutError");
      expect(parsed.message).not.toContain("redirect");
    }

    const callsBeforeInvalidUrl = fetchMock.mock.calls.length;
    process.env.BACKEND_API_URL = "ftp://secret-internal-host:8000";
    const badSchemeRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", { method: "GET" }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(badSchemeRes.status).toBe(503);
    const badSchemeId = badSchemeRes.headers.get("x-request-id") ?? "";
    expect(badSchemeId).toMatch(UUID_V4_RE);
    const badSchemeJson = (await badSchemeRes.json()) as {
      error_code: string;
      message: string;
      request_id: string;
    };
    expect(badSchemeJson).toMatchObject({
      error_code: "backend_unreachable",
      request_id: badSchemeId,
    });
    expect(badSchemeJson.message).not.toContain("ftp://");
    expect(badSchemeJson.message).not.toContain("secret-internal-host");
    expect(fetchMock).toHaveBeenCalledTimes(callsBeforeInvalidUrl);
  });

  it("v1 proxy enforces JSON upstream responses, right-to-left XFF forwarding, 64 KiB POST cap, and timeout/signal abort", async () => {
    process.env.BACKEND_API_URL = "http://runtime-backend.internal:8080";

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response("<html><body>502 from nginx internal:8080</body></html>", {
          status: 200,
          headers: { "Content-Type": "text/html", "X-Request-ID": "up-html-200" },
        }),
      )
      .mockResolvedValueOnce(
        new Response("Traceback: internal:8080", {
          status: 500,
          headers: { "Content-Type": "text/plain" },
        }),
      )
      .mockResolvedValueOnce(
        new Response("{malformed-json", {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );

    vi.stubGlobal("fetch", fetchMock);

    // 1. Non-JSON 200 -> sanitized 502 upstream_invalid_response + nosniff
    const htmlRes = await v1Get(new NextRequest("http://localhost:3000/api/v1/markets"), {
      params: Promise.resolve({ path: ["markets"] }),
    });
    expect(htmlRes.status).toBe(502);
    expect(htmlRes.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(htmlRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(htmlRes.headers.get("x-request-id")).toBe("up-html-200");
    const htmlJson = (await htmlRes.json()) as {
      error_code: string;
      message: string;
      retriable: boolean;
    };
    expect(htmlJson).toMatchObject({
      error_code: "upstream_invalid_response",
      retriable: true,
    });
    expect(htmlJson.message).not.toContain("nginx");

    // 2. Non-JSON 500 -> sanitized 500 backend_unreachable + nosniff
    const text500Res = await v1Get(new NextRequest("http://localhost:3000/api/v1/markets"), {
      params: Promise.resolve({ path: ["markets"] }),
    });
    expect(text500Res.status).toBe(500);
    expect(text500Res.headers.get("x-content-type-options")).toBe("nosniff");
    const text500Json = (await text500Res.json()) as {
      error_code: string;
      message: string;
      retriable: boolean;
      request_id: string;
    };
    expect(text500Json).toMatchObject({
      error_code: "backend_unreachable",
      retriable: true,
    });
    expect(text500Json.request_id).toMatch(UUID_V4_RE);
    expect(text500Json.message).not.toContain("Traceback");

    // 3. Malformed JSON with application/json content-type on < 500 -> sanitized 502 upstream_invalid_response
    const badJsonRes = await v1Get(new NextRequest("http://localhost:3000/api/v1/markets"), {
      params: Promise.resolve({ path: ["markets"] }),
    });
    expect(badJsonRes.status).toBe(502);
    expect(await badJsonRes.json()).toMatchObject({
      error_code: "upstream_invalid_response",
      retriable: true,
    });

    // 4. TRUST_PROXY_HEADERS=true preserves trusted rightmost IP even when attacker prepends `x` (F-07)
    process.env.TRUST_PROXY_HEADERS = "true";
    const xffPrefixedRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: {
          "X-Request-ID": "spoofed-id",
          "X-Forwarded-For": "x, 203.0.113.5",
        },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(xffPrefixedRes.status).toBe(200);
    const forwardedHeaders4 = fetchMock.mock.calls[3]?.[1]?.headers as Headers;
    expect(forwardedHeaders4.get("x-request-id")).toMatch(UUID_V4_RE);
    expect(forwardedHeaders4.get("x-request-id")).not.toBe("spoofed-id");
    expect(forwardedHeaders4.get("x-forwarded-for")).toBe("203.0.113.5");

    // 5. TRUST_PROXY_HEADERS=true forwards valid IPv4/IPv6 hops
    await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: { "X-Forwarded-For": "203.0.113.5, 2001:db8::1" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    const forwardedHeaders5 = fetchMock.mock.calls[4]?.[1]?.headers as Headers;
    expect(forwardedHeaders5.get("x-forwarded-for")).toBe("203.0.113.5, 2001:db8::1");

    // 6. TRUST_PROXY_HEADERS=true drops X-Forwarded-For when rightmost hop is invalid
    await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: { "X-Forwarded-For": "203.0.113.5, spoofed.host" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    const forwardedHeaders6 = fetchMock.mock.calls[5]?.[1]?.headers as Headers;
    expect(forwardedHeaders6.get("x-forwarded-for")).toBeNull();

    // 7. POST body size cap: exact 65536 bytes succeeds; > 65536 bytes returns 413 with 0 fetch calls
    const exactPayload = JSON.stringify({ message: "a".repeat(65536 - '{"message":""}'.length) });
    expect(Buffer.byteLength(exactPayload, "utf8")).toBe(65536);
    const ok64kRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: exactPayload,
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(ok64kRes.status).toBe(200);

    const callsBeforeOversized = fetchMock.mock.calls.length;
    const over64kRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: "س".repeat(33_000) }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(over64kRes.status).toBe(413);
    expect(over64kRes.headers.get("x-request-id")).toMatch(UUID_V4_RE);
    expect(over64kRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(await over64kRes.json()).toMatchObject({
      error_code: "payload_too_large",
      retriable: false,
    });
    expect(fetchMock).toHaveBeenCalledTimes(callsBeforeOversized);

    // 8. BACKEND_PROXY_TIMEOUT_MS validation/clamping & request.signal abort forwarding
    expect(resolveV1TimeoutMs()).toBe(12_000);
    process.env.BACKEND_PROXY_TIMEOUT_MS = "25000";
    expect(resolveV1TimeoutMs()).toBe(25_000);
    process.env.BACKEND_PROXY_TIMEOUT_MS = "250";
    expect(resolveV1TimeoutMs()).toBe(1_000);
    process.env.BACKEND_PROXY_TIMEOUT_MS = "120000";
    expect(resolveV1TimeoutMs()).toBe(60_000);
    process.env.BACKEND_PROXY_TIMEOUT_MS = "not-a-number";
    expect(resolveV1TimeoutMs()).toBe(12_000);

    const originalAny = AbortSignal.any;
    Object.defineProperty(AbortSignal, "any", {
      value: undefined,
      configurable: true,
      writable: true,
    });
    try {
      const reqAbortController = new AbortController();
      let capturedUpstreamSignal: AbortSignal | undefined;
      fetchMock.mockImplementationOnce(async (_url, init) => {
        capturedUpstreamSignal = init?.signal ?? undefined;
        reqAbortController.abort();
        throw new DOMException("Aborted", "AbortError");
      });

      const abortableReq = new NextRequest("http://localhost:3000/api/v1/markets");
      Object.defineProperty(abortableReq, "signal", {
        value: reqAbortController.signal,
        configurable: true,
      });

      const abortedRes = await v1Get(abortableReq, {
        params: Promise.resolve({ path: ["markets"] }),
      });
      expect(abortedRes.status).toBe(503);
      expect(capturedUpstreamSignal?.aborted).toBe(true);
    } finally {
      Object.defineProperty(AbortSignal, "any", {
        value: originalAny,
        configurable: true,
        writable: true,
      });
    }
  });

  it("manages HttpOnly per-market session cookies across chat & Direct Search (F-89), strips client X-Session-Token, clears on 401/corrupt, and handles single-market reset", async () => {
    process.env.BACKEND_API_URL = "http://runtime-backend.internal:8080";

    const fetchMock = vi
      .fn<typeof fetch>()
      // 1. Mint EG token on /chat
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            status: "ok",
            reply: "أهلاً",
            action: "clarify",
            active_intent: null,
            top_offers: [],
            ranking_result: null,
            telemetry: {
              llm_calls: 0,
              catalog_called: false,
              catalog_cache_hit: false,
              catalog_source_mode: null,
              used_rule_intent_fallback: false,
              used_template_summary: true,
              degraded_reason: null,
              latency_ms: 2,
            },
            request_id: "req-mint-eg",
          }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Session-Token": "v1.0001.sig-eg",
              "X-Degraded-Mode": "spend_cap",
            },
          },
        ),
      )
      // 2. Mint SA token on /search (F-89: Direct Search binds session cookie!)
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            intent: {
              query: "air fryer",
              country: "SA",
              store: "both",
              max_budget: null,
              min_rating: null,
              exclude_keywords: [],
              include_accessories: false,
              language: "ar",
            },
            ranking_result: {
              ranked_offers: [],
              total_candidates: 0,
              filtered_accessories_count: 0,
              filtered_outliers_count: 0,
              degraded_fewer_than_k: true,
            },
            source_mode: "seed",
            cache_hit: false,
            latency_ms: 5,
            request_id: "req-search-sa",
          }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Session-Token": "v1.0002.sig-sa",
            },
          },
        ),
      )
      // 3. Subsequent EG /search forwards EG token from HttpOnly cookie
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            intent: {
              query: "earbuds",
              country: "EG",
              store: "both",
              max_budget: null,
              min_rating: null,
              exclude_keywords: [],
              include_accessories: false,
              language: "ar",
            },
            ranking_result: {
              ranked_offers: [],
              total_candidates: 0,
              filtered_accessories_count: 0,
              filtered_outliers_count: 0,
              degraded_fewer_than_k: true,
            },
            source_mode: "seed",
            cache_hit: false,
            latency_ms: 5,
            request_id: "req-search-eg",
          }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        ),
      )
      // 4. Subsequent EG /chat -> 401 -> clears EG cookie entry only
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error_code: "invalid_session_token",
            message: "Invalid or tampered session token.",
            retriable: false,
            request_id: "req-bad-tok",
            details: null,
          }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        ),
      )
      // 5. DELETE /api/v1/session triggered by POST /api/v1/session-reset for SA
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      // 6. Corrupted cookie ignored cleanly
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            status: "ok",
            reply: "recovered",
            action: "clarify",
            active_intent: null,
            top_offers: [],
            ranking_result: null,
            telemetry: {
              llm_calls: 0,
              catalog_called: false,
              catalog_cache_hit: false,
              catalog_source_mode: null,
              used_rule_intent_fallback: false,
              used_template_summary: true,
              degraded_reason: null,
              latency_ms: 2,
            },
            request_id: "req-rec",
          }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Session-Token": "v1.0003.sig-fresh",
            },
          },
        ),
      );

    vi.stubGlobal("fetch", fetchMock);

    // 1. Mint EG cookie on /chat
    const mintEgRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Session-Token": "spoofed-client-token",
        },
        body: JSON.stringify({ message: "سماعة", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(mintEgRes.status).toBe(200);
    expect(mintEgRes.headers.get("x-session-token")).toBeNull();
    expect(mintEgRes.headers.get("x-degraded-mode")).toBe("spend_cap");
    expect((fetchMock.mock.calls[0]?.[1]?.headers as Headers).get("x-session-token")).toBeNull();

    const setCookie1 = mintEgRes.headers.get("set-cookie") ?? "";
    expect(setCookie1.toLowerCase()).toContain("httponly");
    expect(setCookie1.toLowerCase()).toContain("samesite=lax");

    // 2. SA Direct Search mints SA cookie (F-89) without leaking EG token or exposing X-Session-Token
    const cookieHeaderAfterEg = setCookie1.split(";")[0]!;
    const searchSaRes = await v1Post(
      new NextRequest("https://shop.example.com/api/v1/search", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: cookieHeaderAfterEg,
          "X-Session-Token": "spoofed-search-token",
        },
        body: JSON.stringify({ query: "air fryer", country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["search"] }) },
    );
    expect(searchSaRes.status).toBe(200);
    expect(searchSaRes.headers.get("x-session-token")).toBeNull();
    expect((fetchMock.mock.calls[1]?.[1]?.headers as Headers).get("x-session-token")).toBeNull();

    const setCookie2 = searchSaRes.headers.get("set-cookie") ?? "";
    expect(setCookie2.toLowerCase()).toContain("secure");
    const bothCookieVal = decodeURIComponent(
      setCookie2.split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(bothCookieVal)).toEqual({
      EG: "v1.0001.sig-eg",
      SA: "v1.0002.sig-sa",
    });

    // 3. Subsequent EG Direct Search injects EG token from cookie (F-89)
    const cookieHeaderBoth = setCookie2.split(";")[0]!;
    const searchEgRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/search", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: cookieHeaderBoth,
        },
        body: JSON.stringify({ query: "earbuds", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["search"] }) },
    );
    expect(searchEgRes.status).toBe(200);
    expect((fetchMock.mock.calls[2]?.[1]?.headers as Headers).get("x-session-token")).toBe(
      "v1.0001.sig-eg",
    );

    // 4. Subsequent EG /chat -> 401 -> clears EG while preserving SA
    const rejectedRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: cookieHeaderBoth,
        },
        body: JSON.stringify({ message: "متابعة", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(rejectedRes.status).toBe(401);
    const setCookie3 = rejectedRes.headers.get("set-cookie") ?? "";
    const after401Val = decodeURIComponent(
      setCookie3.split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(after401Val)).toEqual({ SA: "v1.0002.sig-sa" });

    // 5. POST /api/v1/session-reset forwards DELETE /api/v1/session for SA before expiring cookie
    const resetRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: setCookie3.split(";")[0]!,
        },
        body: JSON.stringify({ country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    expect(resetRes.status).toBe(200);
    expect(await resetRes.json()).toEqual({ ok: true, country: "SA" });
    const deleteHeaders = fetchMock.mock.calls[4]?.[1]?.headers as Headers;
    expect(deleteHeaders.get("x-session-token")).toBe("v1.0002.sig-sa");
    expect(deleteHeaders.get("x-request-id")).toMatch(UUID_V4_RE);
    expect(resetRes.headers.get("set-cookie")).toContain("Max-Age=0");

    // 6. Corrupted cookie dropped silently before forwarding
    const recRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=%7Bnot-json`,
        },
        body: JSON.stringify({ message: "اختبار", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(recRes.status).toBe(200);
    expect((fetchMock.mock.calls[5]?.[1]?.headers as Headers).get("x-session-token")).toBeNull();
  });

  it("allowlists POST /api/v1/chat/stream, emits Cache-Control: no-cache, no-store, no-transform (F-10), pipes SSE unbuffered, and preserves cookie isolation", async () => {
    process.env.BACKEND_API_URL = "http://backend-api.internal:8000";

    const getStreamRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/chat/stream"),
      { params: Promise.resolve({ path: ["chat", "stream"] }) },
    );
    expect(getStreamRes.status).toBe(405);
    expect(getStreamRes.headers.get("allow")).toBe("POST");

    for (const badSegments of [
      ["chat", "extra"],
      ["search", "stream"],
      ["chat", "stream", "nested"],
    ]) {
      const notFoundRes = await v1Post(
        new NextRequest(`http://localhost:3000/api/v1/${badSegments.join("/")}`, {
          method: "POST",
          body: JSON.stringify({ message: "hi" }),
        }),
        { params: Promise.resolve({ path: badSegments }) },
      );
      expect(notFoundRes.status).toBe(404);
    }

    const encoder = new TextEncoder();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementationOnce(async () => {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              encoder.encode(
                'event: intent\ndata: {"action":"search","status":null,"intent":null,"language":"ar","tier_used":"tier0"}\n\n',
              ),
            );
            controller.enqueue(
              encoder.encode('event: done\ndata: {"status":"ok","reply":"تم"}\n\n'),
            );
            controller.close();
          },
        });
        return new Response(stream, {
          status: 200,
          headers: {
            "Content-Type": "text/event-stream; charset=utf-8",
            "X-Request-ID": "req-proxy-sse-1",
            "X-Session-Token": "v1.stream0001.sig1",
            "X-Degraded-Mode": "spend_cap",
          },
        });
      })
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error_code: "invalid_session_token",
            message: "Expired session.",
            retriable: false,
            request_id: "req-proxy-sse-401",
            details: null,
          }),
          {
            status: 401,
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": "req-proxy-sse-401",
            },
          },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const streamRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat/stream", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Session-Token": "v1.spoofed-browser-token",
        },
        body: JSON.stringify({ message: "سماعة أنكر", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["chat", "stream"] }) },
    );

    expect(streamRes.status).toBe(200);
    expect(streamRes.headers.get("content-type")).toBe("text/event-stream; charset=utf-8");
    // F-10: SSE responses MUST include no-store alongside Set-Cookie
    expect(streamRes.headers.get("cache-control")).toBe("no-cache, no-store, no-transform");
    expect(streamRes.headers.get("x-accel-buffering")).toBe("no");
    expect(streamRes.headers.get("x-request-id")).toBe("req-proxy-sse-1");
    expect(streamRes.headers.get("x-degraded-mode")).toBe("spend_cap");
    expect(streamRes.headers.get("x-session-token")).toBeNull();

    const bodyReader = streamRes.body!.getReader();
    const receivedChunks: string[] = [];
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await bodyReader.read();
      if (done) break;
      receivedChunks.push(decoder.decode(value, { stream: true }));
    }
    expect(receivedChunks.join("")).toContain("event: intent");
    expect(receivedChunks.join("")).toContain("event: done");

    const twoMarketCookie = encodeURIComponent(
      JSON.stringify({ EG: "v1.stream0001.sig1", SA: "v1.sa-keep.sig2" }),
    );
    const rejectedStreamRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat/stream", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${twoMarketCookie}`,
        },
        body: JSON.stringify({ message: "hi", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["chat", "stream"] }) },
    );
    expect(rejectedStreamRes.status).toBe(401);
    const after401Cookie = decodeURIComponent(
      (rejectedStreamRes.headers.get("set-cookie") ?? "")
        .split(";")[0]!
        .slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(after401Cookie)).toEqual({ SA: "v1.sa-keep.sig2" });
  });

  it("proxies /api/v1/feedback safely without minting cookies on 200 and clears active market on 401", async () => {
    process.env.BACKEND_API_URL = "http://backend-api.internal:8000";

    const getRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/feedback", { method: "GET" }),
      { params: Promise.resolve({ path: ["feedback"] }) },
    );
    expect(getRes.status).toBe(405);

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ request_id: "req-fb-sa-1", rating: "up", status: "recorded" }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": "req-fb-sa-1",
              "X-Session-Token": "v1.unexpected-minted-token.sig",
            },
          },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error_code: "invalid_session_token",
            message: "Expired session.",
            retriable: false,
            request_id: "req-fb-401",
            details: null,
          }),
          {
            status: 401,
            headers: { "Content-Type": "application/json", "X-Request-ID": "req-fb-401" },
          },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const cookieMap = encodeURIComponent(
      JSON.stringify({ EG: "v1.eg-keep.sig1", SA: "v1.sa-token.sig2" }),
    );
    const okRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/feedback", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${cookieMap}`,
          "X-Session-Token": "v1.spoofed-browser-token",
        },
        body: JSON.stringify({ request_id: "req-fb-sa-1", rating: "up", country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["feedback"] }) },
    );

    expect(okRes.status).toBe(200);
    expect(okRes.headers.get("x-session-token")).toBeNull();
    expect(okRes.headers.get("set-cookie")).toBeNull();
    expect((fetchMock.mock.calls[0]?.[1]?.headers as Headers).get("x-session-token")).toBe(
      "v1.sa-token.sig2",
    );

    const rejectedRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/feedback", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${cookieMap}`,
        },
        body: JSON.stringify({ request_id: "req-fb-401", rating: "down", country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["feedback"] }) },
    );
    expect(rejectedRes.status).toBe(401);
    const updatedCookie = decodeURIComponent(
      (rejectedRes.headers.get("set-cookie") ?? "")
        .split(";")[0]!
        .slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(updatedCookie)).toEqual({ EG: "v1.eg-keep.sig1" });
  });

  it("POST /api/v1/session-reset forwards DELETE /api/v1/session for single market AND all_markets: true (F-11, F-87)", async () => {
    process.env.BACKEND_API_URL = "http://backend-api.internal:8000";

    const deletedTokens: string[] = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (_url, init) => {
      const tok = (init?.headers as Headers).get("x-session-token");
      if (tok) {
        deletedTokens.push(tok);
      }
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const multiMarketCookie = encodeURIComponent(
      JSON.stringify({ EG: "v1.eg-tok.sig1", SA: "v1.sa-tok.sig2", AE: "v1.ae-tok.sig3" }),
    );

    // 1. Single-market reset deletes EG only and preserves SA & AE
    const resEg = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${multiMarketCookie}`,
        },
        body: JSON.stringify({ country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    expect(resEg.status).toBe(200);
    expect(await resEg.json()).toEqual({ ok: true, country: "EG" });
    expect(deletedTokens).toEqual(["v1.eg-tok.sig1"]);
    const remainingAfterEg = JSON.parse(
      decodeURIComponent(
        (resEg.headers.get("set-cookie") ?? "")
          .split(";")[0]!
          .slice(`${SESSION_COOKIE_NAME}=`.length),
      ),
    );
    expect(remainingAfterEg).toEqual({ SA: "v1.sa-tok.sig2", AE: "v1.ae-tok.sig3" });

    // 2. all_markets: true deletes EVERY stored market token and expires entire cookie (F-87)
    deletedTokens.length = 0;
    const resAll = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${multiMarketCookie}`,
        },
        body: JSON.stringify({ all_markets: true }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    expect(resAll.status).toBe(200);
    expect(await resAll.json()).toEqual({
      ok: true,
      all_markets: true,
      cleared_markets: ["EG", "SA", "AE"],
    });
    expect(deletedTokens.sort()).toEqual(["v1.ae-tok.sig3", "v1.eg-tok.sig1", "v1.sa-tok.sig2"]);
    expect(resAll.headers.get("set-cookie")).toContain("Max-Age=0");

    // 3. Invalid non-boolean all_markets -> 422
    const badAll = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ all_markets: "yes" }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    expect(badAll.status).toBe(422);
  });

  it("enforces closed-beta invite gate (F-98): blocks protected /api/v1/* with 403 until signed cookie unlocked, rejects tampered/revoked/expired cookies, enforces entropy & keyed fingerprint, and rate-limits guesses", async () => {
    expect(betaAccessDynamic).toBe("force-dynamic");
    process.env.BACKEND_API_URL = "http://backend-api.internal:8000";

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    // 1. Default BETA_ACCESS_ENABLED=false -> GET /api/beta-access reports disabled & authorized
    const disabledStatus = await betaAccessGet(
      new NextRequest("http://localhost:3000/api/beta-access"),
    );
    expect(disabledStatus.status).toBe(200);
    expect(disabledStatus.headers.get("cache-control")).toBe("no-store");
    expect(await disabledStatus.json()).toEqual({ enabled: false, authorized: true });

    // 2. Weak/short (< 16 chars) or low-entropy invite codes fail closed with 503 beta_access_misconfigured
    process.env.BETA_ACCESS_ENABLED = "true";
    process.env.BETA_ACCESS_SIGNING_SECRET = "super-secret-beta-signing-key-32bytes-minimum";
    for (const weakCodes of ["SHORT-123", "aaaaaaaaaaaaaaaa", "1234567890123456", "abcdefghijklmnop"]) {
      process.env.BETA_INVITE_CODES = weakCodes;
      const misconfRes = await betaAccessPost(
        new NextRequest("http://localhost:3000/api/beta-access", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ invite_code: weakCodes, beta_acknowledged: true }),
        }),
      );
      expect(misconfRes.status).toBe(503);
      expect(await misconfRes.json()).toMatchObject({ code: "beta_access_misconfigured" });
    }

    // 3. Configure valid >=16-char high-entropy invite codes
    const validCodeEg = "BETA-EG-2026-9F4K7M2P";
    const validCodeSa = "BETA-SA-2026-3X8Q5W1R";
    process.env.BETA_INVITE_CODES = `${validCodeEg}, ${validCodeSa}`;

    const lockedStatus = await betaAccessGet(
      new NextRequest("http://localhost:3000/api/beta-access"),
    );
    expect(lockedStatus.status).toBe(200);
    expect(await lockedStatus.json()).toEqual({ enabled: true, authorized: false });

    // 4. Protected routes (/chat, /chat/stream, /search, /feedback, /session-reset) blocked with 403 BEFORE backend call
    for (const segments of [["chat"], ["chat", "stream"], ["search"], ["feedback"], ["session-reset"]]) {
      const blockedRes = await v1Post(
        new NextRequest(`http://localhost:3000/api/v1/${segments.join("/")}`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Beta-Invite-Code": validCodeEg, // spoofed header must NOT bypass cookie gate!
          },
          body: JSON.stringify({ message: "hi", query: "hi", country: "EG" }),
        }),
        { params: Promise.resolve({ path: segments }) },
      );
      expect(blockedRes.status).toBe(403);
      expect(await blockedRes.json()).toMatchObject({
        code: "beta_invite_required",
        error_code: "beta_invite_required",
        retriable: false,
      });
    }
    expect(fetchMock).not.toHaveBeenCalled();

    // 5. POST /api/beta-access requires beta_acknowledged: true (422) and valid invite code (403)
    const missingAck = await betaAccessPost(
      new NextRequest("http://localhost:3000/api/beta-access", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ invite_code: validCodeEg, beta_acknowledged: false }),
      }),
    );
    expect(missingAck.status).toBe(422);
    expect(await missingAck.json()).toMatchObject({ code: "beta_acknowledgement_required" });

    const wrongCode = await betaAccessPost(
      new NextRequest("http://localhost:3000/api/beta-access", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ invite_code: "WRONG-INVITE-CODE-0000", beta_acknowledged: true }),
      }),
    );
    expect(wrongCode.status).toBe(403);
    expect(await wrongCode.json()).toMatchObject({ code: "beta_invite_invalid" });
    expect(wrongCode.headers.get("set-cookie")).toBeNull();

    // 6. Valid invite + acknowledgement sets signed HttpOnly cookie with keyed fingerprint & signed iat
    const unlockRes = await betaAccessPost(
      new NextRequest("https://beta.example.com/api/beta-access", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ invite_code: validCodeEg, beta_acknowledged: true }),
      }),
    );
    expect(unlockRes.status).toBe(200);
    expect(unlockRes.headers.get("cache-control")).toBe("no-store");
    expect(await unlockRes.json()).toEqual({ enabled: true, authorized: true });

    const betaSetCookie = unlockRes.headers.get("set-cookie") ?? "";
    expect(betaSetCookie).toContain(`${BETA_ACCESS_COOKIE_NAME}=`);
    expect(betaSetCookie).not.toContain(validCodeEg);
    expect(betaSetCookie.toLowerCase()).toContain("httponly");
    expect(betaSetCookie.toLowerCase()).toContain("samesite=lax");
    expect(betaSetCookie.toLowerCase()).toContain("secure");
    const betaCookieHeader = betaSetCookie.split(";")[0]!;
    const rawCookieVal = decodeURIComponent(
      betaCookieHeader.slice(`${BETA_ACCESS_COOKIE_NAME}=`.length),
    );
    const cookieParts = rawCookieVal.split(".");
    expect(cookieParts).toHaveLength(4); // v1.<keyed-fp>.<iat>.<hmac>
    expect(cookieParts[0]).toBe("v1");
    expect(cookieParts[1]).toMatch(/^[0-9a-f]{16}$/);
    expect(cookieParts[2]).toMatch(/^\d+$/);
    expect(cookieParts[3]).toMatch(/^[0-9a-f]{64}$/);

    // Fingerprint MUST be keyed HMAC (never unkeyed SHA-256 of prefix+code)
    const unkeyedSha = createHash("sha256")
      .update(`commerce-ai:beta-code:v1:${validCodeEg}`, "utf8")
      .digest("hex")
      .slice(0, 16);
    expect(cookieParts[1]).not.toBe(unkeyedSha);

    const prevSecret = process.env.BETA_ACCESS_SIGNING_SECRET;
    process.env.BETA_ACCESS_SIGNING_SECRET = "different-beta-signing-secret-32bytes-minimum";
    const diffKeyCookie = mintBetaAccessCookieValue(validCodeEg);
    expect(diffKeyCookie?.split(".")[1]).not.toBe(cookieParts[1]);
    process.env.BETA_ACCESS_SIGNING_SECRET = prevSecret;

    // 7. GET /api/beta-access with signed cookie reports authorized: true
    const authedStatus = await betaAccessGet(
      new NextRequest("http://localhost:3000/api/beta-access", {
        headers: { Cookie: betaCookieHeader },
      }),
    );
    expect(await authedStatus.json()).toEqual({ enabled: true, authorized: true });

    // 8. Protected /api/v1/search succeeds with signed cookie and forwards verified X-Beta-Invite-Code
    const allowedSearch = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/search", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: betaCookieHeader,
          "X-Beta-Invite-Code": "SPOOFED-CODE-12345678",
        },
        body: JSON.stringify({ query: "air fryer", country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["search"] }) },
    );
    expect(allowedSearch.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect((fetchMock.mock.calls[0]?.[1]?.headers as Headers).get("x-beta-invite-code")).toBe(
      validCodeEg,
    );

    // 9. Server-side token expiry: cookie minted > 7 days ago is rejected with 403 even if signature is valid!
    const expiredCookieVal = mintBetaAccessCookieValue(
      validCodeEg,
      Date.now() - (BETA_ACCESS_COOKIE_MAX_AGE_SECONDS + 60) * 1_000,
    );
    expect(expiredCookieVal).not.toBeNull();
    const expiredCookieHeader = `${BETA_ACCESS_COOKIE_NAME}=${expiredCookieVal}`;
    const expiredStatus = await betaAccessGet(
      new NextRequest("http://localhost:3000/api/beta-access", {
        headers: { Cookie: expiredCookieHeader },
      }),
    );
    expect(await expiredStatus.json()).toEqual({ enabled: true, authorized: false });
    const expiredChatRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Cookie: expiredCookieHeader },
        body: JSON.stringify({ message: "hi" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(expiredChatRes.status).toBe(403);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 10. Tampered cookie (signature or iat) -> 403 before forwarding
    const tamperedCookie = `${betaCookieHeader.slice(0, -1)}${betaCookieHeader.endsWith("a") ? "b" : "a"}`;
    const tamperedRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Cookie: tamperedCookie },
        body: JSON.stringify({ message: "hi" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(tamperedRes.status).toBe(403);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 11. Rotating BETA_INVITE_CODES immediately revokes old signed cookies
    process.env.BETA_INVITE_CODES = "BETA-NEW-2027-8K2M9P4Q";
    const revokedRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Cookie: betaCookieHeader },
        body: JSON.stringify({ message: "hi" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(revokedRes.status).toBe(403);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 12. Per-IP attempt throttling (10 invalid attempts / 10 min -> 429) keyed by hashed rightmost XFF IP (F-85)
    resetBetaAttemptLimiterForTests();
    process.env.TRUST_PROXY_HEADERS = "true";
    process.env.BETA_INVITE_CODES = validCodeEg;
    const attackerRealIp = "203.0.113.77";

    for (let attempt = 0; attempt < BETA_UNLOCK_MAX_INVALID_ATTEMPTS; attempt += 1) {
      // Attacker rotates spoofed leftmost XFF hop every attempt — rightmost ALB IP stays throttled!
      const badAttempt = await betaAccessPost(
        new NextRequest("http://localhost:3000/api/beta-access", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Forwarded-For": `198.51.100.${attempt + 1}, x, ${attackerRealIp}`,
          },
          body: JSON.stringify({ invite_code: `GUESS-CODE-ATTEMPT-${attempt}`, beta_acknowledged: true }),
        }),
      );
      expect(badAttempt.status).toBe(403);
    }

    // 11th attempt from same real IP (even with a valid code or different spoofed prefix) -> 429 + Retry-After
    const throttledRes = await betaAccessPost(
      new NextRequest("http://localhost:3000/api/beta-access", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Forwarded-For": `spoofed, ${attackerRealIp}`,
        },
        body: JSON.stringify({ invite_code: validCodeEg, beta_acknowledged: true }),
      }),
    );
    expect(throttledRes.status).toBe(429);
    expect(Number(throttledRes.headers.get("retry-after"))).toBeGreaterThan(0);
    expect(await throttledRes.json()).toMatchObject({
      code: "rate_limit_exceeded",
      error_code: "rate_limit_exceeded",
      retriable: true,
    });

    // F-85: bucket keys in memory must NEVER contain raw IP strings
    const bucketKeys = getBetaAttemptBucketKeysForTests();
    expect(bucketKeys.length).toBeGreaterThan(0);
    for (const bucketKey of bucketKeys) {
      expect(bucketKey).not.toContain(attackerRealIp);
      expect(bucketKey).not.toContain("203.0.113");
      expect(bucketKey).toMatch(/^[0-9a-f]{32}$/);
    }

    // Different client IP is NOT blocked by attacker's throttle
    const otherUserRes = await betaAccessPost(
      new NextRequest("http://localhost:3000/api/beta-access", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Forwarded-For": "x, 203.0.113.88",
        },
        body: JSON.stringify({ invite_code: validCodeEg, beta_acknowledged: true }),
      }),
    );
    expect(otherUserRes.status).toBe(200);

    // 13. IPv6 /64 bucketing shares one throttle bucket across interface IDs without storing raw IPv6
    resetBetaAttemptLimiterForTests();
    for (let attempt = 0; attempt < BETA_UNLOCK_MAX_INVALID_ATTEMPTS; attempt += 1) {
      const v6Bad = await betaAccessPost(
        new NextRequest("http://localhost:3000/api/beta-access", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Forwarded-For": `2001:db8:abcd:12::${attempt + 1}`,
          },
          body: JSON.stringify({ invite_code: `BAD-V6-${attempt}`, beta_acknowledged: true }),
        }),
      );
      expect(v6Bad.status).toBe(403);
    }
    const v6Throttled = await betaAccessPost(
      new NextRequest("http://localhost:3000/api/beta-access", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Forwarded-For": "2001:db8:abcd:12::9999",
        },
        body: JSON.stringify({ invite_code: validCodeEg, beta_acknowledged: true }),
      }),
    );
    expect(v6Throttled.status).toBe(429);
    const v6Keys = getBetaAttemptBucketKeysForTests();
    expect(v6Keys).toHaveLength(1);
    expect(v6Keys[0]).not.toContain("2001:db8");
    expect(v6Keys[0]).toMatch(/^[0-9a-f]{32}$/);

    // 14. Production without signing secret fails closed with 503 beta_access_misconfigured
    vi.stubEnv("NODE_ENV", "production");
    delete process.env.BETA_ACCESS_SIGNING_SECRET;
    delete process.env.SESSION_SIGNING_SECRET;
    const prodNoSecret = await betaAccessPost(
      new NextRequest("https://beta.example.com/api/beta-access", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ invite_code: validCodeEg, beta_acknowledged: true }),
      }),
    );
    expect(prodNoSecret.status).toBe(503);
    expect(await prodNoSecret.json()).toMatchObject({ code: "beta_access_misconfigured" });
  });
});
