import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  ActiveComparisonState,
  CountryCode,
  MatchReasonCode,
  TurnAction,
  TurnStatus,
} from "@/lib/contracts";
import {
  formatBayesianScore,
  formatExactPrice,
  formatLastUpdated,
  formatLatencyMs,
  formatRatingValue,
  formatValueScore,
  sanitizeHttpsUrl,
  validateBudgetInput,
} from "@/lib/format";
import {
  getDictionary,
  getMatchReasonLabel,
  MATCH_REASON_LABELS,
  STARTER_PROMPTS,
} from "@/lib/i18n";
import {
  clearAllMarketSessions,
  clearMarketSession,
  DEFAULT_USER_PREFERENCES,
  loadMarketSessions,
  loadPreferences,
  MARKET_SESSION_TTL_MS,
  MARKET_SESSIONS_STORAGE_KEY,
  PREFS_STORAGE_KEY,
  saveMarketSessions,
  savePreferences,
} from "@/lib/storage";

const ALL_MATCH_REASONS: MatchReasonCode[] = [
  "best_overall_value",
  "lowest_price",
  "top_bayesian_rating",
  "high_review_confidence",
  "within_budget",
  "unrated_fallback",
  "strong_value_runner_up",
];

const ALL_TURN_ACTIONS: TurnAction[] = ["search", "compare", "clarify", "off_topic", "refuse"];
const ALL_TURN_STATUSES: TurnStatus[] = ["ok", "clarify", "off_topic", "refused", "degraded"];

