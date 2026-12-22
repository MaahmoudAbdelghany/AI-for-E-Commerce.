import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiClientError,
  extractDegradedMode,
  fetchBetaAccessStatus,
  fetchHealth,
  fetchMarkets,
  isChatStreamingEnabled,
  resetAllMarketSessions,
  resetMarketSession,
  searchOffers,
  sendChatTurn,
  sendFeedback,
  streamChatTurn,
  unlockBetaAccess,
} from "@/lib/api";
import type {
  ChatResponse,
  ChatStreamEvent,
  HealthResponse,
  MarketsResponse,
  SearchResponse,
} from "@/lib/contracts";

function jsonResponse(body: unknown, status = 200, headers?: Record<string, string>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...(headers ?? {}),
    },
  });
}

function sseResponse(
  chunks: string[],
  status = 200,
  headers?: Record<string, string>,
): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status,
    headers: {
      "Content-Type": "text/event-stream; charset=utf-8",
      ...(headers ?? {}),
    },
  });
}

describe("api client (unit & edge)", () => {
  const originalBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL;
  const originalStreaming = process.env.NEXT_PUBLIC_CHAT_STREAMING;

  beforeEach(() => {
    delete process.env.NEXT_PUBLIC_API_BASE_URL;
    delete process.env.NEXT_PUBLIC_CHAT_STREAMING;
  });

  afterEach(() => {
    if (originalBaseUrl === undefined) {
      delete process.env.NEXT_PUBLIC_API_BASE_URL;
    } else {
      process.env.NEXT_PUBLIC_API_BASE_URL = originalBaseUrl;
    }
    if (originalStreaming === undefined) {
      delete process.env.NEXT_PUBLIC_CHAT_STREAMING;
    } else {
      process.env.NEXT_PUBLIC_CHAT_STREAMING = originalStreaming;
    }
    vi.unstubAllGlobals();
  });

  it("typed client calls relative proxy routes and preserves DecimalString contracts", async () => {
    const marketsPayload: MarketsResponse = {
      markets: [
        {
          country: "EG",
          currency: "EGP",
          name_en: "Egypt",
          name_ar: "مصر",
          currency_label_en: "EGP",
          currency_label_ar: "جنيه مصري",
          serper_gl: "eg",
          stores: [
            { store_id: "noon", label_en: "Noon", label_ar: "نون", primary_domain: "noon.com" },
          ],
        },
      ],
      default_country: "EG",
      default_store: "both",
      request_id: "req-markets-1",
    };

    const healthPayload: HealthResponse = {
      status: "ok",
      app_env: "local",
      catalog_mode: "seed",
      llm_mode: "fake",
      cache_backend: "memory",
      session_backend: "sqlite",
      version: "0.1.0",
    };

    const chatPayload: ChatResponse = {
      status: "ok",
      reply: "تم العثور على أفضل العروض",
      action: "search",
      active_intent: {
        query: "Anker earbuds",
        country: "EG",
        store: "both",
        max_budget: "3500.00",
        min_rating: null,
        exclude_keywords: [],
        include_accessories: false,
        language: "ar",
      },
      top_offers: [
        {
          rank: 1,
          offer: {
            offer_id: "eg-noon-anker-l4nc",
            title: "Anker Soundcore Liberty 4 NC",
            price: "3299.00",
            currency: "EGP",
            store: "noon",
            country: "EG",
            url: "https://www.noon.com/egypt-ar/anker-l4nc/p/",
            rating: 4.7,
            review_count: 620,
            image_url: "https://f.nooncdn.com/p/anker.jpg",
            in_stock: true,
          },
          value_score: 88.5,
          price_norm: 0.72,
          bayesian_rating: 4.65,
          match_reasons: ["best_overall_value", "within_budget"],
        },
        {
          rank: 2,
          offer: {
            offer_id: "eg-amazon-anker-r50i",
            title: "Anker Soundcore R50i",
            price: "1199.00",
            currency: "EGP",
            store: "amazon",
            country: "EG",
            url: "https://www.amazon.eg/dp/B0C3ANKEG1",
            rating: 4.6,
            review_count: 890,
            image_url: null,
            in_stock: true,
          },
          value_score: 84.1,
          price_norm: 1.0,
          bayesian_rating: 4.58,
          match_reasons: ["lowest_price"],
        },
      ],
      ranking_result: {
        ranked_offers: [],
        total_candidates: 4,
        filtered_accessories_count: 1,
        filtered_outliers_count: 0,
        degraded_fewer_than_k: true,
      },
      telemetry: {
        llm_calls: 2,
        catalog_called: true,
        catalog_cache_hit: false,
        catalog_source_mode: "seed",
        used_rule_intent_fallback: false,
        used_template_summary: false,
        degraded_reason: null,
        latency_ms: 42.5,
      },
      request_id: "req-chat-1",
    };

    const searchPayload: SearchResponse = {
      intent: {
        query: "air fryer",
        country: "EG",
        store: "amazon",
        max_budget: "8000.00",
        min_rating: 4.0,
        exclude_keywords: [],
        include_accessories: false,
        language: "en",
      },
      ranking_result: {
        ranked_offers: [chatPayload.top_offers[0]!],
        total_candidates: 2,
        filtered_accessories_count: 0,
        filtered_outliers_count: 0,
        degraded_fewer_than_k: true,
      },
      source_mode: "seed",
      cache_hit: true,
      latency_ms: 11.2,
      request_id: "req-search-1",
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(marketsPayload))
      .mockResolvedValueOnce(jsonResponse(healthPayload))
      .mockResolvedValueOnce(jsonResponse(chatPayload))
      .mockResolvedValueOnce(jsonResponse(searchPayload));

    vi.stubGlobal("fetch", fetchMock);

    const abortController = new AbortController();
    const markets = await fetchMarkets(abortController.signal);
    const health = await fetchHealth();
    const chat = await sendChatTurn({
      message: "سماعة أنكر",
      country: "EG",
      store: "both",
      max_budget: "3500",
      language: "ar",
    });
    const search = await searchOffers({
      query: "air fryer",
      country: "EG",
      store: "amazon",
      max_budget: 8000,
      min_rating: 4.0,
      include_accessories: false,
      language: "en",
    });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/markets",
      expect.objectContaining({ method: "GET", signal: abortController.signal }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/health",
      expect.objectContaining({ method: "GET" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/chat",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          message: "سماعة أنكر",
          country: "EG",
          store: "both",
          max_budget: "3500.00",
          language: "ar",
        }),
      }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/search",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          query: "air fryer",
          country: "EG",
          store: "amazon",
          max_budget: 8000,
          min_rating: 4.0,
          include_accessories: false,
          language: "en",
        }),
      }),
    );

    expect(markets.request_id).toBe("req-markets-1");
    expect(health.status).toBe("ok");
    expect(chat.top_offers[0]?.offer.price).toBe("3299.00");
    expect(chat.top_offers.map((item) => item.rank)).toEqual([1, 2]);
    expect(chat.active_intent?.max_budget).toBe("3500.00");
    expect(search.ranking_result.ranked_offers[0]?.offer.price).toBe("3299.00");
  });

  it("ApiClientError parses ErrorResponse, Retry-After, and non-JSON fallbacks", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse(
          {
            error_code: "validation_error",
            message: "Invalid search parameters.",
            retriable: false,
            request_id: "req-422",
            details: [{ loc: ["body", "query"], msg: "String should have at least 1 character" }],
          },
          422,
          { "X-Request-ID": "req-422" },
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          {
            error_code: "rate_limit_exceeded",
            message: "Rate limit exceeded. Please retry later.",
            retriable: true,
            request_id: "req-429",
            details: null,
          },
          429,
          { "Retry-After": "45", "X-Request-ID": "req-429" },
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          {
            error_code: "backend_unreachable",
            message: "Backend service is temporarily unavailable.",
            retriable: true,
            request_id: "req-503",
            details: null,
          },
          503,
        ),
      )
      .mockResolvedValueOnce(
        new Response("<html><body>502 Bad Gateway</body></html>", {
          status: 502,
          headers: { "Content-Type": "text/html", "X-Request-ID": "req-502" },
        }),
      )
      .mockResolvedValueOnce(
        new Response("not-valid-json", {
          status: 200,
          headers: { "Content-Type": "text/plain", "X-Request-ID": "req-bad-200" },
        }),
      );

    vi.stubGlobal("fetch", fetchMock);

    await expect(sendChatTurn({ message: "test" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 422,
      errorCode: "validation_error",
      retriable: false,
      requestId: "req-422",
      retryAfterSeconds: null,
      details: [{ loc: ["body", "query"], msg: "String should have at least 1 character" }],
    });

    await expect(searchOffers({ query: "anker" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 429,
      errorCode: "rate_limit_exceeded",
      retriable: true,
      requestId: "req-429",
      retryAfterSeconds: 45,
    });

    await expect(fetchHealth()).rejects.toMatchObject({
      name: "ApiClientError",
      status: 503,
      errorCode: "backend_unreachable",
      retriable: true,
      requestId: "req-503",
    });

    await expect(fetchMarkets()).rejects.toMatchObject({
      name: "ApiClientError",
      status: 502,
      errorCode: "http_error",
      retriable: true,
      requestId: "req-502",
      details: null,
    });

    await expect(fetchMarkets()).rejects.toMatchObject({
      name: "ApiClientError",
      status: 200,
      errorCode: "invalid_json",
      retriable: false,
      requestId: "req-bad-200",
    });
  });

  it("api client validates max_budget bounds client-side and wraps fetch network errors", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    const invalidBudgets: Array<string | number> = [0, -10, 10_000_000.01, "0", "-5", "NaN", "1e50", ""];
    for (const badBudget of invalidBudgets) {
      await expect(
        sendChatTurn({ message: "earbuds", max_budget: badBudget }),
      ).rejects.toBeInstanceOf(ApiClientError);
      await expect(
        searchOffers({ query: "earbuds", max_budget: badBudget }),
      ).rejects.toMatchObject({
        status: 422,
        errorCode: "invalid_budget",
        retriable: false,
      });
    }

    expect(fetchMock).not.toHaveBeenCalled();

    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(fetchMarkets()).rejects.toMatchObject({
      name: "ApiClientError",
      status: 0,
      errorCode: "network_error",
      retriable: true,
    });

    fetchMock.mockRejectedValueOnce(new DOMException("The operation was aborted", "AbortError"));
    await expect(sendChatTurn({ message: "earbuds" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 0,
      errorCode: "network_error",
      retriable: true,
    });
  });

  it("api client handles explicit NEXT_PUBLIC_API_BASE_URL trailing slashes cleanly", async () => {
    process.env.NEXT_PUBLIC_API_BASE_URL = "http://localhost:8000///";

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          markets: [],
          default_country: "EG",
          default_store: "both",
          request_id: "r1",
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          status: "ok",
          app_env: "local",
          catalog_mode: "seed",
          llm_mode: "fake",
          cache_backend: "memory",
          session_backend: "sqlite",
          version: "0.1.0",
        }),
      );

    vi.stubGlobal("fetch", fetchMock);

    await fetchMarkets();
    await fetchHealth();

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "http://localhost:8000/api/v1/markets",
      expect.any(Object),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "http://localhost:8000/health",
      expect.any(Object),
    );
  });

  it("extracts X-Degraded-Mode on /chat, /search, and 503 errors, and posts session resets", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse(
          {
            status: "ok",
            reply: "Cached results only.",
            action: "search",
            active_intent: null,
            top_offers: [],
            ranking_result: null,
            telemetry: {
              llm_calls: 0,
              catalog_called: false,
              catalog_cache_hit: true,
              catalog_source_mode: "live",
              used_rule_intent_fallback: true,
              used_template_summary: true,
              degraded_reason: "spend_cap_exceeded",
              latency_ms: 4.1,
            },
            request_id: "req-cap-1",
          },
          200,
          { "X-Degraded-Mode": "spend_cap" },
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          {
            error_code: "spend_cap_cache_miss",
            message: "Spend cap reached and cache missed.",
            retriable: false,
            request_id: "req-cap-503",
            details: null,
          },
          503,
          { "X-Degraded-Mode": "spend_cap", "X-Request-ID": "req-cap-503" },
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse({ ok: true, country: "SA" }, 200),
      );

    vi.stubGlobal("fetch", fetchMock);

    const chatRes = await sendChatTurn({ message: "earbuds" });
    expect(extractDegradedMode(chatRes)).toBe("spend_cap");

    await expect(searchOffers({ query: "earbuds" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 503,
      errorCode: "spend_cap_cache_miss",
      degradedMode: "spend_cap",
      retriable: false,
    });

    const resetRes = await resetMarketSession("SA");
    expect(resetRes).toEqual({ ok: true, country: "SA" });
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/session-reset",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ country: "SA" }),
      }),
    );
  });

  it("streamChatTurn emits progressive events, falls back ONLY on explicit unsupported statuses (404/405/406/501) or kill switch, and NEVER double-submits on 5xx/timeout/disconnect (F-55)", async () => {
    const sampleDone: ChatResponse = {
      status: "ok",
      reply: "تم العثور على أفضل العروض.",
      action: "search",
      active_intent: null,
      top_offers: [],
      ranking_result: null,
      telemetry: {
        llm_calls: 1,
        catalog_called: true,
        catalog_cache_hit: false,
        catalog_source_mode: "seed",
        cache_layer: "l2",
        used_rule_intent_fallback: false,
        used_template_summary: true,
        degraded_reason: null,
        latency_ms: 11.2,
      },
      request_id: "req-stream-ok-1",
    };

    // 1. Normal SSE progression + X-Degraded-Mode propagation
    const fetchOk = vi.fn<typeof fetch>().mockResolvedValueOnce(
      sseResponse(
        [
          'event: intent\ndata: {"action":"search","status":null,"intent":null,"language":"ar","tier_used":"tier0"}\n\n',
          'event: offers\ndata: {"top_offers":[],"ranking_result":null,"catalog_called":false,"catalog_cache_hit":true,"catalog_source_mode":"seed","cache_layer":"l2"}\n\n',
          'event: summary\ndata: {"reply":"تم العثور على أفضل العروض.","action":"search","status":"ok","used_template_summary":true,"degraded_reason":null}\n\n',
          `event: done\ndata: ${JSON.stringify(sampleDone)}\n\n`,
        ],
        200,
        { "X-Request-ID": "req-stream-ok-1", "X-Degraded-Mode": "spend_cap" },
      ),
    );
    vi.stubGlobal("fetch", fetchOk);

    const seen: ChatStreamEvent[] = [];
    const streamed = await streamChatTurn(
      { message: "سماعة أنكر" },
      { onEvent: (e) => seen.push(e) },
    );
    expect(fetchOk).toHaveBeenCalledTimes(1);
    expect(seen.map((e) => e.event)).toEqual(["intent", "offers", "summary", "done"]);
    expect(streamed.telemetry.cache_layer).toBe("l2");
    expect(extractDegradedMode(streamed)).toBe("spend_cap");

    // 2. Automatic REST fallback allowed ONLY when streaming is explicitly unsupported (404/405/406/501)
    for (const unsupportedStatus of [404, 405, 406, 501]) {
      const fbMock = vi
        .fn<typeof fetch>()
        .mockResolvedValueOnce(
          jsonResponse(
            {
              error_code: "not_supported",
              message: `status ${unsupportedStatus}`,
              retriable: false,
              request_id: `r-${unsupportedStatus}`,
              details: null,
            },
            unsupportedStatus,
          ),
        )
        .mockResolvedValueOnce(jsonResponse(sampleDone, 200));
      vi.stubGlobal("fetch", fbMock);
      const res = await streamChatTurn({ message: "Anker" });
      expect(res.request_id).toBe("req-stream-ok-1");
      expect(fbMock).toHaveBeenCalledTimes(2);
      expect(fbMock.mock.calls[0]![0]).toBe("/api/v1/chat/stream");
      expect(fbMock.mock.calls[1]![0]).toBe("/api/v1/chat");
    }

    // 3. F-55: ZERO automatic REST fallback on 401/403/413/422/429 AND 500/502/503/504 (no double-spend!)
    for (const status of [401, 403, 413, 422, 429, 500, 502, 503, 504]) {
      const noFbMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
        jsonResponse(
          {
            error_code: status === 503 ? "backend_unreachable" : `err_${status}`,
            message: `blocked ${status}`,
            retriable: status === 429 || status >= 500,
            request_id: `r-${status}`,
            details: null,
          },
          status,
        ),
      );
      vi.stubGlobal("fetch", noFbMock);
      await expect(streamChatTurn({ message: "Anker" })).rejects.toMatchObject({
        name: "ApiClientError",
        status,
        errorCode: status === 503 ? "backend_unreachable" : `err_${status}`,
      });
      expect(noFbMock).toHaveBeenCalledTimes(1);
    }

    // 4. F-55: ZERO REST fallback on network error / proxy timeout, non-SSE 200, or 0-event disconnect
    const netErrMock = vi.fn<typeof fetch>().mockRejectedValueOnce(new TypeError("network down"));
    vi.stubGlobal("fetch", netErrMock);
    await expect(streamChatTurn({ message: "Anker" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 0,
      errorCode: "network_error",
      retriable: true,
    });
    expect(netErrMock).toHaveBeenCalledTimes(1);

    const nonSseMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ status: "ok" }, 200));
    vi.stubGlobal("fetch", nonSseMock);
    await expect(streamChatTurn({ message: "Anker" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 502,
      errorCode: "stream_invalid_response",
      retriable: true,
    });
    expect(nonSseMock).toHaveBeenCalledTimes(1);

    const zeroEventEofMock = vi.fn<typeof fetch>().mockResolvedValueOnce(sseResponse([], 200));
    vi.stubGlobal("fetch", zeroEventEofMock);
    await expect(streamChatTurn({ message: "Anker" })).rejects.toMatchObject({
      name: "ApiClientError",
      status: 0,
      errorCode: "stream_interrupted",
      retriable: true,
    });
    expect(zeroEventEofMock).toHaveBeenCalledTimes(1);

    // 5. Mid-stream drop AFTER first event -> NO fallback, throws retriable stream_interrupted
    const midDropMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      sseResponse([
        'event: intent\ndata: {"action":"search","status":null,"intent":null,"language":"en","tier_used":"tier1"}\n\n',
      ]),
    );
    vi.stubGlobal("fetch", midDropMock);
    await expect(streamChatTurn({ message: "Anker" })).rejects.toMatchObject({
      name: "ApiClientError",
      errorCode: "stream_interrupted",
      retriable: true,
    });
    expect(midDropMock).toHaveBeenCalledTimes(1);

    // 6. SSE error event maps to ApiClientError without REST fallback
    const sseErrMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      sseResponse([
        'event: intent\ndata: {"action":"search","status":null,"intent":null,"language":"en","tier_used":"tier1"}\n\n',
        'event: error\ndata: {"error_code":"internal_error","message":"Please retry.","retriable":true,"request_id":"req-sse-err","details":null}\n\n',
      ]),
    );
    vi.stubGlobal("fetch", sseErrMock);
    await expect(streamChatTurn({ message: "Anker" })).rejects.toMatchObject({
      name: "ApiClientError",
      errorCode: "internal_error",
      retriable: true,
      requestId: "req-sse-err",
    });
    expect(sseErrMock).toHaveBeenCalledTimes(1);

    // 7. Kill switch NEXT_PUBLIC_CHAT_STREAMING=false skips /api/v1/chat/stream directly
    process.env.NEXT_PUBLIC_CHAT_STREAMING = "false";
    expect(isChatStreamingEnabled()).toBe(false);
    const killMock = vi.fn<typeof fetch>().mockResolvedValueOnce(jsonResponse(sampleDone, 200));
    vi.stubGlobal("fetch", killMock);
    await streamChatTurn({ message: "Anker" });
    expect(killMock).toHaveBeenCalledTimes(1);
    expect(killMock.mock.calls[0]![0]).toBe("/api/v1/chat");
  });

  it("supports all-markets session reset (F-87) and closed-beta access status/unlock helpers (F-98)", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ ok: true, all_markets: true, cleared_markets: ["EG", "SA", "AE"] }, 200),
      )
      .mockResolvedValueOnce(jsonResponse({ enabled: true, authorized: false }, 200))
      .mockResolvedValueOnce(jsonResponse({ enabled: true, authorized: true }, 200));
    vi.stubGlobal("fetch", fetchMock);

    const allReset = await resetAllMarketSessions();
    expect(allReset).toEqual({
      ok: true,
      all_markets: true,
      cleared_markets: ["EG", "SA", "AE"],
    });
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/session-reset",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ all_markets: true }),
      }),
    );

    const status = await fetchBetaAccessStatus();
    expect(status).toEqual({ enabled: true, authorized: false });
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/beta-access",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );

    const unlocked = await unlockBetaAccess({
      invite_code: "BETA-EG-2026",
      beta_acknowledged: true,
    });
    expect(unlocked).toEqual({ enabled: true, authorized: true });
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/beta-access",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ invite_code: "BETA-EG-2026", beta_acknowledged: true }),
      }),
    );
  });

  it("posts turn feedback and maps API failures cleanly (T1.10)", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ request_id: "req-fb-1", rating: "up", status: "recorded" }, 200),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          {
            error_code: "feedback_request_not_found",
            message: "Turn not found.",
            retriable: false,
            request_id: "req-fb-404",
            details: null,
          },
          404,
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const okResult = await sendFeedback({
      request_id: "req-fb-1",
      rating: "up",
      country: "EG",
      language: "ar",
    });
    expect(okResult).toEqual({
      request_id: "req-fb-1",
      rating: "up",
      status: "recorded",
    });
    expect(fetchMock.mock.calls[0]![0]).toBe("/api/v1/feedback");
    expect(fetchMock.mock.calls[0]![1]?.method).toBe("POST");
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toEqual({
      request_id: "req-fb-1",
      rating: "up",
      country: "EG",
      language: "ar",
    });

    await expect(
      sendFeedback({ request_id: "req-missing", rating: "down", country: "SA", language: "en" }),
    ).rejects.toMatchObject({
      name: "ApiClientError",
      status: 404,
      errorCode: "feedback_request_not_found",
    });
  });
});
