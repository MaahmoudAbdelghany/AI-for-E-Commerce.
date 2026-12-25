"""Offline unit tests for async httpx LLM clients, ModelRouter, FakeLLMClient, and factory."""

import ast
import json
import tomllib
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from commerce_ai.adapters.llm import (
    FakeLLMClient,
    GeminiLLMClient,
    ModelRouterLLMClient,
    OpenAICompatibleLLMClient,
    create_llm_client,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import LLMProviderError
from commerce_ai.domain.models import LLMCallUsage, LLMMessage, LLMRequest, LLMResponse
from commerce_ai.domain.ports import LLMClient
from commerce_ai.domain.pricing import calculate_llm_call_cost
from commerce_ai.domain.resilience import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    DeadlineBudget,
    bind_deadline_budget,
    reset_deadline_budget,
)


def _sample_request(*, json_mode: bool = True) -> LLMRequest:
    return LLMRequest(
        messages=(
            LLMMessage(role="system", content="Extract shopping intent JSON."),
            LLMMessage(role="user", content="سماعة أنكر في مصر"),
            LLMMessage(role="assistant", content='{"action":"clarify"}'),
            LLMMessage(role="user", content="تحت ٢٠٠٠ جنيه"),
        ),
        max_tokens=300,
        temperature=0.0,
        json_mode=json_mode,
        task_name="intent_extraction",
    )


