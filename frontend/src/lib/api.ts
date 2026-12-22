import {
  MAX_BUDGET_LIMIT,
  type BetaAccessStatus,
  type BetaAccessUnlockRequest,
  type ChatRequest,
  type ChatResponse,
  type ChatStreamEvent,
  type CountryCode,
  type ErrorResponse,
  type FeedbackRequest,
  type FeedbackResponse,
  type HealthResponse,
  type MarketsResponse,
  type SearchRequest,
  type SearchResponse,
  type StreamIntentEventData,
  type StreamOffersEventData,
  type StreamSummaryEventData,
} from "@/lib/contracts";
import { validateBudgetInput } from "@/lib/format";
import { consumeSseStream } from "@/lib/sse";

export interface ApiClientErrorParams {
  status: number;
  errorCode: string;
  message: string;
  retriable: boolean;
  requestId?: string;
  retryAfterSeconds?: number | null;
  degradedMode?: string | null;
  details?: Array<Record<string, unknown>> | null;
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly errorCode: string;
  readonly retriable: boolean;
  readonly requestId: string;
  readonly retryAfterSeconds: number | null;
  readonly degradedMode: string | null;
  readonly details: Array<Record<string, unknown>> | null;

  constructor(params: ApiClientErrorParams) {
    super(params.message);
    this.name = "ApiClientError";
    this.status = params.status;
    this.errorCode = params.errorCode;
    this.retriable = params.retriable;
    this.requestId = params.requestId ?? "";
    this.retryAfterSeconds = params.retryAfterSeconds ?? null;
    this.degradedMode = params.degradedMode ?? null;
    this.details = params.details ?? null;
    Object.setPrototypeOf(this, ApiClientError.prototype);
  }
}

export function extractDegradedMode(payload: unknown): string | null {
  if (typeof payload !== "object" || payload === null) {
    return null;
  }
  const value = (payload as { degradedMode?: unknown }).degradedMode;
  return typeof value === "string" && value.trim().length > 0 ? value.trim() : null;
}

export function resolveApiBaseUrl(): string {
  const raw = process.env.NEXT_PUBLIC_API_BASE_URL;
  if (!raw) {
    return "";
  }
  return raw.trim().replace(/\/+$/, "");
}

function parseRetryAfter(rawHeader: string | null): number | null {
  if (!rawHeader) {
    return null;
  }
  const trimmed = rawHeader.trim();
  if (/^\d+$/.test(trimmed)) {
    const parsed = Number.parseInt(trimmed, 10);
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
  }
  return null;
}

function isErrorResponsePayload(value: unknown): value is Partial<ErrorResponse> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const record = value as Record<string, unknown>;
  return typeof record.error_code === "string" || typeof record.code === "string";
}

function sanitizeOutgoingMaxBudget(
  maxBudget: string | number | null | undefined,
): string | number | null | undefined {
  if (maxBudget === undefined || maxBudget === null) {
    return maxBudget;
  }
  if (typeof maxBudget === "number") {
    if (!Number.isFinite(maxBudget) || maxBudget <= 0 || maxBudget > MAX_BUDGET_LIMIT) {
      throw new ApiClientError({
        status: 422,
        errorCode: "invalid_budget",
        message: "max_budget must be a finite number > 0 and <= 10000000.00.",
        retriable: false,
      });
    }
    return maxBudget;
  }

  const validation = validateBudgetInput(maxBudget);
  if (!validation.valid || validation.normalized === null) {
    throw new ApiClientError({
      status: 422,
      errorCode: "invalid_budget",
      message: "max_budget must be a valid positive decimal <= 10000000.00.",
      retriable: false,
    });
  }
  return validation.normalized;
}

