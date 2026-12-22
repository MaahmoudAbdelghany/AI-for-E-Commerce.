import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  DELETE as healthDelete,
  dynamic as healthDynamic,
  GET as healthGet,
  PATCH as healthPatch,
  POST as healthPost,
  PUT as healthPut,
} from "@/app/api/health/route";
import {
  DELETE as v1Delete,
  dynamic as v1Dynamic,
  GET as v1Get,
  HEAD as v1Head,
  PATCH as v1Patch,
  POST as v1Post,
  PUT as v1Put,
} from "@/app/api/v1/[...path]/route";
import { resolveV1TimeoutMs, SESSION_COOKIE_NAME } from "@/lib/proxy";

describe("runtime proxy Route Handlers (integration & security)", () => {
  const originalBackendUrl = process.env.BACKEND_API_URL;
  const originalTrustProxyHeaders = process.env.TRUST_PROXY_HEADERS;
  const originalProxyTimeoutMs = process.env.BACKEND_PROXY_TIMEOUT_MS;

  beforeEach(() => {
    delete process.env.TRUST_PROXY_HEADERS;
    delete process.env.BACKEND_PROXY_TIMEOUT_MS;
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
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("v1 proxy forwards allowlisted routes, body/headers/signal/redirect=error, and omits untrusted X-Forwarded-For by default", async () => {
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
          "X-Request-ID": "client-req-1",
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
          "X-Request-ID": "client-req-2",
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
    expect(firstHeaders.get("x-request-id")).toBe("client-req-1");
    expect(firstHeaders.get("x-forwarded-for")).toBeNull();

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "http://runtime-backend.internal:8080/api/v1/chat",
      expect.objectContaining({
        method: "POST",
        body: chatBody,
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );
    const secondHeaders = fetchMock.mock.calls[1]?.[1]?.headers as Headers;
    expect(secondHeaders.get("content-type")).toBe("application/json");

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

  it("health proxy forwards runtime /health, rejects POST/PUT/PATCH/DELETE with 405, and maps outage to sanitized 503", async () => {
    expect(healthDynamic).toBe("force-dynamic");
    process.env.BACKEND_API_URL = "http://secret-backend.internal:9123";

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            status: "ok",
            app_env: "local",
            catalog_mode: "seed",
            llm_mode: "fake",
            cache_backend: "memory",
            session_backend: "sqlite",
            version: "0.1.0",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockRejectedValueOnce(new Error("connect ECONNREFUSED http://secret-backend.internal:9123"));

    vi.stubGlobal("fetch", fetchMock);

    const okRes = await healthGet(new NextRequest("http://localhost:3000/api/health"));
    expect(okRes.status).toBe(200);
    expect(okRes.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(okRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(await okRes.json()).toMatchObject({ status: "ok", catalog_mode: "seed" });
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "http://secret-backend.internal:9123/health",
      expect.objectContaining({
        method: "GET",
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );

    for (const [method, handler] of [
      ["POST", healthPost],
      ["PUT", healthPut],
      ["PATCH", healthPatch],
      ["DELETE", healthDelete],
    ] as const) {
      const methodNotAllowed = await handler(
        new NextRequest("http://localhost:3000/api/health", {
          method,
          headers: { "X-Request-ID": `req-health-405-${method}` },
        }),
      );
      expect(methodNotAllowed.status).toBe(405);
      expect(methodNotAllowed.headers.get("allow")).toBe("GET");
      expect(methodNotAllowed.headers.get("x-request-id")).toBe(`req-health-405-${method}`);
      expect(methodNotAllowed.headers.get("x-content-type-options")).toBe("nosniff");
      expect(await methodNotAllowed.json()).toMatchObject({
        error_code: "method_not_allowed",
        retriable: false,
        request_id: `req-health-405-${method}`,
      });
    }

    const outageRes = await healthGet(
      new NextRequest("http://localhost:3000/api/health", {
        headers: { "X-Request-ID": "req-health-outage-1" },
      }),
    );
    expect(outageRes.status).toBe(503);
    expect(outageRes.headers.get("x-request-id")).toBe("req-health-outage-1");
    expect(outageRes.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(outageRes.headers.get("x-content-type-options")).toBe("nosniff");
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
      request_id: "req-health-outage-1",
      details: null,
    });
    expect(outageJson.message).not.toContain("secret-backend.internal");
    expect(outageJson.message).not.toContain("9123");
    expect(outageJson.message).not.toContain("ECONNREFUSED");
  });

  it("v1 proxy rejects empty/non-allowlisted paths, traversal segments, and wrong HTTP methods with X-Request-ID echo", async () => {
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
          headers: { "X-Request-ID": "req-404-trace" },
        }),
        { params: Promise.resolve({ path: testCase.path }) },
      );
      expect(res.status).toBe(404);
      expect(res.headers.get("x-request-id")).toBe("req-404-trace");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      expect(await res.json()).toMatchObject({
        error_code: "route_not_found",
        retriable: false,
        request_id: "req-404-trace",
      });
    }

    const postMarkets = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        method: "POST",
        headers: { "X-Request-ID": "req-405-mkt" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(postMarkets.status).toBe(405);
    expect(postMarkets.headers.get("allow")).toBe("GET");
    expect(postMarkets.headers.get("x-request-id")).toBe("req-405-mkt");
    expect(await postMarkets.json()).toMatchObject({
      error_code: "method_not_allowed",
      request_id: "req-405-mkt",
    });

    const getChat = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/chat", { method: "GET" }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(getChat.status).toBe(405);
    expect(getChat.headers.get("allow")).toBe("POST");

    const patchChat = await v1Patch(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "PATCH",
        headers: { "X-Request-ID": "req-405-patch" },
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(patchChat.status).toBe(405);
    expect(patchChat.headers.get("allow")).toBe("POST");
    expect(patchChat.headers.get("x-request-id")).toBe("req-405-patch");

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

    const requestIds = ["req-outage-conn", "req-outage-timeout", "req-outage-redirect"] as const;
    for (const reqId of requestIds) {
      const res = await v1Post(
        new NextRequest("http://localhost:3000/api/v1/chat", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Request-ID": reqId,
          },
          body: JSON.stringify({ message: "anker" }),
        }),
        { params: Promise.resolve({ path: ["chat"] }) },
      );

      expect(res.status).toBe(503);
      expect(res.headers.get("x-request-id")).toBe(reqId);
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

    // Invalid URL scheme must fail closed with sanitized 503 without calling upstream fetch.
    const callsBeforeInvalidUrl = fetchMock.mock.calls.length;
    process.env.BACKEND_API_URL = "ftp://secret-internal-host:8000";
    const badSchemeRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        method: "GET",
        headers: { "X-Request-ID": "req-bad-scheme" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(badSchemeRes.status).toBe(503);
    expect(badSchemeRes.headers.get("x-request-id")).toBe("req-bad-scheme");
    const badSchemeJson = (await badSchemeRes.json()) as {
      error_code: string;
      message: string;
      request_id: string;
    };
    expect(badSchemeJson).toMatchObject({
      error_code: "backend_unreachable",
      request_id: "req-bad-scheme",
    });
    expect(badSchemeJson.message).not.toContain("ftp://");
    expect(badSchemeJson.message).not.toContain("secret-internal-host");
    expect(fetchMock).toHaveBeenCalledTimes(callsBeforeInvalidUrl);
  });

  it("v1 proxy enforces JSON upstream responses, TRUST_PROXY_HEADERS IP validation, 64 KiB POST cap, malformed X-Request-ID replacement, and timeout/signal abort", async () => {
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
      );

    vi.stubGlobal("fetch", fetchMock);

    // 1. Non-JSON 200 -> sanitized 502 upstream_invalid_response + nosniff
    const htmlRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: { "X-Request-ID": "req-nonjson-200" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(htmlRes.status).toBe(502);
    expect(htmlRes.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(htmlRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(htmlRes.headers.get("x-request-id")).toBe("up-html-200");
    const htmlJson = (await htmlRes.json()) as { error_code: string; message: string; retriable: boolean };
    expect(htmlJson).toMatchObject({
      error_code: "upstream_invalid_response",
      retriable: true,
    });
    expect(htmlJson.message).not.toContain("nginx");
    expect(htmlJson.message).not.toContain("8080");

    // 2. Non-JSON 500 -> sanitized 500 backend_unreachable + nosniff
    const text500Res = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: { "X-Request-ID": "req-nonjson-500" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(text500Res.status).toBe(500);
    expect(text500Res.headers.get("x-content-type-options")).toBe("nosniff");
    const text500Json = (await text500Res.json()) as { error_code: string; message: string; retriable: boolean };
    expect(text500Json).toMatchObject({
      error_code: "backend_unreachable",
      retriable: true,
      request_id: "req-nonjson-500",
    });
    expect(text500Json.message).not.toContain("Traceback");

    // 3. Malformed JSON with application/json content-type on < 500 -> sanitized 502 upstream_invalid_response
    const badJsonRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: { "X-Request-ID": "req-bad-json" },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(badJsonRes.status).toBe(502);
    expect(await badJsonRes.json()).toMatchObject({
      error_code: "upstream_invalid_response",
      retriable: true,
      request_id: "req-bad-json",
    });

    // 4. Malformed X-Request-ID replaced with UUID + TRUST_PROXY_HEADERS=true forwards valid IPv4/IPv6 hops
    process.env.TRUST_PROXY_HEADERS = "true";
    const trustedRes = await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: {
          "X-Request-ID": "invalid spaces & chars!",
          "X-Forwarded-For": "203.0.113.5, 2001:db8::1",
        },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    expect(trustedRes.status).toBe(200);
    const forwardedHeaders4 = fetchMock.mock.calls[3]?.[1]?.headers as Headers;
    expect(forwardedHeaders4.get("x-request-id")).toMatch(/^[0-9a-f-]{36}$/i);
    expect(trustedRes.headers.get("x-request-id")).toBe(forwardedHeaders4.get("x-request-id"));
    expect(forwardedHeaders4.get("x-forwarded-for")).toBe("203.0.113.5, 2001:db8::1");

    // 5. TRUST_PROXY_HEADERS=true drops X-Forwarded-For when any hop is invalid
    await v1Get(
      new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: {
          "X-Request-ID": "req-bad-xff",
          "X-Forwarded-For": "203.0.113.5, spoofed.host",
        },
      }),
      { params: Promise.resolve({ path: ["markets"] }) },
    );
    const forwardedHeaders5 = fetchMock.mock.calls[4]?.[1]?.headers as Headers;
    expect(forwardedHeaders5.get("x-forwarded-for")).toBeNull();

    // 6. POST body size cap: exact 65536 bytes succeeds; > 65536 bytes (incl. multi-byte UTF-8) returns 413 with 0 fetch calls
    const exactPayload = JSON.stringify({ message: "a".repeat(65536 - '{"message":""}'.length) });
    expect(Buffer.byteLength(exactPayload, "utf8")).toBe(65536);
    const ok64kRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Request-ID": "req-64k-ok" },
        body: exactPayload,
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(ok64kRes.status).toBe(200);

    const callsBeforeOversized = fetchMock.mock.calls.length;
    const over64kRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Request-ID": "req-too-large" },
        body: JSON.stringify({ message: "س".repeat(33_000) }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(over64kRes.status).toBe(413);
    expect(over64kRes.headers.get("x-request-id")).toBe("req-too-large");
    expect(over64kRes.headers.get("x-content-type-options")).toBe("nosniff");
    expect(await over64kRes.json()).toMatchObject({
      error_code: "payload_too_large",
      retriable: false,
      request_id: "req-too-large",
    });
    expect(fetchMock).toHaveBeenCalledTimes(callsBeforeOversized);

    // 7. BACKEND_PROXY_TIMEOUT_MS validation/clamping & request.signal abort forwarding (incl. AbortSignal.any fallback)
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

      const abortableReq = new NextRequest("http://localhost:3000/api/v1/markets", {
        headers: { "X-Request-ID": "req-abort-fallback" },
      });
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

  it("manages HttpOnly per-market session cookies, strips client X-Session-Token, clears on 401/corrupt, forwards X-Degraded-Mode, and handles local session-reset", async () => {
    process.env.BACKEND_API_URL = "http://runtime-backend.internal:8080";
    const originalNodeEnv = process.env.NODE_ENV;

    const fetchMock = vi
      .fn<typeof fetch>()
      // 1. Mint EG token (ignores spoofed client X-Session-Token)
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
      // 2. Mint SA token from existing EG cookie without leaking EG token
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            status: "ok",
            reply: "أهلاً في السعودية",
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
            request_id: "req-mint-sa",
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
      // 3. Subsequent EG turn injects EG token + returns 401 -> proxy clears EG cookie entry only
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error_code: "invalid_session_token",
            message: "Invalid or tampered session token.",
            retriable: false,
            request_id: "req-bad-tok",
            details: null,
          }),
          {
            status: 401,
            headers: { "Content-Type": "application/json" },
          },
        ),
      )
      // 4. DELETE /api/v1/session triggered by POST /api/v1/session-reset for SA
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      // 5. Corrupted cookie ignored on next turn cleanly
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

    // 1. Spoofed X-Session-Token header from browser must be stripped; X-Session-Token must not appear in browser response; X-Degraded-Mode forwarded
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

    const req1Headers = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    expect(req1Headers.get("x-session-token")).toBeNull();

    const setCookie1 = mintEgRes.headers.get("set-cookie") ?? "";
    expect(setCookie1).toContain(`${SESSION_COOKIE_NAME}=`);
    expect(setCookie1.toLowerCase()).toContain("httponly");
    expect(setCookie1.toLowerCase()).toContain("samesite=lax");

    const egCookieVal = decodeURIComponent(
      setCookie1.split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(egCookieVal)).toEqual({ EG: "v1.0001.sig-eg" });

    // 2. SA request carrying EG cookie does NOT leak EG token upstream, merges SA into cookie map
    const cookieHeaderAfterEg = setCookie1.split(";")[0]!;
    const mintSaRes = await v1Post(
      new NextRequest("https://shop.example.com/api/v1/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: cookieHeaderAfterEg,
        },
        body: JSON.stringify({ message: "سماعة", country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["chat"] }) },
    );
    expect(mintSaRes.status).toBe(200);
    const req2Headers = fetchMock.mock.calls[1]?.[1]?.headers as Headers;
    expect(req2Headers.get("x-session-token")).toBeNull();

    const setCookie2 = mintSaRes.headers.get("set-cookie") ?? "";
    expect(setCookie2.toLowerCase()).toContain("secure");
    const saCookieVal = decodeURIComponent(
      setCookie2.split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(saCookieVal)).toEqual({
      EG: "v1.0001.sig-eg",
      SA: "v1.0002.sig-sa",
    });

    // 3. Subsequent EG turn injects EG token -> upstream 401 -> proxy removes EG while keeping SA
    const cookieHeaderBoth = setCookie2.split(";")[0]!;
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
    const req3Headers = fetchMock.mock.calls[2]?.[1]?.headers as Headers;
    expect(req3Headers.get("x-session-token")).toBe("v1.0001.sig-eg");

    const setCookie3 = rejectedRes.headers.get("set-cookie") ?? "";
    const after401Val = decodeURIComponent(
      setCookie3.split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(after401Val)).toEqual({ SA: "v1.0002.sig-sa" });

    // 4. POST /api/v1/session-reset forwards DELETE /api/v1/session with SA token before expiring cookie
    const resetRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: setCookie3.split(";")[0]!,
          "X-Request-ID": "req-reset-sa",
        },
        body: JSON.stringify({ country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    expect(resetRes.status).toBe(200);
    expect(await resetRes.json()).toEqual({ ok: true, country: "SA" });
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "http://runtime-backend.internal:8080/api/v1/session",
      expect.objectContaining({
        method: "DELETE",
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );
    const deleteHeaders = fetchMock.mock.calls[3]?.[1]?.headers as Headers;
    expect(deleteHeaders.get("x-session-token")).toBe("v1.0002.sig-sa");
    expect(deleteHeaders.get("x-request-id")).toBe("req-reset-sa");
    expect(resetRes.headers.get("x-session-token")).toBeNull();
    expect(resetRes.headers.get("set-cookie")).toContain("Max-Age=0");

    // 5. Corrupted cookie is dropped silently before forwarding upstream
    const corruptReq = new NextRequest("http://localhost:3000/api/v1/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Cookie: `${SESSION_COOKIE_NAME}=%7Bnot-json`,
      },
      body: JSON.stringify({ message: "اختبار", country: "EG" }),
    });
    const recRes = await v1Post(corruptReq, { params: Promise.resolve({ path: ["chat"] }) });
    expect(recRes.status).toBe(200);
    const req5Headers = fetchMock.mock.calls[4]?.[1]?.headers as Headers;
    expect(req5Headers.get("x-session-token")).toBeNull();

    if (originalNodeEnv !== undefined) {
      vi.stubEnv("NODE_ENV", originalNodeEnv);
    }
  });

  it("allowlists POST /api/v1/chat/stream, pipes SSE unbuffered, enforces method/route guards, and keeps cookie logic identical (T2.10)", async () => {
    process.env.BACKEND_API_URL = "http://backend-api.internal:8000";

    // Reject GET on chat/stream (405) and unallowlisted multi-segment paths (404)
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

    // Stream chunks arrive progressively without calling response.text() buffering on upstream body
    const encoder = new TextEncoder();
    const fetchMock = vi
      .fn<typeof fetch>()
      // 1. Streaming SSE success for EG (mints EG token into HttpOnly cookie without exposing header)
      .mockImplementationOnce(async () => {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              encoder.encode(
                'event: intent\ndata: {"action":"search","status":null,"intent":null,"language":"ar","tier_used":"tier0"}\n\n',
              ),
            );
            controller.enqueue(
              encoder.encode(
                'event: done\ndata: {"status":"ok","reply":"تم"}\n\n',
              ),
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
      // 2. Upstream 401 JSON on /api/v1/chat/stream clears EG while keeping SA cookie entry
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
    expect(streamRes.headers.get("cache-control")).toBe("no-cache, no-transform");
    expect(streamRes.headers.get("x-accel-buffering")).toBe("no");
    expect(streamRes.headers.get("x-request-id")).toBe("req-proxy-sse-1");
    expect(streamRes.headers.get("x-degraded-mode")).toBe("spend_cap");
    expect(streamRes.headers.get("x-session-token")).toBeNull();

    const upHeaders1 = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    expect(upHeaders1.get("x-session-token")).toBeNull();
    expect(fetchMock.mock.calls[0]?.[0]).toBe("http://backend-api.internal:8000/api/v1/chat/stream");

    const setCookieHeader = streamRes.headers.get("set-cookie") ?? "";
    expect(setCookieHeader.toLowerCase()).toContain("httponly");
    const decodedMap = JSON.parse(
      decodeURIComponent(
        setCookieHeader.split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
      ),
    );
    expect(decodedMap).toEqual({ EG: "v1.stream0001.sig1" });

    // Read SSE body incrementally via reader (confirming ReadableStream passthrough)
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

    // 401 on chat/stream injects market token, parses JSON error, clears EG while preserving SA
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
    const upHeaders2 = fetchMock.mock.calls[1]?.[1]?.headers as Headers;
    expect(upHeaders2.get("x-session-token")).toBe("v1.stream0001.sig1");
    const after401Cookie = decodeURIComponent(
      (rejectedStreamRes.headers.get("set-cookie") ?? "")
        .split(";")[0]!
        .slice(`${SESSION_COOKIE_NAME}=`.length),
    );
    expect(JSON.parse(after401Cookie)).toEqual({ SA: "v1.sa-keep.sig2" });
  });

  it("proxies /api/v1/feedback safely without minting cookies on 200 and clears active market on 401 (T2.8)", async () => {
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
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": "req-fb-401",
            },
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
    const upstreamHeaders1 = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    expect(upstreamHeaders1.get("x-session-token")).toBe("v1.sa-token.sig2");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("http://backend-api.internal:8000/api/v1/feedback");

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

  it("POST /api/v1/session-reset forwards DELETE /api/v1/session best-effort before clearing target market cookie (F-11)", async () => {
    process.env.BACKEND_API_URL = "http://backend-api.internal:8000";

    const callOrder: string[] = [];
    const fetchMock = vi
      .fn<typeof fetch>()
      // 1. Happy path 204 while preserving sibling market cookie
      .mockImplementationOnce(async () => {
        callOrder.push("upstream_delete_ok");
        return new Response(null, { status: 204 });
      })
      // 2. Backend 401 -> still clears cookie cleanly
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error_code: "invalid_session_token" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      )
      // 3. Backend 404 -> still clears cookie cleanly
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
      // 4. Network error / timeout -> still clears cookie cleanly without leaking token or backend host
      .mockRejectedValueOnce(
        new Error("ECONNREFUSED http://backend-api.internal:8000 token=v1.ae-tok.sig3"),
      );
    vi.stubGlobal("fetch", fetchMock);

    const multiMarketCookie = encodeURIComponent(
      JSON.stringify({ EG: "v1.eg-tok.sig1", SA: "v1.sa-tok.sig2", AE: "v1.ae-tok.sig3" }),
    );

    // 1. Reset EG only: forwards DELETE with EG token, preserves SA & AE in cookie
    const resEg = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${multiMarketCookie}`,
          "X-Session-Token": "v1.spoofed-header.sig",
          "X-Request-ID": "req-f11-reset-eg",
        },
        body: JSON.stringify({ country: "EG" }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    callOrder.push("cookie_cleared_response");
    expect(callOrder).toEqual(["upstream_delete_ok", "cookie_cleared_response"]);
    expect(resEg.status).toBe(200);
    expect(await resEg.json()).toEqual({ ok: true, country: "EG" });
    expect(resEg.headers.get("x-session-token")).toBeNull();
    const h1 = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    expect(fetchMock.mock.calls[0]?.[0]).toBe("http://backend-api.internal:8000/api/v1/session");
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("DELETE");
    expect(h1.get("x-session-token")).toBe("v1.eg-tok.sig1");
    expect(h1.get("x-request-id")).toBe("req-f11-reset-eg");
    const remainingAfterEg = JSON.parse(
      decodeURIComponent(
        (resEg.headers.get("set-cookie") ?? "").split(";")[0]!.slice(`${SESSION_COOKIE_NAME}=`.length),
      ),
    );
    expect(remainingAfterEg).toEqual({ SA: "v1.sa-tok.sig2", AE: "v1.ae-tok.sig3" });

    // 2. Backend 401, 404, and network error all still clear cookie cleanly without leaking secrets
    for (const [country, expectedToken] of [
      ["SA", "v1.sa-tok.sig2"],
      ["EG", "v1.eg-tok.sig1"],
      ["AE", "v1.ae-tok.sig3"],
    ] as const) {
      const res = await v1Post(
        new NextRequest("http://localhost:3000/api/v1/session-reset", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Cookie: `${SESSION_COOKIE_NAME}=${multiMarketCookie}`,
          },
          body: JSON.stringify({ country }),
        }),
        { params: Promise.resolve({ path: ["session-reset"] }) },
      );
      expect(res.status).toBe(200);
      const bodyText = await res.text();
      expect(JSON.parse(bodyText)).toEqual({ ok: true, country });
      expect(bodyText).not.toContain(expectedToken);
      expect(bodyText).not.toContain("backend-api.internal");
      expect(res.headers.get("x-session-token")).toBeNull();
      const updated = JSON.parse(
        decodeURIComponent(
          (res.headers.get("set-cookie") ?? "")
            .split(";")[0]!
            .slice(`${SESSION_COOKIE_NAME}=`.length),
        ),
      );
      expect(updated[country]).toBeUndefined();
    }

    // 3. No token for target market in cookie (even with spoofed header) -> 0 upstream calls
    const callsBeforeNoCookie = fetchMock.mock.calls.length;
    const egOnlyCookie = encodeURIComponent(JSON.stringify({ EG: "v1.eg-only.sig" }));
    const noTokenRes = await v1Post(
      new NextRequest("http://localhost:3000/api/v1/session-reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: `${SESSION_COOKIE_NAME}=${egOnlyCookie}`,
          "X-Session-Token": "v1.spoofed-sa.sig",
        },
        body: JSON.stringify({ country: "SA" }),
      }),
      { params: Promise.resolve({ path: ["session-reset"] }) },
    );
    expect(noTokenRes.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(callsBeforeNoCookie);
  });
});
