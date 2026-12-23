"""100% offline deterministic FakeLLMClient for tests and offline load-testing (F-60)."""

import inspect
import json
import re
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from commerce_ai.domain.models import LLMRequest, LLMResponse

FakeResponseItem = str | LLMResponse | Exception
FakeLLMHandler = Callable[
    [LLMRequest],
    str | LLMResponse | Awaitable[str | LLMResponse],
]

DEFAULT_MAX_REQUEST_HISTORY = 500

_DEFAULT_JSON_RESPONSE = (
    '{"action": "search", "query": "Anker earbuds", '
    '"country": "EG", "store": "both", "language": "en"}'
)
_DEFAULT_TEXT_RESPONSE = "Verified top marketplace offers ranked deterministically."

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF]")
_CLEAN_FILLER_RE = re.compile(
    r"(?:\b(?:find|search\s+for|show\s+me|buy|best|on\s+amazon(?:\.(?:eg|sa|ae))?|"
    r"on\s+noon|in\s+(?:egypt|saudi(?:\s+arabia)?|ksa|uae|dubai|abu\s+dhabi|cairo|riyadh))\b"
    r"|(?:عايز|عاوز|أبي|ابي|أبغى|ابغى|بغيت|ابحث\s+عن|رشح\s+لي|أفضل|افضل|"
    r"في\s+(?:مصر|القاهرة|القاهره|السعودية|السعوديه|الرياض|الإمارات|الامارات|دبي)|"
    r"من\s+(?:نون|أمازون|امازون)(?:\s+(?:مصر|السعودية|السعوديه|الإمارات|الامارات))?))",
    re.IGNORECASE,
)


def _infer_country(message: str, default_country: str) -> str:
    lowered = message.lower()
    if any(tok in lowered for tok in ("saudi", "ksa", "riyadh", "السعودية", "السعوديه", "الرياض")):
        return "SA"
    if any(
        tok in lowered
        for tok in ("uae", "dubai", "emirates", "الإمارات", "الامارات", "دبي", "أبوظبي")
    ):
        return "AE"
    if any(tok in lowered for tok in ("egypt", "cairo", "مصر", "القاهرة", "القاهره")):
        return "EG"
    return default_country if default_country in {"EG", "SA", "AE"} else "EG"


def _infer_store(message: str, store_override: Any) -> str:
    if isinstance(store_override, str) and store_override in {"noon", "amazon", "both"}:
        return store_override
    lowered = message.lower()
    has_noon = "noon" in lowered or "نون" in lowered
    has_amazon = "amazon" in lowered or "أمازون" in lowered or "امازون" in lowered
    if has_noon and not has_amazon:
        return "noon"
    if has_amazon and not has_noon:
        return "amazon"
    return "both"


def _build_query_aware_json(request: LLMRequest) -> str:
    """Derive deterministic multi-market intent JSON from structured Call #1 request payloads."""
    if not request.messages:
        return _DEFAULT_JSON_RESPONSE
    raw_content = request.messages[-1].content.strip()
    if not raw_content.startswith("{"):
        return _DEFAULT_JSON_RESPONSE
    try:
        parsed: Any = json.loads(raw_content)
    except ValueError:
        return _DEFAULT_JSON_RESPONSE
    if not isinstance(parsed, dict) or not isinstance(parsed.get("message"), str):
        return _DEFAULT_JSON_RESPONSE

    raw_message = parsed["message"].strip()
    if not raw_message:
        return _DEFAULT_JSON_RESPONSE

    default_country = str(parsed.get("default_country") or "EG").upper()
    country = _infer_country(raw_message, default_country)
    store = _infer_store(raw_message, parsed.get("store_override"))

    lang_hint = parsed.get("language_hint")
    if lang_hint in {"ar", "en"}:
        language = str(lang_hint)
    else:
        language = "ar" if _ARABIC_CHAR_RE.search(raw_message) else "en"

    cleaned_query = " ".join(_CLEAN_FILLER_RE.sub(" ", raw_message).split())
    if not cleaned_query:
        cleaned_query = "Anker earbuds"

    result: dict[str, Any] = {
        "action": "search",
        "scope": "shopping",
        "query": cleaned_query,
        "country": country,
        "store": store,
        "is_new_product": True,
        "language": language,
    }
    if parsed.get("max_budget_override") is not None:
        result["max_budget"] = parsed["max_budget_override"]
    return json.dumps(result, ensure_ascii=False)


class FakeLLMClient:
    """Deterministic offline LLMClient with bounded history and query-aware loadtest mode."""

    def __init__(
        self,
        responses: Sequence[FakeResponseItem] | None = None,
        *,
        handler: FakeLLMHandler | None = None,
        provider: str = "fake",
        model: str = "fake/deterministic",
        max_request_history: int | None = DEFAULT_MAX_REQUEST_HISTORY,
        query_aware: bool = True,
    ) -> None:
        self._queue: deque[FakeResponseItem] = deque(responses or ())
        self._handler = handler
        self._provider = provider
        self._model = model
        self._query_aware = query_aware
        self._call_count: int = 0
        maxlen = None if max_request_history is None else max(0, int(max_request_history))
        self._requests: deque[LLMRequest] = deque(maxlen=maxlen)

    @property
    def requests(self) -> list[LLMRequest]:
        """Return bounded recent request history as a list (oldest-evicted past maxlen)."""
        return list(self._requests)

    @property
    def request_history(self) -> deque[LLMRequest]:
        """Return underlying bounded deque storing recent requests."""
        return self._requests

    @property
    def call_count(self) -> int:
        """Return total number of complete() invocations recorded."""
        return self._call_count

    def _to_response(self, value: str | LLMResponse) -> LLMResponse:
        if isinstance(value, LLMResponse):
            return value
        return LLMResponse(
            content=value,
            provider=self._provider,
            model=self._model,
            input_tokens=16,
            output_tokens=max(1, len(value.split())),
            latency_ms=0.5,
            used_fallback_model=False,
        )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Record request in bounded history and return scripted, handler, or query-aware reply."""
        self._call_count += 1
        self._requests.append(request)

        if self._queue:
            item = self._queue.popleft()
            if isinstance(item, Exception):
                raise item
            return self._to_response(item)

        if self._handler is not None:
            produced = self._handler(request)
            if inspect.isawaitable(produced):
                produced = await produced
            return self._to_response(produced)

        if request.json_mode:
            default_content = (
                _build_query_aware_json(request) if self._query_aware else _DEFAULT_JSON_RESPONSE
            )
        else:
            default_content = _DEFAULT_TEXT_RESPONSE
        return self._to_response(default_content)

    async def aclose(self) -> None:
        """No-op async close matching live LLM client lifecycle hooks."""
        return None