describe("format, i18n, and storage (unit & edge)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("formatExactPrice preserves Decimal digits, i18n covers all codes, and sanitizeHttpsUrl enforces https", () => {
    expect(formatExactPrice("3299.00", "EGP", "en")).toBe("3,299.00 EGP");
    expect(formatExactPrice("3299.00", "EGP", "ar")).toBe("3,299.00 جنيه مصري");
    expect(formatExactPrice("9999999.99", "SAR", "en")).toBe("9,999,999.99 SAR");
    // Verifies string-based formatting with zero IEEE-754 float precision drift on >53-bit digits
    expect(formatExactPrice("123456789012345678.95", "AED", "en")).toBe(
      "123,456,789,012,345,678.95 AED",
    );

    const arDict = getDictionary("ar");
    const enDict = getDictionary("en");
    for (const reason of ALL_MATCH_REASONS) {
      expect(MATCH_REASON_LABELS[reason].ar.length).toBeGreaterThan(0);
      expect(MATCH_REASON_LABELS[reason].en.length).toBeGreaterThan(0);
      expect(arDict.workspace.matchReasons[reason]).toBe(MATCH_REASON_LABELS[reason].ar);
      expect(enDict.workspace.matchReasons[reason]).toBe(MATCH_REASON_LABELS[reason].en);
      expect(getMatchReasonLabel(reason, "ar")).toBe(MATCH_REASON_LABELS[reason].ar);
      expect(getMatchReasonLabel(reason, "en")).toBe(MATCH_REASON_LABELS[reason].en);
    }

    for (const action of ALL_TURN_ACTIONS) {
      expect(arDict.workspace.turnActions[action].length).toBeGreaterThan(0);
      expect(enDict.workspace.turnActions[action].length).toBeGreaterThan(0);
    }
    for (const status of ALL_TURN_STATUSES) {
      expect(arDict.workspace.turnStatuses[status].length).toBeGreaterThan(0);
      expect(enDict.workspace.turnStatuses[status].length).toBeGreaterThan(0);
    }

    expect(arDict.workspace.banners.rateLimitTitle).toContain("429");
    expect(enDict.workspace.banners.networkErrorTitle).toContain("503");

    for (const country of ["EG", "SA", "AE"] as CountryCode[]) {
      expect(STARTER_PROMPTS[country].length).toBeGreaterThanOrEqual(3);
      for (const prompt of STARTER_PROMPTS[country]) {
        expect(prompt.labelAr.length).toBeGreaterThan(0);
        expect(prompt.labelEn.length).toBeGreaterThan(0);
        expect(prompt.queryAr.length).toBeGreaterThan(0);
        expect(prompt.queryEn.length).toBeGreaterThan(0);
        // Starter prompts must stay search-oriented so backend rule fallback classifies them as SEARCH, not COMPARE.
        expect(prompt.queryEn).not.toMatch(/\b(?:compare|comparison|vs|versus)\b/i);
        expect(prompt.queryAr).not.toMatch(/(?:قارن|مقارن[ةه])/);
      }
    }

    expect(sanitizeHttpsUrl("https://www.amazon.eg/dp/B0C3ANKEG1")).toBe(
      "https://www.amazon.eg/dp/B0C3ANKEG1",
    );
    expect(sanitizeHttpsUrl("https://www.noon.com/egypt-ar/anker-l4nc/p/?ref=1")).toBe(
      "https://www.noon.com/egypt-ar/anker-l4nc/p/?ref=1",
    );

    expect(sanitizeHttpsUrl("http://www.amazon.eg/dp/B0C3ANKEG1")).toBeNull();
    expect(sanitizeHttpsUrl("javascript:alert(1)")).toBeNull();
    expect(sanitizeHttpsUrl("data:text/html,<script>alert(1)</script>")).toBeNull();
    expect(sanitizeHttpsUrl("vbscript:msgbox(1)")).toBeNull();
    expect(sanitizeHttpsUrl("https://user:pass@www.amazon.eg/dp/B0C3ANKEG1")).toBeNull();
    expect(sanitizeHttpsUrl("https://@www.amazon.eg/dp/B0C3ANKEG1")).toBeNull();
    expect(sanitizeHttpsUrl("https://www.amazon.eg\\dp\\1")).toBeNull();
    expect(sanitizeHttpsUrl(" https://www.amazon.eg/dp/1")).toBeNull();
    expect(sanitizeHttpsUrl("https://www.amazon.eg/dp/1\n")).toBeNull();
    expect(sanitizeHttpsUrl(null)).toBeNull();
    expect(sanitizeHttpsUrl("")).toBeNull();
  });

  it("storage isolates EG/SA/AE market sessions and works safely under SSR", () => {
    savePreferences({ country: "SA", store: "noon", language: "en" });
    expect(loadPreferences()).toEqual({ country: "SA", store: "noon", language: "en" });

    const egComparison: ActiveComparisonState = {
      mode: "chat",
      queryLabel: "Anker earbuds",
      rankedOffers: [],
      rankingResult: null,
      sourceMode: "seed",
      cacheHit: false,
      llmCalls: 1,
      latencyMs: 35,
      requestId: "req-eg-1",
      degradedReason: null,
      status: "ok",
      updatedAtIso: "2026-11-16T20:00:00Z",
    };

    const initial = loadMarketSessions();
    initial.EG = {
      hasActiveSession: true,
      messages: [
        {
          id: "m1",
          role: "user",
          content: "سماعة أنكر",
          createdAtIso: "2026-11-16T20:00:00Z",
        },
      ],
      activeComparison: egComparison,
    };
    initial.SA = {
      hasActiveSession: true,
      messages: [
        {
          id: "m2",
          role: "user",
          content: "قلاية هوائية",
          createdAtIso: "2026-11-16T20:01:00Z",
        },
      ],
      activeComparison: null,
    };
    saveMarketSessions(initial);

    const reloaded = loadMarketSessions();
    expect(reloaded.EG.hasActiveSession).toBe(true);
    expect(reloaded.SA.hasActiveSession).toBe(true);
    expect(reloaded.AE.hasActiveSession).toBe(false);
    const rawSaved = window.localStorage.getItem(MARKET_SESSIONS_STORAGE_KEY) ?? "";
    expect(rawSaved).not.toBe("");
    expect(rawSaved).not.toContain("sessionId");

    const afterClear = clearMarketSession("EG");
    expect(afterClear.EG.hasActiveSession).toBe(false);
    expect(afterClear.EG.messages).toEqual([]);
    expect(afterClear.EG.activeComparison).toBeNull();
    expect(afterClear.SA.hasActiveSession).toBe(true);
    expect(afterClear.SA.messages).toHaveLength(1);

    // SSR mode (window undefined)
    vi.stubGlobal("window", undefined);
    expect(loadPreferences()).toEqual(DEFAULT_USER_PREFERENCES);
    expect(() => savePreferences({ country: "AE", store: "both", language: "ar" })).not.toThrow();
    const ssrSessions = loadMarketSessions();
    expect(ssrSessions.EG.hasActiveSession).toBe(false);
    expect(ssrSessions.SA.hasActiveSession).toBe(false);
    expect(ssrSessions.AE.hasActiveSession).toBe(false);
    expect(() => saveMarketSessions(ssrSessions)).not.toThrow();
    expect(() => clearMarketSession("SA")).not.toThrow();
  });

  it("validateBudgetInput and formatExactPrice reject malformed/out-of-range inputs cleanly", () => {
    expect(validateBudgetInput("")).toEqual({ valid: true, normalized: null, error: null });
    expect(validateBudgetInput("   ")).toEqual({ valid: true, normalized: null, error: null });
    expect(validateBudgetInput("2499.95")).toEqual({
      valid: true,
      normalized: "2499.95",
      error: null,
    });
    expect(validateBudgetInput("10000000")).toEqual({
      valid: true,
      normalized: "10000000.00",
      error: null,
    });

    expect(validateBudgetInput("0")).toEqual({
      valid: false,
      normalized: null,
      error: "non_positive",
    });
    expect(validateBudgetInput("-5")).toEqual({
      valid: false,
      normalized: null,
      error: "non_positive",
    });
    expect(validateBudgetInput("0.001")).toEqual({
      valid: false,
      normalized: null,
      error: "non_positive",
    });
    expect(validateBudgetInput("10000000.01")).toEqual({
      valid: false,
      normalized: null,
      error: "exceeds_max",
    });
    expect(validateBudgetInput("10000000.001")).toEqual({
      valid: false,
      normalized: null,
      error: "exceeds_max",
    });
    expect(validateBudgetInput("1e50")).toEqual({
      valid: false,
      normalized: null,
      error: "invalid_number",
    });
    expect(validateBudgetInput("abc")).toEqual({
      valid: false,
      normalized: null,
      error: "invalid_number",
    });

    expect(formatRatingValue(null, 0, "ar")).toBe("غير مُقيّم");
    expect(formatRatingValue(4.7, 0, "en")).toBe("Unrated");
    expect(formatRatingValue(4.7, 620, "en")).toBe("4.7 / 5 (620 reviews)");
    expect(formatBayesianScore(4.651)).toBe("4.65 / 5.0");
    expect(formatValueScore(88.54)).toBe("88.5 / 100");
    expect(formatLatencyMs(42.3, "en")).toBe("42 ms");
    expect(formatLatencyMs(42.3, "ar")).toBe("42 مللي ثانية");

    expect(formatExactPrice("not-a-price", "EGP", "en")).toBe("not-a-price EGP");
    expect(formatExactPrice("0003299.50", "EGP", "en")).toBe("3,299.50 EGP");
    expect(formatExactPrice("   -42.10  ", "AED", "en")).toBe("-42.10 AED");
    expect(formatExactPrice("1500", "SAR", "ar")).toBe("1,500 ريال سعودي");
  });

  it("storage recovers cleanly from corrupted localStorage JSON and invalid schemas", () => {
    window.localStorage.setItem(PREFS_STORAGE_KEY, "{not-valid-json");
    window.localStorage.setItem(MARKET_SESSIONS_STORAGE_KEY, "{broken-sessions");

    expect(loadPreferences()).toEqual(DEFAULT_USER_PREFERENCES);
    const recoveredSessions = loadMarketSessions();
    expect(recoveredSessions.EG).toEqual({
      hasActiveSession: false,
      messages: [],
      activeComparison: null,
    });
    expect(recoveredSessions.SA).toEqual({
      hasActiveSession: false,
      messages: [],
      activeComparison: null,
    });
    expect(recoveredSessions.AE).toEqual({
      hasActiveSession: false,
      messages: [],
      activeComparison: null,
    });

    window.localStorage.setItem(
      PREFS_STORAGE_KEY,
      JSON.stringify({ country: "US", store: "ebay", language: "fr" }),
    );
    window.localStorage.setItem(
      MARKET_SESSIONS_STORAGE_KEY,
      JSON.stringify({
        EG: {
          sessionId: "",
          messages: [
            "bad",
            {
              id: "m-valid-with-bad-telemetry",
              role: "assistant",
              content: "ok reply",
              createdAtIso: "2026-11-16T20:00:00Z",
              telemetry: { llm_calls: "not-a-number" },
            },
          ],
          activeComparison: {
            mode: "chat",
            queryLabel: "Anker",
            rankedOffers: [null],
            rankingResult: null,
            sourceMode: "seed",
            cacheHit: false,
            llmCalls: 1,
            latencyMs: 10,
            requestId: "req-1",
            degradedReason: null,
            status: "ok",
            updatedAtIso: "2026-11-16T20:00:00Z",
          },
        },
        SA: {
          sessionId: "sess-sa-nested",
          messages: [],
          activeComparison: {
            mode: "search",
            queryLabel: "air fryer",
            rankedOffers: [
              {
                rank: 1,
                offer: {
                  offer_id: "sa-1",
                  title: "Valid Offer",
                  price: "299.00",
                  currency: "SAR",
                  store: "noon",
                  country: "SA",
                  url: "https://www.noon.com/saudi-ar/p/1",
                  rating: 4.5,
                  review_count: 10,
                  image_url: null,
                  in_stock: true,
                },
                value_score: 85,
                price_norm: 0.9,
                bayesian_rating: 4.4,
                match_reasons: ["best_overall_value"],
              },
            ],
            rankingResult: { total_candidates: "corrupt" },
            sourceMode: "seed",
            cacheHit: false,
            llmCalls: 0,
            latencyMs: 8,
            requestId: "req-sa-1",
            degradedReason: null,
            status: "search_ok",
            updatedAtIso: "2026-11-16T20:00:00Z",
          },
        },
        AE: {
          sessionId: null,
          messages: [],
          activeComparison: {
            mode: "chat",
            queryLabel: "broken offer",
            rankedOffers: [{ rank: 1, offer: { offer_id: "x", store: "ebay" }, value_score: 50, price_norm: 0.5, bayesian_rating: 4, match_reasons: [] }],
            rankingResult: null,
            sourceMode: null,
            cacheHit: false,
            llmCalls: 1,
            latencyMs: 12,
            requestId: "req-ae-1",
            degradedReason: null,
            status: "ok",
            updatedAtIso: "2026-11-16T20:00:00Z",
          },
        },
      }),
    );

    expect(loadPreferences()).toEqual(DEFAULT_USER_PREFERENCES);
    const reloaded = loadMarketSessions(Date.parse("2026-11-16T21:00:00Z"));
    expect(reloaded.EG).toEqual({
      hasActiveSession: false,
      messages: [
        {
          id: "m-valid-with-bad-telemetry",
          role: "assistant",
          content: "ok reply",
          createdAtIso: "2026-11-16T20:00:00Z",
        },
      ],
      activeComparison: null,
      savedAtMs: Date.parse("2026-11-16T20:00:00Z"),
    });
    // Legacy sessionId fields stored before Feature 5.1 are ignored completely (cookie-only session).
    expect(reloaded.SA.hasActiveSession).toBe(false);
    expect("sessionId" in reloaded.SA).toBe(false);
    expect(reloaded.SA.activeComparison?.rankedOffers).toHaveLength(1);
    expect(reloaded.SA.activeComparison?.rankingResult).toBeNull();
    expect(reloaded.AE.activeComparison).toBeNull();
  });

  it("formatLastUpdated formats relative AR/EN timestamps with Latin digits and storage preserves fetched_at & cache_layer (T1.12/T1.15/T1.17)", () => {
    const now = new Date("2026-06-01T12:30:00Z");

    expect(formatLastUpdated("2026-06-01T12:29:30Z", "en", now)).toBe("Last updated: just now");
    expect(formatLastUpdated("2026-06-01T12:29:30Z", "ar", now)).toBe("آخر تحديث: الآن");
    expect(formatLastUpdated("2026-06-01T12:35:00Z", "en", now)).toBe("Last updated: just now");
    expect(formatLastUpdated("2026-06-01T12:35:00Z", "ar", now)).toBe("آخر تحديث: الآن");

    expect(formatLastUpdated("2026-06-01T12:25:00Z", "en", now)).toBe(
      "Last updated: 5 minutes ago",
    );
    expect(formatLastUpdated("2026-06-01T12:25:00Z", "ar", now)).toBe(
      "آخر تحديث: قبل 5 دقائق",
    );

    const ar2h = formatLastUpdated("2026-06-01T10:30:00Z", "ar", now);
    const en2h = formatLastUpdated("2026-06-01T10:30:00Z", "en", now);
    expect(en2h).toBe("Last updated: 2 hours ago");
    expect(ar2h).toMatch(/^آخر تحديث:/);
    expect(ar2h).not.toMatch(/[٠-٩]/);

    expect(formatLastUpdated(null, "en", now)).toBeNull();
    expect(formatLastUpdated(undefined, "ar", now)).toBeNull();
    expect(formatLastUpdated("not-a-timestamp", "en", now)).toBeNull();
    expect(formatLastUpdated("2026-06-01T12:00:00", "en", now)).toBeNull();

    // T1.12/T1.17 storage round-trip preserves valid fetched_at & cache_layer while stripping invalid fetched_at
    const validTs = "2026-06-01T12:20:00Z";
    window.localStorage.setItem(
      MARKET_SESSIONS_STORAGE_KEY,
      JSON.stringify({
        EG: {
          hasActiveSession: true,
          messages: [
            {
              id: "msg-l2-1",
              role: "assistant",
              content: "Cached reply",
              createdAtIso: "2026-06-01T12:21:00Z",
              status: "ok",
              action: "search",
              requestId: "req-storage-1",
              feedback: "up",
              telemetry: {
                llm_calls: 1,
                catalog_called: false,
                catalog_cache_hit: true,
                catalog_source_mode: "seed",
                cache_layer: "l2",
                used_rule_intent_fallback: false,
                used_template_summary: true,
                degraded_reason: null,
                latency_ms: 4.5,
              },
            },
            {
              id: "msg-invalid-fb",
              role: "assistant",
              content: "Reply with invalid persisted feedback",
              createdAtIso: "2026-06-01T12:22:00Z",
              feedback: "invalid-value",
            },
          ],
          activeComparison: {
            mode: "chat",
            queryLabel: "Anker",
            rankedOffers: [
              {
                rank: 1,
                offer: {
                  offer_id: "eg-valid-ts",
                  title: "Anker Valid",
                  price: "1500.00",
                  currency: "EGP",
                  store: "noon",
                  country: "EG",
                  url: "https://www.noon.com/egypt-en/p/1",
                  rating: 4.5,
                  review_count: 100,
                  image_url: null,
                  in_stock: true,
                  fetched_at: validTs,
                },
                value_score: 90,
                price_norm: 1,
                bayesian_rating: 4.5,
                match_reasons: [],
              },
              {
                rank: 2,
                offer: {
                  offer_id: "eg-bad-ts",
                  title: "Anker Bad Timestamp",
                  price: "1600.00",
                  currency: "EGP",
                  store: "amazon",
                  country: "EG",
                  url: "https://www.amazon.eg/dp/B2",
                  rating: 4.4,
                  review_count: 50,
                  image_url: null,
                  in_stock: true,
                  fetched_at: "not-iso-timestamp",
                },
                value_score: 85,
                price_norm: 0.9,
                bayesian_rating: 4.4,
                match_reasons: [],
              },
            ],
            rankingResult: null,
            sourceMode: "seed",
            cacheHit: true,
            llmCalls: 1,
            latencyMs: 5,
            requestId: "req-storage-1",
            degradedReason: null,
            status: "ok",
            updatedAtIso: "2026-06-01T12:21:00Z",
          },
        },
      }),
    );

    const restored = loadMarketSessions(Date.parse("2026-06-01T12:30:00Z"));
    expect(restored.EG.messages[0]?.telemetry?.cache_layer).toBe("l2");
    expect(restored.EG.messages[0]?.feedback).toBe("up");
    expect(restored.EG.messages[1]?.feedback).toBeUndefined();
    expect(restored.EG.activeComparison?.rankedOffers[0]?.offer.fetched_at).toBe(validTs);
    expect(restored.EG.activeComparison?.rankedOffers[1]?.offer.fetched_at).toBeUndefined();
  });

  it("enforces 24-hour TTL on localStorage market sessions, preserves Direct Search feedback, and clears all markets (F-87, F-89)", () => {
    const t0 = Date.parse("2026-12-22T12:00:00Z");
    const sessions = loadMarketSessions(t0);
    sessions.EG = {
      hasActiveSession: true,
      messages: [
        {
          id: "m-eg-ttl",
          role: "user",
          content: "سماعة أنكر",
          createdAtIso: "2026-12-22T12:00:00Z",
        },
      ],
      activeComparison: {
        mode: "search",
        queryLabel: "Anker",
        rankedOffers: [],
        rankingResult: null,
        sourceMode: "seed",
        cacheHit: false,
        llmCalls: 0,
        latencyMs: 10,
        requestId: "req-search-fb",
        degradedReason: null,
        status: "search_ok",
        updatedAtIso: "2026-12-22T12:00:00Z",
        feedback: "up",
      },
      savedAtMs: t0,
    };
    sessions.SA = {
      hasActiveSession: true,
      messages: [
        {
          id: "m-sa-ttl",
          role: "user",
          content: "قلاية هوائية",
          createdAtIso: "2026-12-22T18:00:00Z",
        },
      ],
      activeComparison: null,
      savedAtMs: t0 + 6 * 3_600_000,
    };
    saveMarketSessions(sessions, t0);

    // 23h59m later -> EG & SA both still valid, Direct Search feedback preserved
    const stillFresh = loadMarketSessions(t0 + MARKET_SESSION_TTL_MS - 60_000);
    expect(stillFresh.EG.hasActiveSession).toBe(true);
    expect(stillFresh.EG.messages).toHaveLength(1);
    expect(stillFresh.EG.activeComparison?.feedback).toBe("up");
    expect(stillFresh.SA.hasActiveSession).toBe(true);

    // 24h01m after EG save (18h01m after SA save) -> EG auto-pruned while SA survives!
    const afterEgExpiry = loadMarketSessions(t0 + MARKET_SESSION_TTL_MS + 60_000);
    expect(afterEgExpiry.EG.hasActiveSession).toBe(false);
    expect(afterEgExpiry.EG.messages).toEqual([]);
    expect(afterEgExpiry.EG.activeComparison).toBeNull();
    expect(afterEgExpiry.SA.hasActiveSession).toBe(true);
    expect(afterEgExpiry.SA.messages).toHaveLength(1);

    // Pruning also persisted back to localStorage
    const rawAfterPrune = JSON.parse(window.localStorage.getItem(MARKET_SESSIONS_STORAGE_KEY) ?? "{}");
    expect(rawAfterPrune.EG.hasActiveSession).toBe(false);

    // clearAllMarketSessions removes the storage key and resets all 3 markets
    const cleared = clearAllMarketSessions();
    expect(cleared.EG.hasActiveSession).toBe(false);
    expect(cleared.SA.hasActiveSession).toBe(false);
    expect(cleared.AE.hasActiveSession).toBe(false);
    expect(window.localStorage.getItem(MARKET_SESSIONS_STORAGE_KEY)).toBeNull();
  });
});