async function requestJson<T>(url: string, init: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...(init.headers ?? {}),
      },
    });
  } catch {
    throw new ApiClientError({
      status: 0,
      errorCode: "network_error",
      message: "Unable to reach the service. Please check your connection and retry.",
      retriable: true,
    });
  }

  const headerRequestId = response.headers.get("x-request-id") ?? "";
  const retryAfterSeconds = parseRetryAfter(response.headers.get("retry-after"));
  const degradedMode = response.headers.get("x-degraded-mode")?.trim() || null;
  const rawBody = await response.text();

  let parsed: unknown = null;
  if (rawBody.length > 0) {
    try {
      parsed = JSON.parse(rawBody);
    } catch {
      parsed = null;
    }
  }

  if (!response.ok) {
    if (isErrorResponsePayload(parsed)) {
      throw new ApiClientError({
        status: response.status,
        errorCode: parsed.error_code ?? parsed.code ?? "http_error",
        message:
          typeof parsed.message === "string" && parsed.message.length > 0
            ? parsed.message
            : `Request failed with status ${response.status}.`,
        retriable:
          typeof parsed.retriable === "boolean"
            ? parsed.retriable
            : response.status === 429 || response.status >= 500,
        requestId:
          typeof parsed.request_id === "string" && parsed.request_id.length > 0
            ? parsed.request_id
            : headerRequestId,
        retryAfterSeconds,
        degradedMode,
        details: Array.isArray(parsed.details) ? parsed.details : null,
      });
    }

    throw new ApiClientError({
      status: response.status,
      errorCode: "http_error",
      message: `Request failed with HTTP status ${response.status}.`,
      retriable: response.status === 429 || response.status >= 500,
      requestId: headerRequestId,
      retryAfterSeconds,
      degradedMode,
      details: null,
    });
  }

  if (parsed === null) {
    throw new ApiClientError({
      status: response.status,
      errorCode: "invalid_json",
      message: "Received malformed JSON response from server.",
      retriable: false,
      requestId: headerRequestId,
      degradedMode,
    });
  }

  if (degradedMode && typeof parsed === "object" && parsed !== null) {
    Object.defineProperty(parsed, "degradedMode", {
      value: degradedMode,
      enumerable: false,
      configurable: true,
    });
  }

  return parsed as T;
}

export async function fetchMarkets(signal?: AbortSignal): Promise<MarketsResponse> {
  const base = resolveApiBaseUrl();
  return requestJson<MarketsResponse>(`${base}/api/v1/markets`, {
    method: "GET",
    cache: "no-store",
    signal,
  });
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const base = resolveApiBaseUrl();
  const healthUrl = base ? `${base}/health` : "/api/health";
  return requestJson<HealthResponse>(healthUrl, {
    method: "GET",
    cache: "no-store",
    signal,
  });
}

export function isChatStreamingEnabled(): boolean {
  return process.env.NEXT_PUBLIC_CHAT_STREAMING?.trim().toLowerCase() !== "false";
}

export interface StreamChatTurnHandlers {
  onEvent?: (event: ChatStreamEvent) => void;
}

const FALLBACK_UNSUPPORTED_STREAM_STATUSES = new Set([404, 405, 406, 501]);

function attachDegradedMode(target: unknown, degradedMode: string | null): void {
  if (degradedMode && typeof target === "object" && target !== null) {
    Object.defineProperty(target, "degradedMode", {
      value: degradedMode,
      enumerable: false,
      configurable: true,
    });
  }
}

function buildHttpApiError(
  status: number,
  parsed: unknown,
  headerRequestId: string,
  retryAfterSeconds: number | null,
  degradedMode: string | null,
): ApiClientError {
  if (isErrorResponsePayload(parsed)) {
    return new ApiClientError({
      status,
      errorCode: parsed.error_code ?? parsed.code ?? "http_error",
      message:
        typeof parsed.message === "string" && parsed.message.length > 0
          ? parsed.message
          : `Request failed with status ${status}.`,
      retriable:
        typeof parsed.retriable === "boolean"
          ? parsed.retriable
          : status === 429 || status >= 500,
      requestId:
        typeof parsed.request_id === "string" && parsed.request_id.length > 0
          ? parsed.request_id
          : headerRequestId,
      retryAfterSeconds,
      degradedMode,
      details: Array.isArray(parsed.details) ? parsed.details : null,
    });
  }

  return new ApiClientError({
    status,
    errorCode: "http_error",
    message: `Request failed with HTTP status ${status}.`,
    retriable: status === 429 || status >= 500,
    requestId: headerRequestId,
    retryAfterSeconds,
    degradedMode,
    details: null,
  });
}