async def test_gemini_client_request_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """T1.6 — GeminiLLMClient uses header-only auth, maps payload, and parses LLMResponse."""
    captured: list[httpx.Request] = []
    secret = "gem-secret-xyz-123"

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '{"action":"search","query":"Anker earbuds"}'}]
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 42,
                    "candidatesTokenCount": 15,
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = GeminiLLMClient(
            api_key=SecretStr(secret),
            model="gemini/gemini-2.5-flash",
            timeout_seconds=5.0,
            http_client=http_client,
        )
        assert isinstance(client, LLMClient)
        response = await client.complete(_sample_request(json_mode=True))
        response_text_mode = await client.complete(_sample_request(json_mode=False))

    assert len(captured) == 2
    req = captured[0]
    assert req.method == "POST"
    assert str(req.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    )
    assert "key=" not in str(req.url)
    assert secret not in str(req.url)
    assert req.headers["x-goog-api-key"] == secret

    body = json.loads(req.content.decode("utf-8"))
    assert body["systemInstruction"] == {"parts": [{"text": "Extract shopping intent JSON."}]}
    assert [item["role"] for item in body["contents"]] == ["user", "model", "user"]
    assert body["generationConfig"]["maxOutputTokens"] == 300
    assert body["generationConfig"]["temperature"] == 0.0
    assert body["generationConfig"]["responseMimeType"] == "application/json"

    body_text = json.loads(captured[1].content.decode("utf-8"))
    assert "responseMimeType" not in body_text["generationConfig"]
    assert response_text_mode.content == '{"action":"search","query":"Anker earbuds"}'

    assert response.provider == "gemini"
    assert response.model == "gemini-2.5-flash"
    assert response.content == '{"action":"search","query":"Anker earbuds"}'
    assert response.input_tokens == 42
    assert response.output_tokens == 15
    assert response.used_fallback_model is False

    # Owned AsyncClient lifecycle when http_client=None closes cleanly on aclose(),
    # while externally injected http_client stays open.
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as shared_http:
        borrowed = GeminiLLMClient(
            api_key=SecretStr(secret),
            model="gemini/gemini-2.5-flash",
            http_client=shared_http,
        )
        await borrowed.aclose()
        assert shared_http.is_closed is False

    real_async_client = httpx.AsyncClient
    created_clients: list[httpx.AsyncClient] = []

    def _mock_async_client(*args: object, **kwargs: object) -> httpx.AsyncClient:
        # Handle both Gemini and OpenAI-compatible payloads cleanly without network access.
        def _dispatch(req: httpx.Request) -> httpx.Response:
            if "chat/completions" in str(req.url):
                return httpx.Response(
                    200,
                    json={
                        "model": "llama-3.3-70b-versatile",
                        "choices": [{"message": {"content": '{"action":"search","query":"ok"}'}}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                    },
                )
            return handler(req)

        instance = real_async_client(transport=httpx.MockTransport(_dispatch))
        created_clients.append(instance)
        return instance

    monkeypatch.setattr(httpx, "AsyncClient", _mock_async_client)

    owned_gemini = GeminiLLMClient(
        api_key=SecretStr(secret),
        model="gemini/gemini-2.5-flash",
        http_client=None,
    )
    owned_openai = OpenAICompatibleLLMClient(
        api_key=SecretStr("groq-secret-owned"),
        model="groq/llama-3.3-70b-versatile",
        http_client=None,
    )
    await owned_gemini.complete(_sample_request(json_mode=True))
    await owned_openai.complete(_sample_request(json_mode=True))
    assert len(created_clients) == 2
    assert all(client.is_closed is False for client in created_clients)

    await owned_gemini.aclose()
    await owned_openai.aclose()
    assert all(client.is_closed is True for client in created_clients)
    assert owned_gemini._client is None
    assert owned_openai._client is None


async def test_openai_compatible_client_request_and_response() -> None:
    """T1.7 — OpenAICompatibleLLMClient routes Groq, OpenAI, and custom base URLs."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "model": "returned-model-id",
                "choices": [{"message": {"content": '{"action":"search","query":"laptop"}'}}],
                "usage": {"prompt_tokens": 31, "completion_tokens": 12},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        groq = OpenAICompatibleLLMClient(
            api_key=SecretStr("groq-secret-1"),
            model="groq/llama-3.3-70b-versatile",
            http_client=http_client,
        )
        openai = OpenAICompatibleLLMClient(
            api_key=SecretStr("openai-secret-2"),
            model="openai/gpt-4o-mini",
            http_client=http_client,
        )
        custom = OpenAICompatibleLLMClient(
            api_key=SecretStr("local-token"),
            model="meta-llama/Llama-3.3-70B-Instruct",
            provider="vllm",
            base_url="http://localhost:8080/v1/",
            http_client=http_client,
        )

        res_groq = await groq.complete(_sample_request(json_mode=True))
        res_openai = await openai.complete(_sample_request(json_mode=True))
        res_custom = await custom.complete(_sample_request(json_mode=False))

    assert len(captured) == 3
    assert str(captured[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert captured[0].headers["authorization"] == "Bearer groq-secret-1"
    groq_payload = json.loads(captured[0].content.decode("utf-8"))
    assert groq_payload["model"] == "llama-3.3-70b-versatile"
    assert groq_payload["response_format"] == {"type": "json_object"}

    assert str(captured[1].url) == "https://api.openai.com/v1/chat/completions"
    assert captured[1].headers["authorization"] == "Bearer openai-secret-2"
    openai_payload = json.loads(captured[1].content.decode("utf-8"))
    assert openai_payload["model"] == "gpt-4o-mini"

    assert str(captured[2].url) == "http://localhost:8080/v1/chat/completions"
    custom_payload = json.loads(captured[2].content.decode("utf-8"))
    assert custom_payload["model"] == "meta-llama/Llama-3.3-70B-Instruct"
    assert "response_format" not in custom_payload

    assert res_groq.provider == "groq"
    assert res_openai.provider == "openai"
    assert res_custom.provider == "vllm"
    assert res_groq.input_tokens == 31
    assert res_groq.output_tokens == 12


async def test_model_router_primary_and_single_failover() -> None:
    """T1.8 — ModelRouterLLMClient skips fallback on success and fails over once on error."""
    primary_ok = FakeLLMClient(responses=['{"action":"search"}'], provider="gemini", model="g1")
    fallback_unused = FakeLLMClient(responses=['{"action":"clarify"}'], provider="groq", model="f1")
    router_ok = ModelRouterLLMClient(primary=primary_ok, fallback=fallback_unused)

    req = _sample_request()
    resp_ok = await router_ok.complete(req)
    assert resp_ok.content == '{"action":"search"}'
    assert resp_ok.used_fallback_model is False
    assert primary_ok.call_count == 1
    assert fallback_unused.call_count == 0

    primary_err = FakeLLMClient(
        responses=[LLMProviderError(provider="gemini", retriable=True, reason="429")],
        provider="gemini",
        model="g1",
    )
    fallback_used = FakeLLMClient(
        responses=['{"action":"search","query":"fallback"}'],
        provider="groq",
        model="llama-3.3-70b-versatile",
    )
    router_failover = ModelRouterLLMClient(primary=primary_err, fallback=fallback_used)

    resp_fb = await router_failover.complete(req)
    assert resp_fb.content == '{"action":"search","query":"fallback"}'
    assert resp_fb.provider == "groq"
    assert resp_fb.used_fallback_model is True
    assert primary_err.call_count == 1
    assert fallback_used.call_count == 1
    await router_failover.aclose()

    # ModelRouterLLMClient.aclose() closes fallback even if primary.aclose() raises.
    fallback_close_calls = 0

    class _ClosableFake(FakeLLMClient):
        def __init__(self, *, fail_close: bool) -> None:
            super().__init__(responses=['{"action":"clarify"}'], provider="p", model="m")
            self.fail_close = fail_close

        async def aclose(self) -> None:
            nonlocal fallback_close_calls
            if self.fail_close:
                raise RuntimeError("primary close failure")
            fallback_close_calls += 1

    resilient_router = ModelRouterLLMClient(
        primary=_ClosableFake(fail_close=True),
        fallback=_ClosableFake(fail_close=False),
    )
    with pytest.raises(RuntimeError, match="primary close failure"):
        await resilient_router.aclose()
    assert fallback_close_calls == 1


async def test_fake_llm_client_records_requests() -> None:
    """T1.9 — FakeLLMClient supports queues, handlers, defaults, and request inspection."""
    custom_resp = LLMResponse(
        content="custom-object",
        provider="fake-custom",
        model="fake-2",
        input_tokens=5,
        output_tokens=2,
    )
    fake = FakeLLMClient(
        responses=[
            '{"action":"search"}',
            custom_resp,
            LLMProviderError(provider="fake", retriable=True, reason="simulated"),
        ],
        handler=lambda req: f"handled:{req.task_name}",
    )

    req1 = _sample_request(json_mode=True)
    req2 = _sample_request(json_mode=False)
    r1 = await fake.complete(req1)
    r2 = await fake.complete(req2)
    assert r1.content == '{"action":"search"}'
    assert r2 == custom_resp

    with pytest.raises(LLMProviderError):
        await fake.complete(req1)

    r4 = await fake.complete(req2)
    assert r4.content == "handled:intent_extraction"
    assert fake.call_count == 4
    assert fake.requests == [req1, req2, req1, req2]

    default_fake = FakeLLMClient()
    d_json = await default_fake.complete(_sample_request(json_mode=True))
    d_text = await default_fake.complete(_sample_request(json_mode=False))
    assert json.loads(d_json.content)["action"] == "search"
    assert len(d_text.content) > 0
    await default_fake.aclose()


def test_create_llm_client_modes() -> None:
    """T1.10 — create_llm_client honors fake, auto, and live configuration modes."""
    fake_client = create_llm_client(
        AppSettings(_env_file=None, llm_mode="fake", gemini_api_key=SecretStr("unused"))
    )
    assert isinstance(fake_client, FakeLLMClient)

    auto_no_keys = create_llm_client(AppSettings(_env_file=None, llm_mode="auto"))
    assert auto_no_keys is None

    auto_both = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="auto",
            gemini_api_key=SecretStr("gem-key"),
            groq_api_key=SecretStr("groq-key"),
        )
    )
    assert isinstance(auto_both, ModelRouterLLMClient)
    assert isinstance(auto_both.primary, OpenAICompatibleLLMClient)
    assert isinstance(auto_both.fallback, GeminiLLMClient)

    auto_fallback_only = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="auto",
            gemini_api_key=SecretStr("gem-only-key"),
        )
    )
    assert isinstance(auto_fallback_only, ModelRouterLLMClient)
    assert isinstance(auto_fallback_only.primary, GeminiLLMClient)
    assert auto_fallback_only.fallback is None

    live_client = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="live",
            openai_api_key=SecretStr("oa-key"),
            llm_primary_model="openai/gpt-4o-mini",
            llm_fallback_model=None,
        )
    )
    assert isinstance(live_client, ModelRouterLLMClient)
    assert isinstance(live_client.primary, OpenAICompatibleLLMClient)
    assert live_client.fallback is None


async def test_llm_clients_error_classification_and_secret_redaction() -> None:
    """T3.5 — LLM HTTP/transport/payload errors map to LLMProviderError with redacted secrets."""
    gem_secret = "gem-super-secret-token"
    groq_secret = "groq-super-secret-token"

    scenarios: list[tuple[object, bool]] = [
        (httpx.ReadTimeout(f"timeout with {gem_secret}"), True),
        (httpx.ConnectError(f"connect failed with {gem_secret}"), True),
        (httpx.Response(429, text=f"rate limit {gem_secret}"), True),
        (httpx.Response(503, text="service unavailable"), True),
        (httpx.Response(401, text=f"invalid key {gem_secret}"), False),
        (httpx.Response(400, text="bad request"), False),
        (httpx.Response(200, text="not-json"), False),
        (httpx.Response(200, json={"unexpected": "shape"}), False),
        (
            httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "   "}]}}]}),
            False,
        ),
    ]

    for outcome, expected_retriable in scenarios:

        def gem_handler(request: httpx.Request, out: object = outcome) -> httpx.Response:
            if isinstance(out, Exception):
                raise out
            assert isinstance(out, httpx.Response)
            return out

        async with httpx.AsyncClient(transport=httpx.MockTransport(gem_handler)) as hc:
            client = GeminiLLMClient(api_key=SecretStr(gem_secret), http_client=hc)
            with pytest.raises(LLMProviderError) as exc_info:
                await client.complete(_sample_request())
            assert exc_info.value.provider == "gemini"
            assert exc_info.value.retriable is expected_retriable
            assert gem_secret not in str(exc_info.value)

    oai_scenarios: list[tuple[object, bool]] = [
        (httpx.ReadTimeout(f"timeout with {groq_secret}"), True),
        (httpx.ConnectError(f"connect failed with {groq_secret}"), True),
        (httpx.Response(429, text="rate limit"), True),
        (httpx.Response(502, text="bad gateway"), True),
        (httpx.Response(403, text=f"forbidden {groq_secret}"), False),
        (httpx.Response(200, text="{bad-json"), False),
        (httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}), False),
    ]

    for outcome, expected_retriable in oai_scenarios:

        def oai_handler(request: httpx.Request, out: object = outcome) -> httpx.Response:
            if isinstance(out, Exception):
                raise out
            assert isinstance(out, httpx.Response)
            return out

        async with httpx.AsyncClient(transport=httpx.MockTransport(oai_handler)) as hc:
            client = OpenAICompatibleLLMClient(
                api_key=SecretStr(groq_secret),
                model="groq/llama-3.3-70b-versatile",
                http_client=hc,
            )
            with pytest.raises(LLMProviderError) as exc_info:
                await client.complete(_sample_request())
            assert exc_info.value.provider == "groq"
            assert exc_info.value.retriable is expected_retriable
            assert groq_secret not in str(exc_info.value)


async def test_model_router_exhaustion_raises_provider_error() -> None:
    """T3.6 — ModelRouterLLMClient propagates LLMProviderError when fallback missing or fails."""
    primary_fail = FakeLLMClient(
        responses=[LLMProviderError(provider="gemini", retriable=True, reason="primary down")]
    )
    no_fb_router = ModelRouterLLMClient(primary=primary_fail, fallback=None)
    with pytest.raises(LLMProviderError, match="primary down"):
        await no_fb_router.complete(_sample_request())

    primary_fail_2 = FakeLLMClient(
        responses=[LLMProviderError(provider="gemini", retriable=True, reason="primary down")]
    )
    fallback_fail = FakeLLMClient(
        responses=[LLMProviderError(provider="groq", retriable=False, reason="fallback down")]
    )
    exhausted_router = ModelRouterLLMClient(primary=primary_fail_2, fallback=fallback_fail)
    with pytest.raises(LLMProviderError, match="fallback down"):
        await exhausted_router.complete(_sample_request())
    assert primary_fail_2.call_count == 1
    assert fallback_fail.call_count == 1


def test_create_llm_client_live_missing_key_raises() -> None:
    """T3.7 — create_llm_client rejects missing keys or unsupported providers in live mode."""
    with pytest.raises(LLMProviderError) as missing_exc:
        create_llm_client(AppSettings(_env_file=None, llm_mode="live"))
    assert missing_exc.value.provider == "llm"
    assert missing_exc.value.retriable is False

    with pytest.raises(LLMProviderError) as bad_provider_exc:
        create_llm_client(
            AppSettings(
                _env_file=None,
                llm_mode="live",
                llm_primary_model="anthropic/claude-3-5-haiku",
                llm_fallback_model=None,
            )
        )
    assert bad_provider_exc.value.provider == "llm"
    assert bad_provider_exc.value.retriable is False

    with pytest.raises(LLMProviderError) as bad_format_exc:
        create_llm_client(
            AppSettings(
                _env_file=None,
                llm_mode="live",
                llm_primary_model="gemini-2.5-flash",
                llm_fallback_model=None,
            )
        )
    assert bad_format_exc.value.provider == "llm"
    assert bad_format_exc.value.retriable is False


def test_live_smoke_marker_registered_and_deselected(
    request: pytest.FixtureRequest,
) -> None:
    """T1.14 — Live smoke test is marked @pytest.mark.live and deselected by default."""
    backend_root = Path(__file__).resolve().parents[2]
    smoke_path = backend_root / "tests" / "integration" / "test_live_llm_smoke.py"
    assert smoke_path.is_file()

    tree = ast.parse(smoke_path.read_text(encoding="utf-8"))
    live_decorated = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(dec, ast.Attribute)
            and dec.attr == "live"
            and isinstance(dec.value, ast.Attribute)
            and dec.value.attr == "mark"
            for dec in node.decorator_list
        )
    ]
    assert "test_live_llm_intent_extraction_smoke" in live_decorated

    pyproject_data = tomllib.loads((backend_root / "pyproject.toml").read_text(encoding="utf-8"))
    ini_opts = pyproject_data["tool"]["pytest"]["ini_options"]
    assert ini_opts["addopts"] == ["-m", "not live"]
    assert any(str(marker).startswith("live:") for marker in ini_opts["markers"])

    registered_markers = "\n".join(str(marker) for marker in request.config.getini("markers"))
    assert "live:" in registered_markers
    assert request.config.option.markexpr == "not live"


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_llm_zero_retries_circuit_breaker_and_deadline_failover() -> None:
    """T1.7 & T3.3 — 0 LLM retries, breaker open skips HTTP, failover obeys remaining budget."""
    clock = _FakeClock()
    gem_calls: list[httpx.Request] = []
    groq_calls: list[httpx.Request] = []

    def gem_503(request: httpx.Request) -> httpx.Response:
        gem_calls.append(request)
        clock.advance(2.4)
        return httpx.Response(503, json={"error": "unavailable"})

    def groq_ok(request: httpx.Request) -> httpx.Response:
        groq_calls.append(request)
        return httpx.Response(
            200,
            json={
                "model": "llama-3.3-70b-versatile",
                "choices": [{"message": {"content": '{"action":"search","query":"ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    gem_breaker = CircuitBreaker("gemini", consecutive_failures=2, open_seconds=30.0, clock=clock)
    groq_breaker = CircuitBreaker("groq", consecutive_failures=2, open_seconds=30.0, clock=clock)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(gem_503)) as gem_http,
        httpx.AsyncClient(transport=httpx.MockTransport(groq_ok)) as groq_http,
    ):
        gemini = GeminiLLMClient(
            api_key=SecretStr("gem-key"),
            timeout_seconds=1.2,
            http_client=gem_http,
            circuit_breaker=gem_breaker,
        )
        groq = OpenAICompatibleLLMClient(
            api_key=SecretStr("groq-key"),
            model="groq/llama-3.3-70b-versatile",
            timeout_seconds=1.2,
            http_client=groq_http,
            circuit_breaker=groq_breaker,
        )
        router = ModelRouterLLMClient(
            primary=gemini,
            fallback=groq,
            fallback_timeout_seconds=0.8,
        )

        # Call 1: Gemini takes 2.4s & fails 503 (0 retries -> 1 HTTP call);
        # remaining budget is 0.6s (< 0.8s cap), so Groq receives timeout=0.6s.
        budget = DeadlineBudget(3.0, clock=clock)
        token = bind_deadline_budget(budget)
        try:
            resp = await router.complete(_sample_request())
        finally:
            reset_deadline_budget(token)

        assert resp.used_fallback_model is True
        assert len(gem_calls) == 1
        assert len(groq_calls) == 1
        assert groq_calls[0].extensions["timeout"]["read"] == pytest.approx(0.6)

        # Call 2: Primary fails (trips gem_breaker to open after 2 consecutive failures),
        # and remaining budget drops below 0.05s so fallback is skipped immediately (T3.3).
        clock_exhaust = _FakeClock()

        def gem_slow_fail(request: httpx.Request) -> httpx.Response:
            gem_calls.append(request)
            clock_exhaust.advance(2.98)
            return httpx.Response(500, json={"error": "boom"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(gem_slow_fail)) as slow_hc:
            gemini_slow = GeminiLLMClient(
                api_key=SecretStr("gem-key"),
                timeout_seconds=1.2,
                http_client=slow_hc,
                circuit_breaker=gem_breaker,
            )
            router_exhaust = ModelRouterLLMClient(
                primary=gemini_slow,
                fallback=groq,
                fallback_timeout_seconds=0.8,
            )
            budget2 = DeadlineBudget(3.0, clock=clock_exhaust)
            tok2 = bind_deadline_budget(budget2)
            try:
                with pytest.raises(LLMProviderError) as exc_info:
                    await router_exhaust.complete(_sample_request())
                assert exc_info.value.provider == "gemini"
            finally:
                reset_deadline_budget(tok2)

        assert len(gem_calls) == 2
        assert len(groq_calls) == 1  # fallback skipped on exhausted budget
        assert gem_breaker.snapshot() == "open"

        # Call 3: With gem_breaker open, Gemini executes 0 HTTP requests and fails over to Groq
        resp3 = await router.complete(_sample_request())
        assert resp3.used_fallback_model is True
        assert len(gem_calls) == 2  # still 2 — 0 HTTP calls when breaker is open
        assert len(groq_calls) == 2

    # Factory wires container CircuitBreakerRegistry cleanly
    registry = CircuitBreakerRegistry.from_settings(AppSettings(_env_file=None))
    routed = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="auto",
            gemini_api_key=SecretStr("gem-k"),
            groq_api_key=SecretStr("groq-k"),
        ),
        circuit_breakers=registry,
    )
    assert isinstance(routed, ModelRouterLLMClient)
    assert isinstance(routed.primary, OpenAICompatibleLLMClient)
    assert isinstance(routed.fallback, GeminiLLMClient)
    assert routed.primary._circuit_breaker is registry.get("groq")
    assert routed.fallback._circuit_breaker is registry.get("gemini")


async def test_cached_input_tokens_parsed_clamped_and_preserved_on_fallback() -> None:
    """T1.11 — Gemini/OpenAI parse and clamp cached_input_tokens; router fallback preserves it."""

    def gem_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        tag = body["contents"][0]["parts"][0]["text"]
        if "missing" in tag:
            usage = {"promptTokenCount": 500, "candidatesTokenCount": 40}
        elif "over" in tag:
            usage = {
                "promptTokenCount": 200,
                "cachedContentTokenCount": 999,
                "candidatesTokenCount": 20,
            }
        else:
            usage = {
                "promptTokenCount": 500,
                "cachedContentTokenCount": 320,
                "candidatesTokenCount": 45,
            }
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                "usageMetadata": usage,
            },
        )

    def openai_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        tag = body["messages"][-1]["content"]
        if "missing" in tag:
            usage = {"prompt_tokens": 300, "completion_tokens": 30}
        elif "over" in tag:
            usage = {
                "prompt_tokens": 150,
                "prompt_tokens_details": {"cached_tokens": 400},
                "completion_tokens": 20,
            }
        else:
            usage = {
                "prompt_tokens": 300,
                "prompt_tokens_details": {"cached_tokens": 180},
                "completion_tokens": 25,
            }
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": "ok"}}],
                "usage": usage,
            },
        )

    def _req(marker: str) -> LLMRequest:
        return LLMRequest(
            messages=(
                LLMMessage(role="system", content="sys"),
                LLMMessage(role="user", content=marker),
            ),
            max_tokens=100,
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(gem_handler)) as gem_hc,
        httpx.AsyncClient(transport=httpx.MockTransport(openai_handler)) as oai_hc,
    ):
        gem = GeminiLLMClient(api_key=SecretStr("gem-k"), http_client=gem_hc)
        oai = OpenAICompatibleLLMClient(
            api_key=SecretStr("oai-k"),
            model="gpt-4o-mini",
            provider="openai",
            base_url="https://api.openai.com/v1",
            http_client=oai_hc,
        )

        assert (await gem.complete(_req("hit"))).cached_input_tokens == 320
        assert (await gem.complete(_req("missing"))).cached_input_tokens == 0
        assert (await gem.complete(_req("over"))).cached_input_tokens == 200

        assert (await oai.complete(_req("hit"))).cached_input_tokens == 180
        assert (await oai.complete(_req("missing"))).cached_input_tokens == 0
        assert (await oai.complete(_req("over"))).cached_input_tokens == 150

    class _FailingPrimary:
        async def complete(self, request: LLMRequest) -> LLMResponse:
            raise LLMProviderError(provider="gemini", retriable=True, reason="503")

    class _CachedFallback:
        async def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(
                content="fallback ok",
                provider="openai",
                model="gpt-4o-mini",
                input_tokens=400,
                cached_input_tokens=250,
                output_tokens=30,
            )

    router = ModelRouterLLMClient(primary=_FailingPrimary(), fallback=_CachedFallback())
    routed = await router.complete(_req("fallback"))
    assert routed.used_fallback_model is True
    assert routed.cached_input_tokens == 250


async def test_gemini_model_aware_thinking_config_and_thought_filtering() -> None:
    """F-08, F-35 — thinkingBudget=0 for 2.5-flash*, thought parts stripped, thoughts billed."""
    captured_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Internal reasoning summary...", "thought": True},
                                {"text": '{"action":"search","query":"Anker earbuds"}'},
                            ]
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 400,
                    "candidatesTokenCount": 50,
                    "thoughtsTokenCount": 150,
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        for model_name in (
            "gemini/gemini-2.5-flash",
            "gemini/gemini-2.5-flash-lite",
            "gemini/gemini-2.5-pro",
            "gemini/gemini-2.5-pro-preview-06-05",
            "gemini/gemini-3-flash",
        ):
            client = GeminiLLMClient(
                api_key=SecretStr("gem-k"),
                model=model_name,
                http_client=hc,
            )
            resp = await client.complete(_sample_request(json_mode=True))
            # Thought parts never leak into JSON content.
            assert json.loads(resp.content) == {"action": "search", "query": "Anker earbuds"}
            # output_tokens = candidatesTokenCount (50) + thoughtsTokenCount (150) = 200.
            assert resp.input_tokens == 400
            assert resp.output_tokens == 200
            assert resp.reasoning_tokens == 150

    # Only 2.5-flash variants send thinkingConfig.thinkingBudget=0.
    assert captured_bodies[0]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}  # type: ignore[index]
    assert captured_bodies[1]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}  # type: ignore[index]
    assert "thinkingConfig" not in captured_bodies[2]["generationConfig"]  # type: ignore[operator]
    assert "thinkingConfig" not in captured_bodies[3]["generationConfig"]  # type: ignore[operator]
    assert "thinkingConfig" not in captured_bodies[4]["generationConfig"]  # type: ignore[operator]

    # Verify pricing bills 200 output tokens (NOT 200 + 150 = 350).
    usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini-2.5-flash",
        input_tokens=400,
        output_tokens=200,
        reasoning_tokens=150,
    )
    in_cost, out_cost, total_cost, is_fb = calculate_llm_call_cost(usage)
    assert in_cost == Decimal("0.00012")
    assert out_cost == Decimal("0.0005")
    assert total_cost == Decimal("0.00062")
    assert is_fb is False


async def test_gemini_http_200_empty_and_thought_only_errors_carry_usage() -> None:
    """F-08 — Billed HTTP 200 empty/MAX_TOKENS/thought-only Gemini responses attach usage."""
    error_payloads: list[dict[str, object]] = [
        {
            "candidates": [{"finishReason": "MAX_TOKENS", "content": {"role": "model"}}],
            "usageMetadata": {
                "promptTokenCount": 320,
                "candidatesTokenCount": 0,
                "thoughtsTokenCount": 350,
            },
        },
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "Only thought text", "thought": True}],
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 320,
                "candidatesTokenCount": 0,
                "thoughtsTokenCount": 350,
            },
        },
        {
            "candidates": [],
            "usageMetadata": {
                "promptTokenCount": 320,
                "candidatesTokenCount": 0,
                "thoughtsTokenCount": 350,
            },
        },
    ]

    for payload in error_payloads:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r, p=payload: httpx.Response(200, json=p))
        ) as hc:
            client = GeminiLLMClient(
                api_key=SecretStr("gem-k"),
                model="gemini/gemini-2.5-flash",
                http_client=hc,
            )
            with pytest.raises(LLMProviderError) as exc_info:
                await client.complete(_sample_request(json_mode=True))
            err = exc_info.value
            assert err.usage is not None
            assert err.usage.provider == "gemini"
            assert err.usage.model == "gemini-2.5-flash"
            assert err.usage.task_name == "intent_extraction"
            assert err.usage.input_tokens == 320
            assert err.usage.output_tokens == 350
            assert err.usage.reasoning_tokens == 350


async def test_openai_compat_model_aware_reasoning_effort_no_double_count_and_error_usage() -> None:
    """F-08, F-93 — reasoning_effort only on reasoning models; no double-count; 200-empty usage."""
    captured_bodies: list[dict[str, object]] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": '{"action":"search","query":"earbuds"}'}}],
                "usage": {
                    "prompt_tokens": 500,
                    "completion_tokens": 180,
                    "completion_tokens_details": {"reasoning_tokens": 120},
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as hc:
        reasoning_models = [
            "groq/openai/gpt-oss-20b",
            "groq/qwen/qwen3-32b",
            "openai/o3-mini",
            "openai/o4-mini",
        ]
        non_reasoning_models = [
            "groq/llama-3.3-70b-versatile",
            "openai/gpt-4o-mini",
        ]

        for model_name in (*reasoning_models, *non_reasoning_models):
            client = OpenAICompatibleLLMClient(
                api_key=SecretStr("api-k"),
                model=model_name,
                http_client=hc,
            )
            resp = await client.complete(_sample_request(json_mode=True))
            # OpenAI/Groq completion_tokens (180) ALREADY includes reasoning_tokens (120).
            assert resp.output_tokens == 180
            assert resp.reasoning_tokens == 120

    for idx in range(len(reasoning_models)):
        assert captured_bodies[idx]["reasoning_effort"] == "low"
    for idx in range(len(reasoning_models), len(captured_bodies)):
        assert "reasoning_effort" not in captured_bodies[idx]

    # Verify Groq gpt-oss-20b bills 180 output tokens (NOT 180 + 120 = 300).
    oss_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="groq",
        model="openai/gpt-oss-20b",
        input_tokens=500,
        output_tokens=180,
        reasoning_tokens=120,
    )
    in_cost, out_cost, total_cost, is_fb = calculate_llm_call_cost(oss_usage)
    assert in_cost == Decimal("0.0000375")
    assert out_cost == Decimal("0.000054")
    assert total_cost == Decimal("0.0000915")
    assert is_fb is False

    # HTTP 200 empty content (e.g. reasoning starved max_tokens) attaches parsed LLMCallUsage.
    empty_payload = {
        "model": "openai/gpt-oss-20b",
        "choices": [{"message": {"content": "", "reasoning": "Spent all tokens thinking"}}],
        "usage": {
            "prompt_tokens": 410,
            "completion_tokens": 350,
            "completion_tokens_details": {"reasoning_tokens": 350},
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=empty_payload))
    ) as hc:
        groq_oss = OpenAICompatibleLLMClient(
            api_key=SecretStr("groq-k"),
            model="groq/openai/gpt-oss-20b",
            http_client=hc,
        )
        with pytest.raises(LLMProviderError) as exc_info:
            await groq_oss.complete(_sample_request(json_mode=True))
        err = exc_info.value
        assert err.usage is not None
        assert err.usage.provider == "groq"
        assert err.usage.model == "openai/gpt-oss-20b"
        assert err.usage.task_name == "intent_extraction"
        assert err.usage.input_tokens == 410
        assert err.usage.output_tokens == 350
        assert err.usage.reasoning_tokens == 350


async def test_f52_http_400_and_safety_blocks_do_not_trip_shared_breaker() -> None:
    """F-52 — Non-infra HTTP 400 and safety/empty-candidates responses never trip shared CB."""
    clock = _FakeClock()
    gem_cb = CircuitBreaker("gemini", consecutive_failures=2, open_seconds=30.0, clock=clock)
    groq_cb = CircuitBreaker("groq", consecutive_failures=2, open_seconds=30.0, clock=clock)

    gem_non_infra_responses = [
        httpx.Response(400, json={"error": {"message": "invalid prompt"}}),
        httpx.Response(
            200,
            json={
                "candidates": [],
                "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 0},
            },
        ),
        httpx.Response(
            200,
            json={
                "promptFeedback": {"blockReason": "SAFETY"},
                "usageMetadata": {"promptTokenCount": 85, "candidatesTokenCount": 0},
            },
        ),
        httpx.Response(
            200,
            json={
                "candidates": [{"finishReason": "SAFETY", "content": {"role": "model"}}],
                "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 0},
            },
        ),
    ]

    for resp in gem_non_infra_responses:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r, out=resp: out)
        ) as gem_hc:
            gem = GeminiLLMClient(
                api_key=SecretStr("gem-k"),
                http_client=gem_hc,
                circuit_breaker=gem_cb,
            )
            with pytest.raises(LLMProviderError) as exc_info:
                await gem.complete(_sample_request(json_mode=True))
            assert exc_info.value.retriable is False
            if resp.status_code == 200:
                assert exc_info.value.usage is not None
                assert exc_info.value.usage.input_tokens >= 80
    assert gem_cb.snapshot() == "closed"

    groq_non_infra_responses = [
        httpx.Response(400, json={"error": {"message": "bad request"}}),
        httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [{"finish_reason": "content_filter", "message": {"content": ""}}],
                "usage": {"prompt_tokens": 75, "completion_tokens": 0},
            },
        ),
    ]
    for resp in groq_non_infra_responses:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r, out=resp: out)
        ) as groq_hc:
            groq = OpenAICompatibleLLMClient(
                api_key=SecretStr("groq-k"),
                model="groq/openai/gpt-oss-20b",
                http_client=groq_hc,
                circuit_breaker=groq_cb,
            )
            with pytest.raises(LLMProviderError) as exc_info:
                await groq.complete(_sample_request(json_mode=True))
            assert exc_info.value.retriable is False
            if resp.status_code == 200:
                assert exc_info.value.usage is not None
                assert exc_info.value.usage.input_tokens == 75
    assert groq_cb.snapshot() == "closed"

    # Real infra errors (503/429) STILL trip the shared breaker cleanly.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(503, json={"error": "down"}))
    ) as gem_503_hc:
        gem_503 = GeminiLLMClient(
            api_key=SecretStr("gem-k"),
            http_client=gem_503_hc,
            circuit_breaker=gem_cb,
        )
        for _ in range(2):
            with pytest.raises(LLMProviderError):
                await gem_503.complete(_sample_request(json_mode=True))
    assert gem_cb.snapshot() == "open"


async def test_f52_malformed_and_schema_invalid_json_failover_without_tripping_breaker() -> None:
    """F-52 — 5 malformed/schema-invalid JSON replies fail over & bill usage, CB stays closed."""
    from commerce_ai.agent.intent import extract_turn_intent
    from commerce_ai.domain.models import CountryCode, TurnAction

    clock = _FakeClock()
    gem_cb = CircuitBreaker("gemini", consecutive_failures=2, open_seconds=30.0, clock=clock)
    groq_cb = CircuitBreaker("groq", consecutive_failures=2, open_seconds=30.0, clock=clock)

    bad_payloads = [
        "Sure! Here is your JSON: {broken",
        "[1, 2, 3]",
        json.dumps({"action": "hack_database", "query": "Anker"}),
        json.dumps({"action": "search", "query": "Anker", "is_new_product": None}),
        json.dumps({"action": "search", "query": "Anker", "exclude_keywords": None}),
    ]
    bad_iter = iter(bad_payloads)
    groq_calls = 0

    def gem_bad_handler(_req: httpx.Request) -> httpx.Response:
        bad_text = next(bad_iter)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": bad_text}]}}],
                "usageMetadata": {"promptTokenCount": 140, "candidatesTokenCount": 35},
            },
        )

    def groq_ok_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal groq_calls
        groq_calls += 1
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "scope": "shopping",
                                    "action": "search",
                                    "query": "Anker earbuds",
                                    "country": "EG",
                                    "language": "en",
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 110, "completion_tokens": 28},
            },
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(gem_bad_handler)) as gem_hc,
        httpx.AsyncClient(transport=httpx.MockTransport(groq_ok_handler)) as groq_hc,
    ):
        gem = GeminiLLMClient(
            api_key=SecretStr("gem-k"),
            model="gemini/gemini-2.5-flash",
            http_client=gem_hc,
            circuit_breaker=gem_cb,
        )
        groq = OpenAICompatibleLLMClient(
            api_key=SecretStr("groq-k"),
            model="groq/openai/gpt-oss-20b",
            http_client=groq_hc,
            circuit_breaker=groq_cb,
        )
        router = ModelRouterLLMClient(primary=gem, fallback=groq)

        # 5 consecutive malformed / schema-invalid responses all fail over to Groq with billed
        # primary usage preserved, while the shared Gemini breaker remains closed (no user DoS!).
        for idx in range(5):
            intent_res = await extract_turn_intent(
                f"Anker earbuds model {idx} in Egypt",
                default_country=CountryCode.EG,
                llm_client=router,
            )
            assert intent_res.action == TurnAction.SEARCH
            assert intent_res.tier_used == "tier1"
            assert intent_res.used_rule_fallback is False
            assert intent_res.llm_usage is not None
            assert intent_res.llm_usage.provider == "groq"
            assert intent_res.llm_usage.used_fallback_model is True
            assert len(intent_res.failed_attempts_usage) == 1
            assert intent_res.failed_attempts_usage[0].provider == "gemini"
            assert intent_res.failed_attempts_usage[0].input_tokens == 140
            assert intent_res.failed_attempts_usage[0].output_tokens == 35
            assert gem_cb.snapshot() == "closed"

        assert groq_calls == 5

    # Half-open negative test: malformed JSON during half-open MUST NOT close the breaker and
    # MUST release the probe slot cleanly (never record_success on invalid JSON).
    half_open_cb = CircuitBreaker("groq", consecutive_failures=1, open_seconds=30.0, clock=clock)
    half_open_cb.record_failure(half_open_cb.acquire_lease())
    assert half_open_cb.snapshot() == "open"
    clock.advance(30.0)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "model": "openai/gpt-oss-20b",
                    "choices": [{"message": {"content": "not valid json"}}],
                    "usage": {"prompt_tokens": 95, "completion_tokens": 20},
                },
            )
        )
    ) as bad_groq_hc:
        bad_groq = OpenAICompatibleLLMClient(
            api_key=SecretStr("groq-k"),
            model="groq/openai/gpt-oss-20b",
            http_client=bad_groq_hc,
            circuit_breaker=half_open_cb,
        )
        with pytest.raises(LLMProviderError) as bad_groq_exc:
            await bad_groq.complete(_sample_request(json_mode=True))
        assert bad_groq_exc.value.usage is not None
        assert bad_groq_exc.value.usage.input_tokens == 95
        assert bad_groq_exc.value.usage.output_tokens == 20
        assert half_open_cb.snapshot() == "half_open"
        # Probe slot was released cleanly so the next healthy call can probe and close.
        next_probe = half_open_cb.acquire_lease()
        assert next_probe.allowed is True
        half_open_cb.record_success(next_probe)
        assert half_open_cb.snapshot() == "closed"


async def test_f52_intent_schema_parity_with_pydantic_payload() -> None:
    """F-52 — Adapter validation shares LLMIntentPayload with intent.py (exact 4-case parity)."""
    from commerce_ai.agent.intent import extract_turn_intent
    from commerce_ai.domain.models import CountryCode, TurnAction

    # 1. Coercible values accepted by Pydantic MUST succeed on primary without failover.
    primary_payloads = iter(
        [
            json.dumps(
                {
                    "action": "search",
                    "query": "Anker earbuds",
                    "country": "EG",
                    "min_rating": "4",
                    "language": "en",
                }
            ),
            json.dumps(
                {
                    "action": "search",
                    "query": "Anker case",
                    "country": "EG",
                    "include_accessories": "true",
                    "language": "en",
                }
            ),
            # 2. Values rejected by Pydantic MUST fail adapter validation & trigger failover.
            json.dumps(
                {
                    "action": "search",
                    "query": "Anker earbuds",
                    "is_new_product": None,
                    "language": "en",
                }
            ),
            json.dumps(
                {
                    "action": "search",
                    "query": "Anker earbuds",
                    "exclude_keywords": None,
                    "language": "en",
                }
            ),
        ]
    )
    fallback_calls = 0

    def primary_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": next(primary_payloads)}]}}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 15},
            },
        )

    def fallback_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal fallback_calls
        fallback_calls += 1
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "action": "search",
                                    "query": "Anker earbuds",
                                    "country": "EG",
                                    "language": "en",
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 12},
            },
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(primary_handler)) as gem_hc,
        httpx.AsyncClient(transport=httpx.MockTransport(fallback_handler)) as groq_hc,
    ):
        gem = GeminiLLMClient(api_key=SecretStr("gem-k"), http_client=gem_hc)
        groq = OpenAICompatibleLLMClient(
            api_key=SecretStr("groq-k"),
            model="groq/openai/gpt-oss-20b",
            http_client=groq_hc,
        )
        router = ModelRouterLLMClient(primary=gem, fallback=groq)

        res_rating = await extract_turn_intent(
            "Anker earbuds rated 4 stars in Egypt",
            default_country=CountryCode.EG,
            llm_client=router,
        )
        assert res_rating.action == TurnAction.SEARCH
        assert res_rating.intent is not None
        assert res_rating.intent.min_rating == 4.0
        assert res_rating.llm_usage is not None
        assert res_rating.llm_usage.used_fallback_model is False

        res_acc = await extract_turn_intent(
            "Anker case with accessories in Egypt",
            default_country=CountryCode.EG,
            llm_client=router,
        )
        assert res_acc.action == TurnAction.SEARCH
        assert res_acc.intent is not None
        assert res_acc.intent.include_accessories is True
        assert res_acc.llm_usage is not None
        assert res_acc.llm_usage.used_fallback_model is False
        assert fallback_calls == 0

        res_null_new = await extract_turn_intent(
            "Anker earbuds in Egypt",
            default_country=CountryCode.EG,
            llm_client=router,
        )
        assert res_null_new.action == TurnAction.SEARCH
        assert res_null_new.llm_usage is not None
        assert res_null_new.llm_usage.used_fallback_model is True

        res_null_excl = await extract_turn_intent(
            "Anker earbuds in Egypt",
            default_country=CountryCode.EG,
            llm_client=router,
        )
        assert res_null_excl.action == TurnAction.SEARCH
        assert res_null_excl.llm_usage is not None
        assert res_null_excl.llm_usage.used_fallback_model is True
        assert fallback_calls == 2


async def test_openrouter_client_routing_headers_reasoning_and_secret_redaction() -> None:
    """OpenRouter uses /api/v1, X-OpenRouter-Title, unified reasoning config, and redacts keys."""
    captured: list[httpx.Request] = []
    or_secret = "sk-or-v1-test-openrouter-secret-123456"

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": '{"action":"search","query":"earbuds"}'}}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 60,
                    "completion_tokens_details": {"reasoning_tokens": 25},
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as hc:
        cases = [
            ("openrouter/free", None, "openrouter/free", {"enabled": False}),
            ("openrouter/openrouter/free", None, "openrouter/free", {"enabled": False}),
            ("free", "openrouter", "openrouter/free", {"enabled": False}),
            (
                "openrouter/google/gemma-4-26b-a4b-it:free",
                None,
                "google/gemma-4-26b-a4b-it:free",
                {"enabled": False},
            ),
            ("openai/gpt-4o-mini", "openrouter", "openai/gpt-4o-mini", {"enabled": False}),
            (
                "openrouter/openai/o3-mini",
                None,
                "openai/o3-mini",
                {"effort": "low", "exclude": True},
            ),
        ]
        for raw_model, explicit_provider, expected_wire_model, _ in cases:
            client = OpenAICompatibleLLMClient(
                api_key=SecretStr(or_secret),
                model=raw_model,
                provider=explicit_provider,
                http_client=hc,
            )
            resp = await client.complete(_sample_request(json_mode=True))
            assert resp.provider == "openrouter"
            assert resp.model == expected_wire_model
            assert resp.input_tokens == 120
            assert resp.output_tokens == 60
            assert resp.reasoning_tokens == 25

    assert len(captured) == len(cases)
    for req, (_, _, expected_wire_model, expected_reasoning) in zip(captured, cases, strict=True):
        assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
        assert req.headers["authorization"] == f"Bearer {or_secret}"
        assert req.headers["x-openrouter-title"] == "AI for E-Commerce"
        payload = json.loads(req.content.decode("utf-8"))
        assert payload["model"] == expected_wire_model
        assert payload["reasoning"] == expected_reasoning
        assert "reasoning_effort" not in payload
        assert payload["response_format"] == {"type": "json_object"}

    # Error path never leaks OpenRouter API key.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: (_ for _ in ()).throw(httpx.ReadTimeout(f"timeout for {or_secret}"))
        )
    ) as err_hc:
        err_client = OpenAICompatibleLLMClient(
            api_key=SecretStr(or_secret),
            model="openrouter/free",
            http_client=err_hc,
        )
        with pytest.raises(LLMProviderError) as exc_info:
            await err_client.complete(_sample_request(json_mode=True))
        assert exc_info.value.provider == "openrouter"
        assert exc_info.value.retriable is True
        assert or_secret not in str(exc_info.value)


async def test_create_llm_client_openrouter_and_custom_provider() -> None:
    """create_llm_client wires openrouter and custom providers with circuit breakers & URLs."""
    registry = CircuitBreakerRegistry.from_settings(AppSettings(_env_file=None))

    # 1. OpenRouter primary (short form openrouter/free) + Groq fallback
    or_routed = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="live",
            openrouter_api_key=SecretStr("sk-or-v1-factory-test-0001"),
            groq_api_key=SecretStr("gsk_factory_test_0002"),
            llm_primary_model="openrouter/free",
            llm_fallback_model="groq/openai/gpt-oss-20b",
        ),
        circuit_breakers=registry,
    )
    assert isinstance(or_routed, ModelRouterLLMClient)
    assert isinstance(or_routed.primary, OpenAICompatibleLLMClient)
    assert isinstance(or_routed.fallback, OpenAICompatibleLLMClient)
    assert or_routed.primary._provider == "openrouter"
    assert or_routed.primary._model_id == "openrouter/free"
    assert or_routed.primary._base_url == "https://openrouter.ai/api/v1"
    assert or_routed.primary._circuit_breaker is registry.get("openrouter")
    assert or_routed.fallback._provider == "groq"
    assert or_routed.fallback._circuit_breaker is registry.get("groq")

    # 2. Explicit double-prefixed openrouter/openrouter/free and vendor-prefixed model
    or_double = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="live",
            openrouter_api_key=SecretStr("sk-or-v1-factory-test-0003"),
            llm_primary_model="openrouter/openrouter/free",
            llm_fallback_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
        ),
    )
    assert isinstance(or_double, ModelRouterLLMClient)
    assert isinstance(or_double.primary, OpenAICompatibleLLMClient)
    assert isinstance(or_double.fallback, OpenAICompatibleLLMClient)
    assert or_double.primary._model_id == "openrouter/free"
    assert or_double.fallback._model_id == "nvidia/nemotron-3.5-super-vl:free"

    # 3. Custom OpenAI-compatible provider (e.g. Cerebras, Colab tunnel, Ollama)
    captured_custom: list[httpx.Request] = []

    def custom_handler(request: httpx.Request) -> httpx.Response:
        captured_custom.append(request)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-120b",
                "choices": [{"message": {"content": '{"action":"search","query":"mouse"}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(custom_handler)) as custom_hc:
        custom_routed = create_llm_client(
            AppSettings(
                _env_file=None,
                llm_mode="live",
                llm_custom_base_url="https://api.cerebras.ai/v1/",
                llm_custom_api_key=SecretStr("csk-cerebras-test-secret-01"),
                llm_primary_model="custom/openai/gpt-oss-120b",
                llm_fallback_model=None,
            ),
            http_client=custom_hc,
            circuit_breakers=registry,
        )
        assert isinstance(custom_routed, ModelRouterLLMClient)
        assert isinstance(custom_routed.primary, OpenAICompatibleLLMClient)
        assert custom_routed.primary._provider == "custom"
        assert custom_routed.primary._model_id == "openai/gpt-oss-120b"
        assert custom_routed.primary._base_url == "https://api.cerebras.ai/v1"
        assert custom_routed.primary._circuit_breaker is registry.get("custom")

        resp = await custom_routed.complete(_sample_request(json_mode=True))
        assert resp.provider == "custom"
        assert resp.model == "openai/gpt-oss-120b"

    assert len(captured_custom) == 1
    assert str(captured_custom[0].url) == "https://api.cerebras.ai/v1/chat/completions"
    assert "x-openrouter-title" not in captured_custom[0].headers
    custom_body = json.loads(captured_custom[0].content.decode("utf-8"))
    assert custom_body["model"] == "openai/gpt-oss-120b"
    assert custom_body["reasoning_effort"] == "low"
    assert "reasoning" not in custom_body

    # 4. Custom provider with key set but missing LLM_CUSTOM_BASE_URL fails fast clearly
    with pytest.raises(LLMProviderError, match="LLM_CUSTOM_BASE_URL") as missing_url_exc:
        create_llm_client(
            AppSettings(
                _env_file=None,
                llm_mode="live",
                llm_custom_api_key=SecretStr("csk-cerebras-test-secret-02"),
                llm_custom_base_url=None,
                llm_primary_model="custom/llama-3.3-70b",
                llm_fallback_model=None,
            )
        )
    assert missing_url_exc.value.provider == "custom"
    assert missing_url_exc.value.retriable is False

    # 5. Auto mode without custom key gracefully returns None
    auto_custom_none = create_llm_client(
        AppSettings(
            _env_file=None,
            llm_mode="auto",
            llm_primary_model="custom/llama-3.3-70b",
            llm_fallback_model=None,
        )
    )
    assert auto_custom_none is None

    # 6. Malformed empty OpenRouter model spec fails fast
    with pytest.raises(LLMProviderError) as empty_or_exc:
        create_llm_client(
            AppSettings(
                _env_file=None,
                llm_mode="live",
                openrouter_api_key=SecretStr("sk-or-v1-factory-test-0004"),
                llm_primary_model="openrouter/",
                llm_fallback_model=None,
            )
        )
    assert empty_or_exc.value.provider == "llm"
    assert empty_or_exc.value.retriable is False
