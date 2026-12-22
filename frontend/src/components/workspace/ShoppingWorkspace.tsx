"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { useShopSession } from "@/context/ShopSessionContext";
import {
  ApiClientError,
  extractDegradedMode,
  searchOffers,
  sendFeedback,
  streamChatTurn,
} from "@/lib/api";
import {
  MAX_SEARCH_QUERY_LENGTH,
  type ActiveComparisonState,
  type ChatMessageItem,
  type ChatResponse,
  type CountryCode,
  type FeedbackRating,
  type RankedOffer,
  type RankingResult,
  type WorkspaceMode,
} from "@/lib/contracts";
import { validateBudgetInput } from "@/lib/format";

import { ChatThread } from "./ChatThread";
import { FeedbackButtons } from "./FeedbackButtons";
import { MessageComposer } from "./MessageComposer";
import { ModeToggle } from "./ModeToggle";
import { ProductComparisonGrid } from "./ProductComparisonGrid";
import { StarterPrompts } from "./StarterPrompts";
import { StatusBanner, type StatusBannerKind } from "./StatusBanner";
import { TelemetryStrip } from "./TelemetryStrip";

type ComposerErrorCode =
  | "query_required"
  | "query_too_long"
  | "query_unsafe_chars"
  | "budget_blocked";

type RetryDescriptor =
  | {
      kind: "chat";
      message: string;
      isCompare: boolean;
      targetCountry: CountryCode;
    }
  | {
      kind: "search";
      query: string;
      minRating: number | null;
      includeAccessories: boolean;
      targetCountry: CountryCode;
    };

interface WorkspaceErrorState {
  kind:
    | "degraded"
    | "rate_limit"
    | "daily_quota"
    | "session_expired"
    | "spend_cap"
    | "network_error"
    | "generic_error";
  retryAfterSeconds?: number | null;
  message?: string | null;
  retriable: boolean;
  retryDescriptor: RetryDescriptor;
}

interface StreamingTurnPreview {
  country: CountryCode;
  statusMessage: string;
  queryLabel?: string;
  offers?: RankedOffer[];
  rankingResult?: RankingResult | null;
  reply?: string;
}

function hasControlOrBidiChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code === undefined) {
      continue;
    }
    if (code < 0x20 || (code >= 0x7f && code <= 0x9f)) {
      return true;
    }
    if (
      (code >= 0x202a && code <= 0x202e) ||
      (code >= 0x2066 && code <= 0x2069) ||
      (code >= 0xe0000 && code <= 0xe007f)
    ) {
      return true;
    }
  }
  return false;
}

function createMessageId(prefix: string): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

/**
 * Unified dual-mode RTL-first shopping workspace pairing Conversational Assistant
 * (`/api/v1/chat`) and Zero-LLM Direct Search (`/api/v1/search`) with strictly grounded
 * Top-3 comparison cards, provenance telemetry, market isolation, and safe degradation.
 */