function isSseContentType(rawContentType: string | null): boolean {
  if (!rawContentType) {
    return false;
  }
  const mediaType = rawContentType.split(";", 1)[0]?.trim().toLowerCase() ?? "";
  return mediaType === "text/event-stream";
}

export async function sendChatTurn(
  payload: ChatRequest,
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const sanitizedBudget = sanitizeOutgoingMaxBudget(payload.max_budget);
  const bodyPayload: ChatRequest = {
    ...payload,
    ...(sanitizedBudget !== undefined ? { max_budget: sanitizedBudget } : {}),
  };
  const base = resolveApiBaseUrl();
  return requestJson<ChatResponse>(`${base}/api/v1/chat`, {
    method: "POST",
    body: JSON.stringify(bodyPayload),
    signal,
  });
}

export async function streamChatTurn(
  payload: ChatRequest,
  handlers?: StreamChatTurnHandlers,
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const sanitizedBudget = sanitizeOutgoingMaxBudget(payload.max_budget);
  const bodyPayload: ChatRequest = {
    ...payload,
    ...(sanitizedBudget !== undefined ? { max_budget: sanitizedBudget } : {}),
  };

  if (!isChatStreamingEnabled()) {
    return sendChatTurn(bodyPayload, signal);
  }

  const base = resolveApiBaseUrl();
  let response: Response;
  try {
    response = await fetch(`${base}/api/v1/chat/stream`, {
      method: "POST",
      headers: {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(bodyPayload),
      signal,
    });
  } catch (err) {
    if (signal?.aborted || (err instanceof Error && err.name === "AbortError")) {
      throw err;
    }
    // F-55: never auto-re-submit non-idempotent POST /api/v1/chat on transport errors/timeouts.
    throw new ApiClientError({
      status: 0,
      errorCode: "network_error",
      message: "Unable to reach the service. Please check your connection and retry.",
      retriable: true,
    });
  }

  const headerRequestId = response.headers.get("x-request-id") ?? "";
  const retryAfterSeconds = parseRetryAfter(response.headers.get("retry-after"));
  const degradedMode = response.headers.get("x-degraded-mode")?.trim() || null;

  if (!response.ok) {
    if (FALLBACK_UNSUPPORTED_STREAM_STATUSES.has(response.status)) {
      await response.body?.cancel?.().catch(() => {});
      return sendChatTurn(bodyPayload, signal);
    }
    const rawBody = await response.text();
    let parsed: unknown = null;
    if (rawBody.length > 0) {
      try {
        parsed = JSON.parse(rawBody);
      } catch {
        parsed = null;
      }
    }
    throw buildHttpApiError(
      response.status,
      parsed,
      headerRequestId,
      retryAfterSeconds,
      degradedMode,
    );
  }

  if (!isSseContentType(response.headers.get("content-type")) || response.body === null) {
    await response.body?.cancel?.().catch(() => {});
    throw new ApiClientError({
      status: 502,
      errorCode: "stream_invalid_response",
      message: "Streaming response was invalid or unavailable. Please retry.",
      retriable: true,
      requestId: headerRequestId,
      degradedMode,
    });
  }

  let doneResponse: ChatResponse | null = null;
  let serverError: ErrorResponse | null = null;

  try {
    await consumeSseStream(
      response.body,
      (frame) => {
        let parsedData: unknown;
        try {
          parsedData = JSON.parse(frame.data);
        } catch {
          throw new Error("invalid_sse_json");
        }

        if (frame.event === "intent") {
          const evt: ChatStreamEvent = {
            event: "intent",
            data: parsedData as StreamIntentEventData,
          };
          handlers?.onEvent?.(evt);
        } else if (frame.event === "offers") {
          const evt: ChatStreamEvent = {
            event: "offers",
            data: parsedData as StreamOffersEventData,
          };
          handlers?.onEvent?.(evt);
        } else if (frame.event === "summary") {
          const evt: ChatStreamEvent = {
            event: "summary",
            data: parsedData as StreamSummaryEventData,
          };
          handlers?.onEvent?.(evt);
        } else if (frame.event === "done") {
          const finalized = parsedData as ChatResponse;
          attachDegradedMode(finalized, degradedMode);
          doneResponse = finalized;
          handlers?.onEvent?.({ event: "done", data: finalized });
        } else if (frame.event === "error") {
          const errPayload = parsedData as ErrorResponse;
          serverError = errPayload;
          handlers?.onEvent?.({ event: "error", data: errPayload });
        }
      },
      signal,
    );
  } catch (err) {
    if (signal?.aborted || (err instanceof Error && err.name === "AbortError")) {
      throw err;
    }
    // F-55: never double-submit REST fallback on stream disconnects (even at 0 events).
    throw new ApiClientError({
      status: 0,
      errorCode: "stream_interrupted",
      message: "Streaming response interrupted before completion. Please retry.",
      retriable: true,
      requestId: headerRequestId,
      degradedMode,
    });
  }

  if (serverError !== null) {
    const errPayload: ErrorResponse = serverError;
    throw new ApiClientError({
      status: 500,
      errorCode: errPayload.error_code || "internal_error",
      message: errPayload.message || "Streaming error occurred.",
      retriable: Boolean(errPayload.retriable),
      requestId: errPayload.request_id || headerRequestId,
      degradedMode,
      details: errPayload.details ?? null,
    });
  }

  if (doneResponse !== null) {
    return doneResponse;
  }

  throw new ApiClientError({
    status: 0,
    errorCode: "stream_interrupted",
    message: "Streaming response closed before completion. Please retry.",
    retriable: true,
    requestId: headerRequestId,
    degradedMode,
  });
}

export async function searchOffers(
  payload: SearchRequest,
  signal?: AbortSignal,
): Promise<SearchResponse> {
  const sanitizedBudget = sanitizeOutgoingMaxBudget(payload.max_budget);
  const bodyPayload: SearchRequest = {
    ...payload,
    ...(sanitizedBudget !== undefined ? { max_budget: sanitizedBudget } : {}),
  };
  const base = resolveApiBaseUrl();
  return requestJson<SearchResponse>(`${base}/api/v1/search`, {
    method: "POST",
    body: JSON.stringify(bodyPayload),
    signal,
  });
}

export async function resetMarketSession(
  country: CountryCode,
  signal?: AbortSignal,
): Promise<{ ok: boolean; country: CountryCode }> {
  const base = resolveApiBaseUrl();
  return requestJson<{ ok: boolean; country: CountryCode }>(`${base}/api/v1/session-reset`, {
    method: "POST",
    body: JSON.stringify({ country }),
    signal,
  });
}

export async function resetAllMarketSessions(
  signal?: AbortSignal,
): Promise<{ ok: boolean; all_markets: boolean; cleared_markets: CountryCode[] }> {
  const base = resolveApiBaseUrl();
  return requestJson<{ ok: boolean; all_markets: boolean; cleared_markets: CountryCode[] }>(
    `${base}/api/v1/session-reset`,
    {
      method: "POST",
      body: JSON.stringify({ all_markets: true }),
      signal,
    },
  );
}

export async function fetchBetaAccessStatus(signal?: AbortSignal): Promise<BetaAccessStatus> {
  return requestJson<BetaAccessStatus>("/api/beta-access", {
    method: "GET",
    cache: "no-store",
    signal,
  });
}

export async function unlockBetaAccess(
  payload: BetaAccessUnlockRequest,
  signal?: AbortSignal,
): Promise<BetaAccessStatus> {
  return requestJson<BetaAccessStatus>("/api/beta-access", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function sendFeedback(
  payload: FeedbackRequest,
  signal?: AbortSignal,
): Promise<FeedbackResponse> {
  const base = resolveApiBaseUrl();
  return requestJson<FeedbackResponse>(`${base}/api/v1/feedback`, {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}