export function ShoppingWorkspace() {
  const {
    language,
    country,
    store,
    maxBudget,
    budgetError,
    activeMarketSession,
    sessionResetNonce,
    allMarketsResetNonce,
    appendMarketTurn,
    setActiveComparison,
    setMessageFeedback,
    setComparisonFeedback,
    requireBetaAccess,
    t,
  } = useShopSession();

  const [mode, setMode] = useState<WorkspaceMode>("chat");
  const [chatInput, setChatInput] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [minRating, setMinRating] = useState<number | null>(null);
  const [includeAccessories, setIncludeAccessories] = useState<boolean>(false);
  const [composerError, setComposerError] = useState<ComposerErrorCode | null>(null);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [streamingPreview, setStreamingPreview] = useState<StreamingTurnPreview | null>(null);
  const [activeError, setActiveError] = useState<WorkspaceErrorState | null>(null);
  const [pendingFeedbackByMessageId, setPendingFeedbackByMessageId] = useState<
    Record<string, boolean>
  >({});
  const [feedbackErrorByMessageId, setFeedbackErrorByMessageId] = useState<Record<string, string>>(
    {},
  );
  const [pendingSearchFeedback, setPendingSearchFeedback] = useState<boolean>(false);
  const [searchFeedbackError, setSearchFeedbackError] = useState<string | null>(null);
  const [turnBannerByCountry, setTurnBannerByCountry] = useState<
    Partial<
      Record<
        CountryCode,
        {
          kind: StatusBannerKind;
          detailMessage?: string | null;
          retryDescriptor?: RetryDescriptor;
        }
      >
    >
  >({});

  const countryRef = useRef<CountryCode>(country);
  const activeSessionRef = useRef(activeMarketSession);
  const requestEpochRef = useRef<number>(0);
  const inFlightRef = useRef<boolean>(false);
  const inFlightControllerRef = useRef<AbortController | null>(null);
  const pendingFeedbackIdsRef = useRef<Set<string>>(new Set());
  const feedbackControllersRef = useRef<Record<string, AbortController>>({});
  const searchFeedbackPendingRef = useRef<boolean>(false);
  const searchFeedbackControllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    countryRef.current = country;
  }, [country]);

  useEffect(() => {
    activeSessionRef.current = activeMarketSession;
  }, [activeMarketSession]);

  // Cancel and ignore in-flight responses on market switch, New Chat reset, or unmount.
  useEffect(() => {
    requestEpochRef.current += 1;
    inFlightRef.current = false;
    if (inFlightControllerRef.current) {
      inFlightControllerRef.current.abort();
      inFlightControllerRef.current = null;
    }
    setIsSubmitting(false);
    setStreamingPreview(null);
    setActiveError(null);
    setComposerError(null);
    for (const controller of Object.values(feedbackControllersRef.current)) {
      controller.abort();
    }
    feedbackControllersRef.current = {};
    pendingFeedbackIdsRef.current.clear();
    setPendingFeedbackByMessageId({});
    setFeedbackErrorByMessageId({});
    searchFeedbackControllerRef.current?.abort();
    searchFeedbackControllerRef.current = null;
    searchFeedbackPendingRef.current = false;
    setPendingSearchFeedback(false);
    setSearchFeedbackError(null);

    return () => {
      if (inFlightControllerRef.current) {
        inFlightControllerRef.current.abort();
        inFlightControllerRef.current = null;
      }
      for (const controller of Object.values(feedbackControllersRef.current)) {
        controller.abort();
      }
      feedbackControllersRef.current = {};
      searchFeedbackControllerRef.current?.abort();
      searchFeedbackControllerRef.current = null;
    };
  }, [country, sessionResetNonce]);

  // Clear per-market turn banner when the active market session is reset via New Chat.
  useEffect(() => {
    if (sessionResetNonce === 0) {
      return;
    }
    setTurnBannerByCountry((prev) => ({
      ...prev,
      [countryRef.current]: undefined,
    }));
  }, [sessionResetNonce]);

  // Clear turn banners across ALL markets on "Clear All Markets Data" (`F-87`).
  useEffect(() => {
    if (allMarketsResetNonce === 0) {
      return;
    }
    setTurnBannerByCountry({});
  }, [allMarketsResetNonce]);

  const resolvedComposerError = (() => {
    if (composerError === null) {
      return null;
    }
    if (composerError === "budget_blocked" && budgetError === null) {
      return null;
    }
    switch (composerError) {
      case "query_required":
        return t.workspace.composer.validationQueryRequired;
      case "query_too_long":
        return t.workspace.composer.validationQueryTooLong;
      case "query_unsafe_chars":
        return t.workspace.composer.validationQueryUnsafeChars;
      case "budget_blocked":
        return t.workspace.composer.validationBudgetBlocked;
    }
  })();

  const handleModeChange = useCallback((nextMode: WorkspaceMode) => {
    setMode(nextMode);
    setComposerError(null);
  }, []);

  const validateBudgetBeforeSubmit = useCallback((): {
    ok: boolean;
    normalized: string | null;
  } => {
    const check = validateBudgetInput(maxBudget);
    if (budgetError !== null || !check.valid) {
      setComposerError("budget_blocked");
      return { ok: false, normalized: null };
    }
    return { ok: true, normalized: check.normalized };
  }, [budgetError, maxBudget]);

  const mapChatResponseToTurn = useCallback(
    (
      response: ChatResponse,
      submittedText: string,
      targetCountry: CountryCode,
      isCompare: boolean,
    ) => {
      const nowIso = new Date().toISOString();
      const priorComparison = activeSessionRef.current.activeComparison;
      const isRefused = response.status === "refused";

      const userContent = isRefused ? t.workspace.banners.redactedUserMessage : submittedText;
      const userMessage: ChatMessageItem = {
        id: createMessageId("u"),
        role: "user",
        content: userContent,
        createdAtIso: nowIso,
      };

      const offerCount =
        response.status === "ok"
          ? (response.ranking_result?.ranked_offers.length ?? response.top_offers.length)
          : undefined;

      const assistantMessage: ChatMessageItem = {
        id: createMessageId("a"),
        role: "assistant",
        content: response.reply,
        createdAtIso: nowIso,
        status: response.status,
        action: response.action,
        requestId: response.request_id,
        telemetry: response.telemetry,
        ...(offerCount !== undefined ? { offerCount } : {}),
      };

      let comparisonToSave: ActiveComparisonState | null | undefined;
      const isSpendCapTurn =
        extractDegradedMode(response) === "spend_cap" ||
        response.telemetry.degraded_reason === "spend_cap_exceeded" ||
        response.telemetry.degraded_reason === "spend_ledger_unavailable";

      if (response.status === "ok") {
        if (response.action === "compare") {
          const nextOffers =
            response.top_offers.length > 0
              ? response.top_offers
              : (priorComparison?.rankedOffers ?? []);
          comparisonToSave = {
            mode: "chat",
            queryLabel:
              response.active_intent?.query ?? priorComparison?.queryLabel ?? submittedText,
            rankedOffers: nextOffers,
            rankingResult: response.ranking_result ?? priorComparison?.rankingResult ?? null,
            sourceMode: response.telemetry.catalog_source_mode,
            cacheHit: response.telemetry.catalog_cache_hit,
            llmCalls: response.telemetry.llm_calls,
            latencyMs: response.telemetry.latency_ms,
            requestId: response.request_id,
            degradedReason: response.telemetry.degraded_reason,
            status: response.status,
            updatedAtIso: nowIso,
          };
        } else {
          const nextOffers = response.ranking_result?.ranked_offers ?? response.top_offers;
          comparisonToSave = {
            mode: "chat",
            queryLabel: response.active_intent?.query ?? submittedText,
            rankedOffers: nextOffers,
            rankingResult: response.ranking_result,
            sourceMode: response.telemetry.catalog_source_mode,
            cacheHit: response.telemetry.catalog_cache_hit,
            llmCalls: response.telemetry.llm_calls,
            latencyMs: response.telemetry.latency_ms,
            requestId: response.request_id,
            degradedReason: response.telemetry.degraded_reason,
            status: response.status,
            updatedAtIso: nowIso,
          };
        }

        const hasDegradedReason =
          typeof response.telemetry.degraded_reason === "string" &&
          response.telemetry.degraded_reason.trim().length > 0;
        setTurnBannerByCountry((prev) => ({
          ...prev,
          [targetCountry]: isSpendCapTurn
            ? { kind: "spend_cap" }
            : hasDegradedReason
              ? { kind: "degraded_notice" }
              : undefined,
        }));
      } else if (response.status === "degraded") {
        comparisonToSave = null;
        setTurnBannerByCountry((prev) => ({
          ...prev,
          [targetCountry]: isSpendCapTurn
            ? {
                kind: "spend_cap",
                detailMessage: response.reply,
              }
            : {
                kind: "degraded",
                retryDescriptor: {
                  kind: "chat",
                  message: submittedText,
                  isCompare,
                  targetCountry,
                },
              },
        }));
      } else {
        // clarify, off_topic, refused: preserve prior valid ActiveComparisonState intact.
        comparisonToSave = undefined;
        setTurnBannerByCountry((prev) => ({
          ...prev,
          [targetCountry]: {
            kind: response.status,
          },
        }));
      }

      appendMarketTurn({
        country: targetCountry,
        hasActiveSession: true,
        userMessage,
        assistantMessage,
        ...(comparisonToSave !== undefined ? { comparison: comparisonToSave } : {}),
      });
    },
    [appendMarketTurn, t.workspace.banners.redactedUserMessage],
  );

  const mapApiError = useCallback((err: unknown, retryDescriptor: RetryDescriptor): WorkspaceErrorState => {
    if (err instanceof ApiClientError) {
      if (err.status === 401 || err.errorCode === "invalid_session_token") {
        return {
          kind: "session_expired",
          message: err.message,
          retriable: true,
          retryDescriptor,
        };
      }
      if (err.status === 429) {
        if (
          err.errorCode === "daily_session_quota_exceeded" ||
          err.errorCode === "daily_ip_quota_exceeded"
        ) {
          return {
            kind: "daily_quota",
            retryAfterSeconds: err.retryAfterSeconds,
            message: err.message,
            retriable: false,
            retryDescriptor,
          };
        }
        return {
          kind: "rate_limit",
          retryAfterSeconds: err.retryAfterSeconds,
          retriable: true,
          retryDescriptor,
        };
      }
      if (
        (err.status === 503 &&
          (err.errorCode === "spend_cap_cache_miss" || err.degradedMode === "spend_cap")) ||
        err.errorCode === "spend_cap_cache_miss"
      ) {
        return {
          kind: "spend_cap",
          message: err.message,
          retriable: false,
          retryDescriptor,
        };
      }
      // F-61: Direct Search 503 catalog_unavailable maps to degraded banner rather than network_error.
      if (err.status === 503 && err.errorCode === "catalog_unavailable") {
        return {
          kind: "degraded",
          message: err.message,
          retriable: true,
          retryDescriptor,
        };
      }
      if (err.status === 503 || err.status === 0 || err.errorCode === "backend_unreachable") {
        return {
          kind: "network_error",
          retriable: true,
          retryDescriptor,
        };
      }
      return {
        kind: "generic_error",
        message: err.message,
        retriable: err.retriable,
        retryDescriptor,
      };
    }

    return {
      kind: "network_error",
      retriable: true,
      retryDescriptor,
    };
  }, []);

  const executeChatTurn = useCallback(
    async (
      rawMessage: string,
      options: { clearComposer?: boolean; isCompare?: boolean } = {},
    ) => {
      if (inFlightRef.current) {
        return;
      }

      const trimmed = rawMessage.trim();
      if (!trimmed) {
        setComposerError("query_required");
        return;
      }

      const budgetCheck = validateBudgetBeforeSubmit();
      if (!budgetCheck.ok) {
        return;
      }

      const targetCountry = countryRef.current;
      const requestEpoch = requestEpochRef.current + 1;
      requestEpochRef.current = requestEpoch;

      const controller = new AbortController();
      inFlightControllerRef.current = controller;
      inFlightRef.current = true;
      setIsSubmitting(true);
      setStreamingPreview(null);
      setComposerError(null);
      setActiveError(null);

      try {
        const response = await streamChatTurn(
          {
            message: trimmed,
            country: targetCountry,
            store,
            ...(budgetCheck.normalized !== null ? { max_budget: budgetCheck.normalized } : {}),
            language,
          },
          {
            onEvent: (streamEvent) => {
              if (requestEpoch !== requestEpochRef.current || targetCountry !== countryRef.current) {
                return;
              }
              if (streamEvent.event === "intent") {
                setStreamingPreview({
                  country: targetCountry,
                  statusMessage: t.workspace.streamingProgressIntent,
                  ...(streamEvent.data.intent?.query
                    ? { queryLabel: streamEvent.data.intent.query }
                    : {}),
                });
              } else if (streamEvent.event === "offers") {
                const hasOfferPayload =
                  streamEvent.data.top_offers.length > 0 ||
                  streamEvent.data.ranking_result !== null;
                setStreamingPreview((prev) => ({
                  country: targetCountry,
                  statusMessage: t.workspace.streamingProgressOffers,
                  ...(prev?.queryLabel ? { queryLabel: prev.queryLabel } : {}),
                  ...(hasOfferPayload
                    ? {
                        offers: streamEvent.data.top_offers,
                        rankingResult: streamEvent.data.ranking_result,
                      }
                    : prev?.offers !== undefined
                      ? { offers: prev.offers, rankingResult: prev.rankingResult }
                      : {}),
                  ...(prev?.reply !== undefined ? { reply: prev.reply } : {}),
                }));
              } else if (streamEvent.event === "summary") {
                setStreamingPreview((prev) => ({
                  country: targetCountry,
                  statusMessage: prev?.statusMessage ?? t.workspace.streamingProgressOffers,
                  ...(prev?.queryLabel ? { queryLabel: prev.queryLabel } : {}),
                  ...(prev?.offers !== undefined
                    ? { offers: prev.offers, rankingResult: prev.rankingResult }
                    : {}),
                  reply: streamEvent.data.reply,
                }));
              }
            },
          },
          controller.signal,
        );

        if (requestEpoch !== requestEpochRef.current || targetCountry !== countryRef.current) {
          return;
        }

        setStreamingPreview(null);
        if (options.clearComposer || response.status === "refused") {
          setChatInput("");
        }

        mapChatResponseToTurn(response, trimmed, targetCountry, Boolean(options.isCompare));
      } catch (err) {
        if (requestEpoch !== requestEpochRef.current || targetCountry !== countryRef.current) {
          return;
        }
        setStreamingPreview(null);
        if (
          err instanceof ApiClientError &&
          (err.status === 401 || err.errorCode === "invalid_session_token")
        ) {
          appendMarketTurn({
            country: targetCountry,
            hasActiveSession: false,
          });
        }
        if (
          err instanceof ApiClientError &&
          err.status === 403 &&
          err.errorCode === "beta_invite_required"
        ) {
          requireBetaAccess();
        }
        setActiveError(
          mapApiError(err, {
            kind: "chat",
            message: trimmed,
            isCompare: Boolean(options.isCompare),
            targetCountry,
          }),
        );
      } finally {
        if (requestEpoch === requestEpochRef.current) {
          inFlightRef.current = false;
          inFlightControllerRef.current = null;
          setIsSubmitting(false);
          setStreamingPreview(null);
        }
      }
    },
    [
      appendMarketTurn,
      language,
      mapApiError,
      mapChatResponseToTurn,
      requireBetaAccess,
      store,
      t.workspace.streamingProgressIntent,
      t.workspace.streamingProgressOffers,
      validateBudgetBeforeSubmit,
    ],
  );

  const executeDirectSearch = useCallback(
    async (
      rawQuery: string,
      searchMinRating: number | null,
      searchIncludeAccessories: boolean,
    ) => {
      if (inFlightRef.current) {
        return;
      }

      if (hasControlOrBidiChars(rawQuery)) {
        setComposerError("query_unsafe_chars");
        return;
      }

      const trimmed = rawQuery.trim();
      if (!trimmed) {
        setComposerError("query_required");
        return;
      }
      if (rawQuery.length > MAX_SEARCH_QUERY_LENGTH || trimmed.length > MAX_SEARCH_QUERY_LENGTH) {
        setComposerError("query_too_long");
        return;
      }

      const budgetCheck = validateBudgetBeforeSubmit();
      if (!budgetCheck.ok) {
        return;
      }

      const targetCountry = countryRef.current;
      const requestEpoch = requestEpochRef.current + 1;
      requestEpochRef.current = requestEpoch;

      const controller = new AbortController();
      inFlightControllerRef.current = controller;
      inFlightRef.current = true;
      setIsSubmitting(true);
      setComposerError(null);
      setActiveError(null);

      try {
        const response = await searchOffers(
          {
            query: trimmed,
            country: targetCountry,
            store,
            ...(budgetCheck.normalized !== null ? { max_budget: budgetCheck.normalized } : {}),
            ...(searchMinRating !== null ? { min_rating: searchMinRating } : {}),
            include_accessories: searchIncludeAccessories,
            language,
          },
          controller.signal,
        );

        if (requestEpoch !== requestEpochRef.current || targetCountry !== countryRef.current) {
          return;
        }

        const nextComparison: ActiveComparisonState = {
          mode: "search",
          queryLabel: response.intent.query,
          rankedOffers: response.ranking_result.ranked_offers,
          rankingResult: response.ranking_result,
          sourceMode: response.source_mode,
          cacheHit: response.cache_hit,
          llmCalls: 0,
          latencyMs: response.latency_ms,
          requestId: response.request_id,
          degradedReason: null,
          status: "search_ok",
          updatedAtIso: new Date().toISOString(),
        };

        const searchSpendCap = extractDegradedMode(response) === "spend_cap";
        setTurnBannerByCountry((prev) => ({
          ...prev,
          [targetCountry]: searchSpendCap ? { kind: "spend_cap" } : undefined,
        }));
        setSearchFeedbackError(null);
        setActiveComparison(nextComparison, targetCountry);
      } catch (err) {
        if (requestEpoch !== requestEpochRef.current || targetCountry !== countryRef.current) {
          return;
        }
        if (
          err instanceof ApiClientError &&
          err.status === 403 &&
          err.errorCode === "beta_invite_required"
        ) {
          requireBetaAccess();
        }
        setActiveError(
          mapApiError(err, {
            kind: "search",
            query: rawQuery,
            minRating: searchMinRating,
            includeAccessories: searchIncludeAccessories,
            targetCountry,
          }),
        );
      } finally {
        if (requestEpoch === requestEpochRef.current) {
          inFlightRef.current = false;
          inFlightControllerRef.current = null;
          setIsSubmitting(false);
        }
      }
    },
    [language, mapApiError, requireBetaAccess, setActiveComparison, store, validateBudgetBeforeSubmit],
  );

  const handleRetryDescriptor = useCallback(
    (descriptor: RetryDescriptor) => {
      if (descriptor.targetCountry !== countryRef.current || inFlightRef.current) {
        return;
      }
      if (descriptor.kind === "chat") {
        void executeChatTurn(descriptor.message, {
          clearComposer: false,
          isCompare: descriptor.isCompare,
        });
      } else {
        void executeDirectSearch(
          descriptor.query,
          descriptor.minRating,
          descriptor.includeAccessories,
        );
      }
    },
    [executeChatTurn, executeDirectSearch],
  );

  const handleSubmitFeedback = useCallback(
    async (message: ChatMessageItem, rating: FeedbackRating) => {
      if (!message.requestId || pendingFeedbackIdsRef.current.has(message.id)) {
        return;
      }

      const targetCountry = country;
      const targetLanguage = language;
      const requestEpoch = requestEpochRef.current;
      const previousRating = message.feedback;
      const controller = new AbortController();

      pendingFeedbackIdsRef.current.add(message.id);
      feedbackControllersRef.current[message.id] = controller;
      setPendingFeedbackByMessageId((prev) => ({ ...prev, [message.id]: true }));
      setFeedbackErrorByMessageId((prev) => {
        if (!(message.id in prev)) {
          return prev;
        }
        const next = { ...prev };
        delete next[message.id];
        return next;
      });
      setMessageFeedback(message.id, rating, targetCountry);

      try {
        const response = await sendFeedback(
          {
            request_id: message.requestId,
            rating,
            country: targetCountry,
            language: targetLanguage,
          },
          controller.signal,
        );
        if (requestEpochRef.current === requestEpoch) {
          setMessageFeedback(message.id, response.rating, targetCountry);
        }
      } catch {
        setMessageFeedback(message.id, previousRating, targetCountry);
        if (requestEpochRef.current === requestEpoch && !controller.signal.aborted) {
          setFeedbackErrorByMessageId((prev) => ({
            ...prev,
            [message.id]: t.workspace.feedback.errorText,
          }));
        }
      } finally {
        pendingFeedbackIdsRef.current.delete(message.id);
        delete feedbackControllersRef.current[message.id];
        if (requestEpochRef.current === requestEpoch) {
          setPendingFeedbackByMessageId((prev) => {
            if (!(message.id in prev)) {
              return prev;
            }
            const next = { ...prev };
            delete next[message.id];
            return next;
          });
        }
      }
    },
    [country, language, setMessageFeedback, t.workspace.feedback.errorText],
  );

  const handleSubmitComparisonFeedback = useCallback(
    async (comparison: ActiveComparisonState, rating: FeedbackRating) => {
      if (!comparison.requestId || searchFeedbackPendingRef.current) {
        return;
      }

      const targetCountry = country;
      const targetLanguage = language;
      const requestEpoch = requestEpochRef.current;
      const previousRating = comparison.feedback;
      const controller = new AbortController();

      searchFeedbackPendingRef.current = true;
      searchFeedbackControllerRef.current = controller;
      setPendingSearchFeedback(true);
      setSearchFeedbackError(null);
      setComparisonFeedback(comparison.requestId, rating, targetCountry);

      try {
        const response = await sendFeedback(
          {
            request_id: comparison.requestId,
            rating,
            country: targetCountry,
            language: targetLanguage,
          },
          controller.signal,
        );
        if (requestEpochRef.current === requestEpoch) {
          setComparisonFeedback(comparison.requestId, response.rating, targetCountry);
        }
      } catch {
        setComparisonFeedback(comparison.requestId, previousRating, targetCountry);
        if (requestEpochRef.current === requestEpoch && !controller.signal.aborted) {
          setSearchFeedbackError(t.workspace.feedback.errorText);
        }
      } finally {
        searchFeedbackPendingRef.current = false;
        if (searchFeedbackControllerRef.current === controller) {
          searchFeedbackControllerRef.current = null;
        }
        if (requestEpochRef.current === requestEpoch) {
          setPendingSearchFeedback(false);
        }
      }
    },
    [country, language, setComparisonFeedback, t.workspace.feedback.errorText],
  );

  const activeComparison = activeMarketSession.activeComparison;
  const isStreamingForCountry = streamingPreview?.country === country;
  const previewOffers = isStreamingForCountry ? streamingPreview.offers : undefined;
  const activeOffers = previewOffers ?? activeComparison?.rankedOffers ?? [];
  const comparisonQueryLabel =
    isStreamingForCountry && streamingPreview.queryLabel
      ? streamingPreview.queryLabel
      : activeComparison?.queryLabel;
  const hasActiveComparisonPanel = activeComparison !== null || previewOffers !== undefined;
  const canCompareSaved = activeMarketSession.hasActiveSession && activeOffers.length >= 2;
  const activeTurnBanner = turnBannerByCountry[country];

  const showPartialBanner =
    !isStreamingForCountry &&
    activeComparison !== null &&
    activeOffers.length > 0 &&
    activeOffers.length < 3 &&
    activeComparison.rankingResult?.degraded_fewer_than_k === true;

  const showNoResultsBanner =
    !isStreamingForCountry && activeComparison !== null && activeOffers.length === 0;

  return (
    <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
      <section
        aria-label={t.workspace.modeToggleLabel}
        className="min-w-0 space-y-4 lg:col-span-5"
      >
        <ModeToggle mode={mode} onModeChange={handleModeChange} disabled={isSubmitting} t={t} />

        {activeComparison !== null && (
          <div className="lg:hidden">
            <a
              href="#comparison-panel"
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl border border-teal-700 bg-teal-50 px-3 py-2 text-xs font-semibold text-teal-900 transition-colors hover:bg-teal-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700"
            >
              <span>{t.workspace.mobileQuickJump.label}</span>
              {activeOffers.length > 0 && (
                <span className="rounded-full bg-teal-700 px-2 py-0.5 text-[11px] font-bold text-white">
                  {activeOffers.length}
                </span>
              )}
            </a>
          </div>
        )}

        {activeError ? (
          <StatusBanner
            kind={activeError.kind}
            t={t}
            retryAfterSeconds={activeError.retryAfterSeconds ?? null}
            detailMessage={activeError.message ?? null}
            onRetry={
              activeError.retriable
                ? () => handleRetryDescriptor(activeError.retryDescriptor)
                : undefined
            }
            isRetrying={isSubmitting}
          />
        ) : (
          activeTurnBanner && (
            <StatusBanner
              kind={activeTurnBanner.kind}
              t={t}
              detailMessage={activeTurnBanner.detailMessage ?? null}
              onRetry={
                activeTurnBanner.retryDescriptor
                  ? () => handleRetryDescriptor(activeTurnBanner.retryDescriptor!)
                  : undefined
              }
              isRetrying={isSubmitting}
            />
          )
        )}

        {mode === "chat" && (
          <>
            <StarterPrompts
              country={country}
              language={language}
              disabled={isSubmitting}
              onSelectPrompt={(queryText) => {
                void executeChatTurn(queryText, { clearComposer: false });
              }}
              t={t}
            />
            <ChatThread
              messages={activeMarketSession.messages}
              isLoading={isSubmitting}
              t={t}
              streamingStatusMessage={
                isStreamingForCountry ? streamingPreview.statusMessage : null
              }
              streamingReply={isStreamingForCountry ? (streamingPreview.reply ?? null) : null}
              pendingFeedbackByMessageId={pendingFeedbackByMessageId}
              feedbackErrorByMessageId={feedbackErrorByMessageId}
              onSubmitFeedback={(message, rating) => {
                void handleSubmitFeedback(message, rating);
              }}
            />
          </>
        )}

        <MessageComposer
          mode={mode}
          chatInput={chatInput}
          onChatInputChange={(val) => {
            setChatInput(val);
            if (composerError !== null && composerError !== "budget_blocked") {
              setComposerError(null);
            }
          }}
          searchQuery={searchQuery}
          onSearchQueryChange={(val) => {
            setSearchQuery(val);
            if (composerError !== null && composerError !== "budget_blocked") {
              setComposerError(null);
            }
          }}
          minRating={minRating}
          onMinRatingChange={setMinRating}
          includeAccessories={includeAccessories}
          onIncludeAccessoriesChange={setIncludeAccessories}
          isSubmitting={isSubmitting}
          canCompareSaved={canCompareSaved}
          validationError={resolvedComposerError}
          onSubmitChat={() => {
            void executeChatTurn(chatInput, { clearComposer: true });
          }}
          onSubmitSearch={() => {
            void executeDirectSearch(searchQuery, minRating, includeAccessories);
          }}
          onCompareSaved={() => {
            void executeChatTurn(t.workspace.composer.compareSavedDefaultQuery, {
              clearComposer: false,
              isCompare: true,
            });
          }}
          t={t}
        />
      </section>

      <section
        id="comparison-panel"
        aria-label={t.workspace.comparison.panelTitle}
        className="min-w-0 space-y-4 lg:sticky lg:top-4 lg:col-span-7"
      >
        {activeComparison && (
          <TelemetryStrip
            sourceMode={activeComparison.sourceMode}
            cacheHit={activeComparison.cacheHit}
            llmCalls={activeComparison.llmCalls}
            latencyMs={activeComparison.latencyMs}
            requestId={activeComparison.requestId}
            rankingResult={activeComparison.rankingResult}
            language={language}
            t={t}
          />
        )}

        {activeComparison?.mode === "search" && Boolean(activeComparison.requestId) && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-white px-3.5 py-2.5 shadow-xs">
            <span className="text-xs font-semibold text-slate-700">
              {t.workspace.feedback.searchGroupLabel}
            </span>
            <FeedbackButtons
              rating={activeComparison.feedback}
              isPending={pendingSearchFeedback}
              errorMessage={searchFeedbackError}
              groupLabel={t.workspace.feedback.searchGroupLabel}
              onSelect={(rating) => {
                void handleSubmitComparisonFeedback(activeComparison, rating);
              }}
              t={t}
            />
          </div>
        )}

        {showPartialBanner && <StatusBanner kind="partial" t={t} />}
        {showNoResultsBanner && <StatusBanner kind="no_results" t={t} />}

        <ProductComparisonGrid
          rankedOffers={activeOffers}
          language={language}
          t={t}
          queryLabel={comparisonQueryLabel}
          hasActiveComparison={hasActiveComparisonPanel}
        />
      </section>
    </div>
  );
}
