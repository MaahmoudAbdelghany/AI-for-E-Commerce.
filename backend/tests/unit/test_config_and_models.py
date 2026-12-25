"""Offline deterministic unit tests for Feature 1.1 scaffold, config, and domain models."""

import base64
import importlib
import io
import json
import re
import tomllib
import traceback
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from commerce_ai.config import (
    MARKET_REGISTRY,
    AppSettings,
    MarketConfig,
    ScoringConfig,
    redact_url_password,
    validate_regional_offer_url,
)
from commerce_ai.config.settings import collect_settings_secrets, scrub_sensitive_text
from commerce_ai.domain import (
    CacheStoreError,
    CatalogProviderError,
    CatalogSearchResult,
    CatalogSourceMode,
    ChatTurnResult,
    CountryCode,
    CurrencyCode,
    DistributedLockError,
    DomainError,
    IntentScope,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    OfferValidationError,
    ProductOffer,
    RankedOffer,
    RankingResult,
    SearchIntent,
    SessionState,
    SessionStoreError,
    SessionTurn,
    StoreFilter,
    StoreId,
    TurnAction,
    TurnStatus,
    TurnTelemetry,
    TurnTraceRecord,
)
from commerce_ai.domain.models import _validate_positive_currency_decimal
from commerce_ai.domain.ports import DistributedLock, LLMClient, SessionRepository
from tests.conftest import get_src_imported_modules

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


def _make_offer_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "offer_id": "offer-eg-1",
        "title": "Anker Soundcore Liberty 4 NC",
        "price": Decimal("3499.50"),
        "currency": CurrencyCode.EGP,
        "store": StoreId.AMAZON,
        "country": CountryCode.EG,
        "url": "https://www.amazon.eg/dp/B0C1234567",
        "rating": 4.7,
        "review_count": 420,
        "image_url": "https://m.media-amazon.com/images/I/example.jpg",
        "in_stock": True,
    }
    payload.update(overrides)
    return payload


def test_package_scaffold_and_pyproject_contract() -> None:
    """T1.1 — Phase 1 & Phase 2 package imports and pyproject.toml contracts are present."""
    for module_name in (
        "commerce_ai",
        "commerce_ai.config",
        "commerce_ai.domain",
        "commerce_ai.agent",
        "commerce_ai.adapters",
        "commerce_ai.adapters.catalog",
        "commerce_ai.adapters.cache",
        "commerce_ai.adapters.llm",
        "commerce_ai.adapters.session",
        "commerce_ai.api",
    ):
        imported = importlib.import_module(module_name)
        assert imported is not None

    for rel_init in (
        "src/commerce_ai/__init__.py",
        "src/commerce_ai/config/__init__.py",
        "src/commerce_ai/domain/__init__.py",
        "src/commerce_ai/agent/__init__.py",
        "src/commerce_ai/adapters/__init__.py",
        "src/commerce_ai/adapters/catalog/__init__.py",
        "src/commerce_ai/adapters/cache/__init__.py",
        "src/commerce_ai/adapters/llm/__init__.py",
        "src/commerce_ai/adapters/session/__init__.py",
        "src/commerce_ai/api/__init__.py",
        "tests/__init__.py",
        "tests/unit/__init__.py",
        "tests/integration/__init__.py",
    ):
        assert (BACKEND_DIR / rel_init).is_file(), f"Missing scaffold file: {rel_init}"

    pyproject = tomllib.loads((BACKEND_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["requires-python"] == ">=3.11"

    runtime_pkg_names = {
        re.split(r"[<>=\[!;\s]", dep.strip().lower(), maxsplit=1)[0]
        for dep in project["dependencies"]
    }
    for pkg in (
        "pydantic",
        "pydantic-settings",
        "httpx",
        "redis",
        "fastapi",
        "uvicorn",
        "langgraph",
        "sqlalchemy",
        "aiosqlite",
        "asyncpg",
    ):
        assert pkg in runtime_pkg_names

    for forbidden_sdk in ("litellm", "google-genai", "openai", "groq", "boto3"):
        assert forbidden_sdk not in runtime_pkg_names

    dev_deps = " ".join(pyproject["dependency-groups"]["dev"]).lower()
    for pkg in ("pytest", "pytest-asyncio", "fakeredis", "ruff", "mypy"):
        assert pkg in dev_deps

    pytest_cfg = pyproject["tool"]["pytest"]["ini_options"]
    assert pytest_cfg["asyncio_mode"] == "auto"
    assert pytest_cfg["addopts"] == ["-m", "not live"]
    assert any(marker.startswith("live:") for marker in pytest_cfg["markers"])


def test_scoring_config_defaults_and_overrides() -> None:
    """T1.2 — ScoringConfig defaults and valid custom overrides."""
    default_cfg = ScoringConfig()
    assert default_cfg.price_weight == 0.55
    assert default_cfg.rating_weight == 0.45
    assert default_cfg.bayesian_prior_count == 25
    assert default_cfg.bayesian_prior_mean == 4.0
    assert default_cfg.unrated_prior_rating == 3.4
    assert default_cfg.price_floor_ratio == 0.15
    assert default_cfg.price_ceiling_ratio == 3.0
    assert default_cfg.min_candidates_for_outlier_guard == 3
    assert default_cfg.top_k == 3

    custom_cfg = ScoringConfig(price_weight=0.70, rating_weight=0.30, top_k=2)
    assert custom_cfg.price_weight == 0.70
    assert custom_cfg.rating_weight == 0.30
    assert custom_cfg.top_k == 2


def test_market_registry_entries() -> None:
    """T1.3 — MARKET_REGISTRY maps EG, SA, AE to currency, gl, domains, and prefixes."""
    assert set(MARKET_REGISTRY.keys()) == {CountryCode.EG, CountryCode.SA, CountryCode.AE}

    eg = MARKET_REGISTRY[CountryCode.EG]
    assert isinstance(eg, MarketConfig)
    assert eg.currency is CurrencyCode.EGP
    assert eg.serper_gl == "eg"
    assert "amazon.eg" in eg.amazon_domains
    assert eg.noon_host == "noon.com"
    assert "/egypt" in eg.noon_path_prefixes
    assert "google.com.eg" in eg.google_shopping_domains

    sa = MARKET_REGISTRY[CountryCode.SA]
    assert sa.currency is CurrencyCode.SAR
    assert sa.serper_gl == "sa"
    assert "amazon.sa" in sa.amazon_domains
    assert "/saudi" in sa.noon_path_prefixes
    assert "google.com.sa" in sa.google_shopping_domains

    ae = MARKET_REGISTRY[CountryCode.AE]
    assert ae.currency is CurrencyCode.AED
    assert ae.serper_gl == "ae"
    assert "amazon.ae" in ae.amazon_domains
    assert "/uae" in ae.noon_path_prefixes
    assert "google.ae" in ae.google_shopping_domains


def test_app_settings_defaults_and_env_loading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.2 — AppSettings defaults, Phase 2 fields, CORS parsing, and .env.example loading."""
    for env_var in (
        "APP_ENV",
        "APP_RELEASE",
        "LOG_LEVEL",
        "SERPER_API_KEY",
        "REDIS_URL",
        "CATALOG_MODE",
        "CACHE_TTL_SECONDS",
        "SERPER_TIMEOUT_SECONDS",
        "SERPER_MAX_RETRIES",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "LLM_CUSTOM_BASE_URL",
        "LLM_CUSTOM_API_KEY",
        "LLM_MODE",
        "EXPLAIN_MODE",
        "LLM_PRIMARY_MODEL",
        "LLM_FALLBACK_MODEL",
        "LLM_TIMEOUT_SECONDS",
        "LLM_FALLBACK_TIMEOUT_SECONDS",
        "REQUEST_DEADLINE_SECONDS",
        "CIRCUIT_BREAKER_CONSECUTIVE_FAILURES",
        "CIRCUIT_BREAKER_ERROR_RATE_THRESHOLD",
        "CIRCUIT_BREAKER_WINDOW_SECONDS",
        "CIRCUIT_BREAKER_OPEN_SECONDS",
        "CIRCUIT_BREAKER_MIN_SAMPLES",
        "GUARDRAIL_MAX_CHARS",
        "DATABASE_URL",
        "SESSION_TTL_SECONDS",
        "SESSION_MAX_TURNS",
        "CORS_ALLOWED_ORIGINS",
        "RATE_LIMIT_RPM",
        "TRUSTED_PROXY_CIDRS",
        "SESSION_SIGNING_PREVIOUS_SECRET",
        "TELEMETRY_HMAC_KEY",
        "BETA_ACCESS_ENABLED",
        "BETA_INVITE_CODES",
        "SERPER_COST_PER_CALL_USD",
        "SERPER_NUM_RESULTS",
        "LANGFUSE_SAMPLE_RATE",
        "DISTRIBUTED_LOCK_ENABLED",
        "DISTRIBUTED_LOCK_TTL_MS",
        "DISTRIBUTED_LOCK_POLL_INTERVAL_MS",
        "DISTRIBUTED_LOCK_OPERATION_TIMEOUT_SECONDS",
        "DISTRIBUTED_LOCK_REDIS_COOLDOWN_SECONDS",
        "DISTRIBUTED_LOCK_KEY_PREFIX",
    ):
        monkeypatch.delenv(env_var, raising=False)

    defaults = AppSettings(_env_file=None)
    assert defaults.app_env == "development"
    assert defaults.app_release == "0.1.0-rc3"
    assert defaults.log_level == "INFO"
    assert defaults.catalog_mode == "auto"
    assert defaults.cache_ttl_seconds == 1800
    assert defaults.serper_timeout_seconds == 2.2
    assert defaults.serper_max_retries == 1
    assert defaults.serper_cost_per_call_usd == Decimal("0.0010")
    assert defaults.serper_num_results == 10
    assert defaults.session_signing_previous_secret is None
    assert defaults.telemetry_hmac_key is None
    assert defaults.beta_access_enabled is False
    assert defaults.beta_invite_codes is None
    assert defaults.langfuse_sample_rate == 1.0
    assert defaults.serper_api_key is None
    assert defaults.redis_url is None
    assert defaults.scoring == ScoringConfig()
    assert len(defaults.scoring_fingerprint) == 64
    assert defaults.gemini_api_key is None
    assert defaults.groq_api_key is None
    assert defaults.openai_api_key is None
    assert defaults.openrouter_api_key is None
    assert defaults.llm_custom_base_url is None
    assert defaults.llm_custom_api_key is None
    assert defaults.llm_mode == "auto"
    assert defaults.explain_mode == "template"
    assert defaults.llm_primary_model == "groq/openai/gpt-oss-20b"
    assert defaults.llm_fallback_model == "gemini/gemini-2.5-flash-lite"
    assert defaults.llm_timeout_seconds == 0.85
    assert defaults.llm_fallback_timeout_seconds == 0.75
    assert defaults.request_deadline_seconds == 3.0
    assert defaults.circuit_breaker_consecutive_failures == 5
    assert defaults.circuit_breaker_error_rate_threshold == 0.5
    assert defaults.circuit_breaker_window_seconds == 30.0
    assert defaults.circuit_breaker_open_seconds == 30.0
    assert defaults.circuit_breaker_min_samples == 5
    assert defaults.guardrail_max_chars == 1000
    assert defaults.database_url == "sqlite+aiosqlite:///./commerce_ai.db"
    assert defaults.session_ttl_seconds == 86400
    assert defaults.session_max_turns == 10
    assert defaults.cors_allowed_origins == ["http://localhost:3000"]
    assert defaults.rate_limit_rpm == 60
    assert defaults.trusted_proxy_cidrs == ["127.0.0.1/32", "::1/128"]
    assert defaults.sale_mode is False
    assert defaults.sale_mode_cache_ttl_seconds == 600
    assert defaults.catalog_version == "1"
    assert defaults.response_cache_enabled is True
    assert defaults.effective_cache_ttl_seconds == 1800
    assert defaults.distributed_lock_enabled is True
    assert defaults.distributed_lock_ttl_ms == 3500
    assert defaults.distributed_lock_poll_interval_ms == 50
    assert defaults.distributed_lock_operation_timeout_seconds == 0.25
    assert defaults.distributed_lock_redis_cooldown_seconds == 30.0
    assert defaults.distributed_lock_key_prefix == "commerce_ai:lock:catalog"
    summary = defaults.safe_summary()
    assert summary["app_release"] == "0.1.0-rc3"
    assert summary["trusted_proxy_cidrs"] == ["127.0.0.1/32", "::1/128"]
    assert summary["distributed_lock_enabled"] is True
    assert summary["distributed_lock_ttl_ms"] == 3500
    assert summary["distributed_lock_poll_interval_ms"] == 50
    assert summary["distributed_lock_operation_timeout_seconds"] == 0.25
    assert summary["distributed_lock_redis_cooldown_seconds"] == 30.0
    assert summary["distributed_lock_key_prefix"] == "commerce_ai:lock:catalog"
    assert summary["sale_mode"] is False
    assert summary["sale_mode_cache_ttl_seconds"] == 600
    assert summary["effective_cache_ttl_seconds"] == 1800
    assert summary["catalog_version"] == "1"
    assert summary["response_cache_enabled"] is True
    assert summary["explain_mode"] == "template"
    assert summary["llm_primary_model"] == "groq/openai/gpt-oss-20b"
    assert summary["llm_fallback_model"] == "gemini/gemini-2.5-flash-lite"
    assert summary["request_deadline_seconds"] == 3.0
    assert summary["llm_timeout_seconds"] == 0.85
    assert summary["llm_fallback_timeout_seconds"] == 0.75
    assert summary["serper_timeout_seconds"] == 2.2
    assert summary["serper_max_retries"] == 1
    assert summary["serper_cost_per_call_usd"] == "0.0010"
    assert summary["serper_num_results"] == 10
    assert summary["session_signing_previous_secret"] is None
    assert summary["telemetry_hmac_key"] is None
    assert summary["beta_access_enabled"] is False
    assert summary["beta_invite_codes"] is None
    assert summary["langfuse_sample_rate"] == 1.0
    assert summary["scoring_fingerprint"] == defaults.scoring_fingerprint
    assert summary["circuit_breaker_consecutive_failures"] == 5
    assert summary["circuit_breaker_error_rate_threshold"] == 0.5
    assert summary["circuit_breaker_window_seconds"] == 30.0
    assert summary["circuit_breaker_open_seconds"] == 30.0
    assert summary["circuit_breaker_min_samples"] == 5

    env_copy = tmp_path / ".env"
    example_text = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    env_text = (
        example_text.replace("SERPER_API_KEY=", "SERPER_API_KEY=test-key-xyz   # inline note")
        .replace("GEMINI_API_KEY=", "GEMINI_API_KEY=gem-key-abc   # gemini note")
        .replace(
            "CORS_ALLOWED_ORIGINS=http://localhost:3000",
            "CORS_ALLOWED_ORIGINS=http://localhost:3000, https://shop.example.com  # origins",
        )
        .replace(
            "DATABASE_URL=sqlite+aiosqlite:///./commerce_ai.db",
            "DATABASE_URL=postgresql+asyncpg://commerce:dbsecret@postgres:5432/commerce_ai",
        )
    )
    env_copy.write_text(env_text, encoding="utf-8")

    loaded = AppSettings(_env_file=env_copy)
    assert loaded.app_env == "development"
    assert loaded.log_level == "INFO"
    assert loaded.catalog_mode == "auto"
    assert loaded.cache_ttl_seconds == 1800
    assert loaded.sale_mode is False
    assert loaded.sale_mode_cache_ttl_seconds == 600
    assert loaded.catalog_version == "1"
    assert loaded.response_cache_enabled is True
    assert loaded.distributed_lock_enabled is True
    assert loaded.distributed_lock_ttl_ms == 3500
    assert loaded.distributed_lock_poll_interval_ms == 50
    assert loaded.distributed_lock_operation_timeout_seconds == 0.25
    assert loaded.distributed_lock_redis_cooldown_seconds == 30.0
    assert loaded.distributed_lock_key_prefix == "commerce_ai:lock:catalog"
    assert loaded.serper_timeout_seconds == 2.2
    assert loaded.serper_max_retries == 1
    assert loaded.explain_mode == "template"
    assert loaded.llm_timeout_seconds == 0.85
    assert loaded.llm_fallback_timeout_seconds == 0.75
    assert loaded.request_deadline_seconds == 3.0
    assert loaded.redis_url is None
    assert loaded.serper_api_key is not None
    assert loaded.serper_api_key.get_secret_value() == "test-key-xyz"
    assert loaded.gemini_api_key is not None
    assert loaded.gemini_api_key.get_secret_value() == "gem-key-abc"
    assert loaded.cors_allowed_origins == ["http://localhost:3000", "https://shop.example.com"]
    assert loaded.database_url == "postgresql+asyncpg://commerce:dbsecret@postgres:5432/commerce_ai"
    assert "test-key-xyz" not in repr(loaded)
    assert "test-key-xyz" not in str(loaded)
    assert "gem-key-abc" not in repr(loaded)
    assert "dbsecret" not in repr(loaded)
    assert "dbsecret" not in str(loaded)
    assert "dbsecret" not in str(loaded.model_dump())
    assert "dbsecret" not in loaded.model_dump_json()

    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS",
        '["http://localhost:3000", "https://admin.example.com"]  # json array',
    )
    json_cors_settings = AppSettings(_env_file=None)
    assert json_cors_settings.cors_allowed_origins == [
        "http://localhost:3000",
        "https://admin.example.com",
    ]

    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "10.0.0.0/8, 192.168.1.5")
    csv_proxy_settings = AppSettings(_env_file=None)
    assert csv_proxy_settings.trusted_proxy_cidrs == ["10.0.0.0/8", "192.168.1.5/32"]

    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", '["172.16.0.0/12", "::1/128"]')
    json_proxy_settings = AppSettings(_env_file=None)
    assert json_proxy_settings.trusted_proxy_cidrs == ["172.16.0.0/12", "::1/128"]


def test_domain_error_hierarchy() -> None:
    """T1.5 — Domain exceptions preserve hierarchy and CatalogProviderError signature."""
    assert issubclass(OfferValidationError, DomainError)
    assert issubclass(OfferValidationError, ValueError)
    assert issubclass(CatalogProviderError, DomainError)
    assert issubclass(CacheStoreError, DomainError)

    err = CatalogProviderError(provider="serper", retriable=True, reason="timeout")
    assert err.provider == "serper"
    assert err.retriable is True
    assert err.reason == "timeout"
    assert "serper" in str(err)
    assert "timeout" in str(err)


def test_domain_enums() -> None:
    """T1.6 — StrEnum members expose exact uppercase names and expected values."""
    assert [m.name for m in CountryCode] == ["EG", "SA", "AE"]
    assert (CountryCode.EG, CountryCode.SA, CountryCode.AE) == ("EG", "SA", "AE")

    assert [m.name for m in CurrencyCode] == ["EGP", "SAR", "AED"]
    assert (CurrencyCode.EGP, CurrencyCode.SAR, CurrencyCode.AED) == ("EGP", "SAR", "AED")

    assert [m.name for m in StoreId] == ["NOON", "AMAZON"]
    assert (StoreId.NOON, StoreId.AMAZON) == ("noon", "amazon")

    assert [m.name for m in StoreFilter] == ["NOON", "AMAZON", "BOTH"]
    assert (StoreFilter.NOON, StoreFilter.AMAZON, StoreFilter.BOTH) == ("noon", "amazon", "both")

    assert [m.name for m in CatalogSourceMode] == ["SEED", "LIVE"]
    assert (CatalogSourceMode.SEED, CatalogSourceMode.LIVE) == ("seed", "live")


def test_product_offer_valid_price_and_currency_pairing() -> None:
    """T1.7 — ProductOffer accepts EG/SA/AE offers, quantizes price, validates rating/reviews."""
    eg_offer = ProductOffer.model_validate(_make_offer_payload(price=Decimal("1499.5")))
    assert eg_offer.price == Decimal("1499.50")

    sa_offer = ProductOffer.model_validate(
        _make_offer_payload(
            offer_id="offer-sa-1",
            price="299.994",
            currency=CurrencyCode.SAR,
            country=CountryCode.SA,
            store=StoreId.NOON,
            url="https://www.noon.com/saudi-ar/item-1",
            rating=None,
            review_count=0,
        )
    )
    assert sa_offer.price == Decimal("299.99")
    assert sa_offer.rating is None
    assert sa_offer.review_count == 0

    ae_offer = ProductOffer.model_validate(
        _make_offer_payload(
            offer_id="offer-ae-1",
            price=Decimal("899"),
            currency=CurrencyCode.AED,
            country=CountryCode.AE,
            store=StoreId.AMAZON,
            url="https://www.amazon.ae/dp/B0AE1234",
            rating=5.0,
            review_count=12,
        )
    )
    assert ae_offer.price == Decimal("899.00")


def test_product_offer_accepts_regional_and_attributed_google_urls() -> None:
    """T1.8 — Direct regional Noon/Amazon URLs and attributed Google Shopping links succeed."""
    direct_cases = [
        (CountryCode.EG, CurrencyCode.EGP, StoreId.AMAZON, "https://www.amazon.eg/dp/B001"),
        (CountryCode.EG, CurrencyCode.EGP, StoreId.NOON, "https://www.noon.com/egypt-en/item/1"),
        (CountryCode.SA, CurrencyCode.SAR, StoreId.AMAZON, "https://amazon.sa/dp/B002"),
        (CountryCode.SA, CurrencyCode.SAR, StoreId.NOON, "https://noon.com/saudi-ar/item/2"),
        (CountryCode.AE, CurrencyCode.AED, StoreId.AMAZON, "https://www.amazon.ae/dp/B003"),
        (CountryCode.AE, CurrencyCode.AED, StoreId.NOON, "https://www.noon.com/uae-en/item/3"),
    ]
    for country, currency, store, url in direct_cases:
        validated = validate_regional_offer_url(url, country=country, store=store)
        assert validated == url
        offer = ProductOffer.model_validate(
            _make_offer_payload(country=country, currency=currency, store=store, url=url)
        )
        assert str(offer.url) == url

    google_amazon_eg = ProductOffer.model_validate(
        _make_offer_payload(url="https://www.google.com/shopping/product/123"),
        context={"merchant_attribution": "Amazon.eg"},
    )
    assert str(google_amazon_eg.url) == "https://www.google.com/shopping/product/123"

    google_noon_eg = validate_regional_offer_url(
        "https://www.google.com.eg/shopping/product/123",
        country=CountryCode.EG,
        store=StoreId.NOON,
        merchant_attribution="Noon Egypt",
    )
    assert google_noon_eg == "https://www.google.com.eg/shopping/product/123"


def test_search_intent_normalized_cache_key() -> None:
    """T1.3 — SearchIntent Arabic folding, catalog_cache_key(), and normalized_cache_key()."""
    ar_a = SearchIntent(query="  سماعة   أنكر! ", country=CountryCode.EG)
    ar_b = SearchIntent(query="سَمَاعَةُ أنْكَر", country=CountryCode.EG)
    ar_c = SearchIntent(query="سماعه انكر", country=CountryCode.EG)
    assert ar_a.catalog_cache_key() == ar_b.catalog_cache_key() == ar_c.catalog_cache_key()
    assert ar_a.catalog_cache_key() == "eg:both:ar:سماعه-انكر"
    assert ar_a.normalized_cache_key() == ar_b.normalized_cache_key() == ar_c.normalized_cache_key()
    assert ar_a.normalized_cache_key() == "eg:both:ar:سماعه-انكر:none:none"

    ortho_a = SearchIntent(query="مكواة إلى أين آلة ٱختبار مبنى", country=CountryCode.EG)
    ortho_b = SearchIntent(query="مكواه الي اين اله اختبار مبني", country=CountryCode.EG)
    assert ortho_a.catalog_cache_key() == ortho_b.catalog_cache_key()

    digits_ar = SearchIntent(query="أيفون ١٥", country=CountryCode.EG)
    digits_fa = SearchIntent(query="ايفون ۱۵", country=CountryCode.EG)
    digits_en = SearchIntent(query="ايفون 15", country=CountryCode.EG)
    assert digits_ar.catalog_cache_key() == digits_en.catalog_cache_key()
    assert digits_fa.catalog_cache_key() == digits_en.catalog_cache_key()

    tatweel_ar = SearchIntent(query="سـمـاعـة أنـكـر", country=CountryCode.EG)
    assert tatweel_ar.catalog_cache_key() == ar_a.catalog_cache_key()

    en_a = SearchIntent(
        query=" Anker  Earbuds ",
        country=CountryCode.SA,
        store=StoreFilter.AMAZON,
        max_budget=Decimal("500"),
        min_rating=4.5,
        language="en",
    )
    en_b = SearchIntent(
        query="anker, earbuds!",
        country=CountryCode.SA,
        store=StoreFilter.AMAZON,
        max_budget=Decimal("500.00"),
        min_rating=4.5,
        language="en",
    )
    assert en_a.catalog_cache_key() == en_b.catalog_cache_key() == "sa:amazon:en:anker-earbuds"
    assert en_a.normalized_cache_key() == en_b.normalized_cache_key()
    assert en_a.normalized_cache_key() == "sa:amazon:en:anker-earbuds:500.00:4.50"

    zero_rating_intent = SearchIntent(
        query="Mouse",
        country=CountryCode.AE,
        min_rating=0.0,
        language="en",
    )
    assert zero_rating_intent.normalized_cache_key() == "ae:both:en:mouse:none:0.00"

    punct_key_a = SearchIntent(query="!!!", country=CountryCode.EG).normalized_cache_key()
    punct_key_b = SearchIntent(query="???", country=CountryCode.EG).normalized_cache_key()
    assert punct_key_a.startswith("eg:both:ar:q-")
    assert len(punct_key_a.split(":")[3]) == 10
    assert punct_key_a.endswith(":none:none")
    assert punct_key_a != punct_key_b


def test_phase2_domain_models_and_enums() -> None:
    """T1.4 — Phase 2 enums and models validate defaults and JSON round-trips."""
    assert [m.value for m in TurnAction] == ["search", "compare", "clarify", "off_topic", "refuse"]
    assert [m.value for m in TurnStatus] == ["ok", "clarify", "off_topic", "refused", "degraded"]
    assert [m.value for m in IntentScope] == ["shopping", "out_of_scope", "store_support"]

    trace = TurnTraceRecord(
        request_id="req-1",
        session_id="sess-1",
        user_input="hi",
        action=TurnAction.CLARIFY,
        status=TurnStatus.CLARIFY,
        scope=IntentScope.SHOPPING,
        tier_used="tier0",
        language="en",
        country=CountryCode.EG,
    )
    assert trace.scope == IntentScope.SHOPPING
    assert trace.tier_used == "tier0"

    msg = LLMMessage(role="user", content="سماعة أنكر")
    req = LLMRequest(messages=(msg,))
    assert req.max_tokens == 350
    assert req.temperature == 0.0
    assert req.json_mode is False
    assert req.task_name == "general"

    resp = LLMResponse(content='{"action":"search"}', provider="gemini", model="gemini-2.5-flash")
    assert resp.used_fallback_model is False

    google_offer = ProductOffer.model_validate(
        _make_offer_payload(url="https://www.google.com/shopping/product/123"),
        context={"merchant_attribution": "Amazon.eg"},
    )
    ranked_offer = RankedOffer(
        rank=1,
        offer=google_offer,
        value_score=91.5,
        price_norm=0.9,
        bayesian_rating=4.6,
        match_reasons=("best_overall_value",),
    )
    intent = SearchIntent(query="سماعة أنكر", country=CountryCode.EG, language="ar")
    session_state = SessionState(
        session_id="sess-1",
        market=CountryCode.EG,
        last_intent=intent,
        last_ranked_offers=[ranked_offer],
        turns=[
            SessionTurn(
                role="user",
                content="سماعة أنكر",
                action=TurnAction.SEARCH,
                created_at_iso="2026-11-15T12:00:00Z",
            )
        ],
        updated_at_epoch=1234.5,
    )
    session_json = session_state.model_dump_json()
    with pytest.raises(ValidationError):
        SessionState.model_validate_json(session_json)

    restored_session = SessionState.model_validate_json(
        session_json,
        context={"allow_verified_google_shopping_from_cache": True},
    )
    assert restored_session.session_id == "sess-1"
    assert restored_session.last_ranked_offers[0].offer.url == (
        "https://www.google.com/shopping/product/123"
    )

    telemetry = TurnTelemetry(llm_calls=1, catalog_called=True, catalog_cache_hit=False)
    turn_result = ChatTurnResult(
        session_id="sess-1",
        status=TurnStatus.OK,
        reply="إليك أفضل ٣ عروض",
        action=TurnAction.SEARCH,
        active_intent=intent,
        top_offers=[ranked_offer],
        telemetry=telemetry,
    )
    restored_turn = ChatTurnResult.model_validate_json(
        turn_result.model_dump_json(),
        context={"allow_verified_google_shopping_from_cache": True},
    )
    assert restored_turn == turn_result


def test_phase2_errors_and_ports() -> None:
    """T1.5 — LLMProviderError, SessionStoreError, and @runtime_checkable Phase 2 ports."""
    assert issubclass(LLMProviderError, DomainError)
    assert issubclass(SessionStoreError, DomainError)

    err = LLMProviderError(provider="gemini", retriable=True, reason="rate limited")
    assert err.provider == "gemini"
    assert err.retriable is True
    assert err.reason == "rate limited"
    assert str(err) == "[gemini] (retriable=True): rate limited"

    class _DummyLLM:
        async def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(content="ok", provider="dummy", model="dummy-1")

    class _DummySessionRepo:
        async def get_session(self, session_id: str) -> SessionState | None:
            return None

        async def save_session(self, state: SessionState, ttl_seconds: int = 86400) -> None:
            return None

        async def delete_session(self, session_id: str) -> None:
            return None

    assert isinstance(_DummyLLM(), LLMClient)
    assert isinstance(_DummySessionRepo(), SessionRepository)


def test_ranking_and_catalog_result_models() -> None:
    """T1.10 — RankedOffer, RankingResult, and CatalogSearchResult validate and round-trip JSON."""
    offer = ProductOffer.model_validate(_make_offer_payload())
    ranked = RankedOffer(
        rank=1,
        offer=offer,
        value_score=91.25,
        price_norm=0.85,
        bayesian_rating=4.62,
        match_reasons=("best_overall_value", "high_review_confidence"),
    )
    ranking_result = RankingResult(
        ranked_offers=[ranked],
        total_candidates=4,
        filtered_accessories_count=1,
        filtered_outliers_count=1,
        degraded_fewer_than_k=True,
    )
    restored_ranking = RankingResult.model_validate_json(ranking_result.model_dump_json())
    assert restored_ranking == ranking_result

    catalog_result = CatalogSearchResult(
        offers=[offer],
        source_mode=CatalogSourceMode.SEED,
        cache_hit=False,
    )
    restored_catalog = CatalogSearchResult.model_validate_json(catalog_result.model_dump_json())
    assert restored_catalog == catalog_result


def test_hexagonal_boundary_no_vendor_imports() -> None:
    """T1.15/T1.18 — config/, domain/, and agent/ import zero vendor or adapter packages."""
    forbidden = {
        "httpx",
        "redis",
        "serper",
        "langfuse",
        "structlog",
        "boto3",
        "sqlalchemy",
        "fastapi",
        "litellm",
        "openai",
        "groq",
        "google",
    }
    assert (BACKEND_DIR / "src" / "commerce_ai" / "domain" / "resilience.py").is_file()
    assert (BACKEND_DIR / "src" / "commerce_ai" / "agent" / "response_cache.py").is_file()
    assert (BACKEND_DIR / "src" / "commerce_ai" / "agent" / "graph.py").is_file()
    target_dirs = [
        BACKEND_DIR / "src" / "commerce_ai" / "config",
        BACKEND_DIR / "src" / "commerce_ai" / "domain",
        BACKEND_DIR / "src" / "commerce_ai" / "agent",
    ]
    for directory in target_dirs:
        for py_file in directory.rglob("*.py"):
            for mod in get_src_imported_modules(py_file):
                top_pkg = mod.split(".")[0]
                assert top_pkg not in forbidden, f"{py_file} imports {mod}"
                assert not mod.startswith("commerce_ai.adapters")


def test_scoring_config_rejects_invalid_bounds() -> None:
    """T3.1 — ScoringConfig rejects invalid weight sums, negative values, and bad ratios."""
    invalid_kwargs: list[dict[str, object]] = [
        {"price_weight": 0.6, "rating_weight": 0.6},
        {"price_weight": -0.1, "rating_weight": 1.1},
        {"bayesian_prior_count": 0},
        {"bayesian_prior_mean": 5.5},
        {"bayesian_prior_mean": -0.1},
        {"unrated_prior_rating": 5.1},
        {"price_floor_ratio": 0.0},
        {"price_floor_ratio": 1.0},
        {"price_ceiling_ratio": 1.0},
        {"top_k": 0},
        {"top_k": 4},
        {"min_candidates_for_outlier_guard": 0},
    ]
    for kwargs in invalid_kwargs:
        with pytest.raises(ValidationError):
            ScoringConfig(**kwargs)  # type: ignore[arg-type]


def test_market_registry_rejects_unknown_market_and_foreign_merchants() -> None:
    """T3.2 — MARKET_REGISTRY raises KeyError on unknown market and blocks foreign merchants."""
    with pytest.raises(KeyError):
        _ = MARKET_REGISTRY["US"]  # type: ignore[index]

    eg_market = MARKET_REGISTRY[CountryCode.EG]
    assert eg_market.matches_merchant_attribution(StoreId.AMAZON, "Amazon.eg") is True
    assert eg_market.matches_merchant_attribution(StoreId.NOON, "Noon Egypt") is True
    assert eg_market.matches_merchant_attribution(StoreId.AMAZON, "Amazon.com") is False
    assert eg_market.matches_merchant_attribution(StoreId.AMAZON, "Amazon.sa") is False
    assert eg_market.matches_merchant_attribution(StoreId.NOON, "Noon Saudi") is False
    assert eg_market.matches_merchant_attribution(StoreId.AMAZON, "Unknown Seller") is False


def test_app_settings_secret_masking_and_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T3.1 — AppSettings normalizes blanks, rejects bad bounds, and masks secrets/URLs."""
    monkeypatch.setenv("SERPER_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    monkeypatch.setenv("GROQ_API_KEY", "  # only comment")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "   ")
    monkeypatch.setenv("REDIS_URL", "   ")
    monkeypatch.setenv("CATALOG_MODE", "seed  # forced seed")

    settings = AppSettings(_env_file=None)
    assert settings.serper_api_key is None
    assert settings.gemini_api_key is None
    assert settings.groq_api_key is None
    assert settings.openai_api_key is None
    assert settings.llm_fallback_model is None
    assert settings.redis_url is None
    assert settings.catalog_mode == "seed"

    raw_redis = "redis://:redis-pass-secret@redis.internal:6379/0"
    raw_db = "postgresql+asyncpg://commerce:pg-pass-secret@db.internal:5432/commerce_ai"
    masked = AppSettings(
        _env_file=None,
        serper_api_key=SecretStr("super-serper-secret"),
        gemini_api_key=SecretStr("super-gemini-secret"),
        groq_api_key=SecretStr("super-groq-secret"),
        openai_api_key=SecretStr("super-openai-secret"),
        redis_url=raw_redis,
        database_url=raw_db,
    )
    assert masked.redis_url == raw_redis
    assert masked.database_url == raw_db

    for secret in (
        "super-serper-secret",
        "super-gemini-secret",
        "super-groq-secret",
        "super-openai-secret",
        "redis-pass-secret",
        "pg-pass-secret",
    ):
        assert secret not in repr(masked)
        assert secret not in str(masked)
        assert secret not in str(masked.model_dump())
        assert secret not in masked.model_dump_json()

    dumped = masked.model_dump()
    assert dumped["redis_url"] == "redis://:***@redis.internal:6379/0"
    assert (
        dumped["database_url"] == "postgresql+asyncpg://commerce:***@db.internal:5432/commerce_ai"
    )
    assert "***" in repr(masked)

    summary = masked.safe_summary()
    assert summary["serper_api_key"] == "***"
    assert summary["gemini_api_key"] == "***"
    assert summary["groq_api_key"] == "***"
    assert summary["openai_api_key"] == "***"
    assert summary["redis_url"] == "redis://:***@redis.internal:6379/0"
    assert (
        summary["database_url"] == "postgresql+asyncpg://commerce:***@db.internal:5432/commerce_ai"
    )
    assert "redis-pass-secret" not in str(summary)
    assert "pg-pass-secret" not in str(summary)

    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, catalog_mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, cache_ttl_seconds=0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, serper_timeout_seconds=-1.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, guardrail_max_chars=10)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, guardrail_max_chars=4001)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, session_max_turns=1)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, session_max_turns=51)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, rate_limit_rpm=-1)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, llm_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, llm_fallback_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, request_deadline_seconds=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, serper_max_retries=2)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, circuit_breaker_consecutive_failures=0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, circuit_breaker_error_rate_threshold=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, circuit_breaker_error_rate_threshold=1.5)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, circuit_breaker_window_seconds=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, circuit_breaker_open_seconds=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, circuit_breaker_min_samples=0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, session_ttl_seconds=0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, database_url="   ")
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, llm_primary_model="")
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, trusted_proxy_cidrs=["not-a-valid-cidr"])

    bad_port_redacted = redact_url_password("redis://:sec-ret@127.0.0.1:badport/0")
    assert bad_port_redacted is not None
    assert "sec-ret" not in bad_port_redacted
    assert "***" in bad_port_redacted

    complex_pw_redacted = redact_url_password("redis://user:p@ss:w%40rd@127.0.0.1:6379/0")
    assert complex_pw_redacted is not None
    assert "p@ss" not in complex_pw_redacted
    assert "w%40rd" not in complex_pw_redacted

    query_redacted = redact_url_password(
        "redis://127.0.0.1:6379/0"
        "?password=qsecret&pass=psecret&token=tsecret"
        "&passwd=wsecret&pwd=xsecret&secret=ysecret"
        "&api_key=zsecret&api-key=asecret&db=0"
    )
    assert query_redacted is not None
    for secret_val in (
        "qsecret",
        "psecret",
        "tsecret",
        "wsecret",
        "xsecret",
        "ysecret",
        "zsecret",
        "asecret",
    ):
        assert secret_val not in query_redacted
    for key_name in ("password", "pass", "token", "passwd", "pwd", "secret", "api_key", "api-key"):
        assert f"{key_name}=***" in query_redacted
    assert "db=0" in query_redacted

    bad_port_query_redacted = redact_url_password(
        "redis://:p@ss:word@127.0.0.1:badport/0?token=toksecret"
    )
    assert bad_port_query_redacted is not None
    assert "p@ss:word" not in bad_port_query_redacted
    assert "toksecret" not in bad_port_query_redacted


def test_product_offer_rejects_invalid_price_and_rating() -> None:
    """T3.4 — ProductOffer rejects non-positive/tiny/non-finite prices and invalid ratings."""
    bad_prices: list[object] = [
        Decimal("0"),
        Decimal("-10.50"),
        Decimal("0.001"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("1e50"),
    ]
    for bad_price in bad_prices:
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(_make_offer_payload(price=bad_price))

    with pytest.raises(OfferValidationError):
        _validate_positive_currency_decimal(Decimal("1e50"), field_name="price")

    for bad_rating in (-0.1, 5.1, float("nan")):
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(_make_offer_payload(rating=bad_rating))

    with pytest.raises(ValidationError):
        ProductOffer.model_validate(_make_offer_payload(review_count=-1))


def test_product_offer_rejects_currency_mismatch() -> None:
    """T3.5 — ProductOffer rejects mismatched (country, currency) combinations."""
    mismatches = [
        (CountryCode.EG, CurrencyCode.SAR, "https://www.amazon.eg/dp/1"),
        (CountryCode.SA, CurrencyCode.EGP, "https://www.amazon.sa/dp/1"),
        (CountryCode.AE, CurrencyCode.EGP, "https://www.amazon.ae/dp/1"),
    ]
    for country, currency, url in mismatches:
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(
                _make_offer_payload(country=country, currency=currency, url=url)
            )


def test_product_offer_rejects_cross_country_and_cross_store_urls() -> None:
    """T3.6 — ProductOffer rejects cross-country domains, bare noon paths, and store mismatches."""
    invalid_cases = [
        (CountryCode.EG, CurrencyCode.EGP, StoreId.AMAZON, "https://www.amazon.com/dp/1"),
        (CountryCode.EG, CurrencyCode.EGP, StoreId.AMAZON, "https://www.amazon.sa/dp/1"),
        (CountryCode.EG, CurrencyCode.EGP, StoreId.NOON, "https://www.noon.com/saudi-en/item"),
        (CountryCode.EG, CurrencyCode.EGP, StoreId.NOON, "https://www.noon.com/item"),
        (CountryCode.EG, CurrencyCode.EGP, StoreId.NOON, "https://www.amazon.eg/dp/1"),
        (CountryCode.SA, CurrencyCode.SAR, StoreId.AMAZON, "https://www.noon.com/saudi-en/item"),
    ]
    for country, currency, store, url in invalid_cases:
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(
                _make_offer_payload(country=country, currency=currency, store=store, url=url)
            )


def test_product_offer_rejects_insecure_and_third_party_urls() -> None:
    """T3.7 — ProductOffer rejects non-HTTPS, malformed/traversal, control-char, & unknown URLs."""
    for bad_url in (
        "http://www.amazon.eg/dp/123",
        "ftp://www.amazon.eg/dp/123",
        "https://www.jumia.com.eg/product/123",
        "https://www.ebay.com/itm/123",
        "https://www.amazon.eg/dp/123\n",
        "https://www.amazon.eg/dp/123\t",
        " https://www.amazon.eg/dp/123 ",
        "https://www.amazon.eg/dp/123\x00",
        "https://www.amazon.eg\\dp\\123",
        "https://www.amazon.eg/dp/123;jsessionid=1",
        "https://www.amazon.eg/dp/../other",
        "https://[::1/bad",
    ):
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(_make_offer_payload(url=bad_url))

    for bad_noon_url in (
        "https://www.noon.com/egyptian-evil/item",
        "https://www.noon.com/egypt-/item",
        "https://www.noon.com/egypt-en/../saudi-en/item",
        "https://www.noon.com/egypt-en/%2e%2e/saudi-en/item",
        "https://www.noon.com/egypt-en%2f../saudi-en/item",
        "https://www.noon.com/egypt-en/%5c../item",
    ):
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(_make_offer_payload(store=StoreId.NOON, url=bad_noon_url))

    for bad_img in (
        "http://cdn.example.com/a.jpg",
        "not-a-url",
        "",
        "https://user:pass@cdn.example.com/a.jpg",
        "https://user@cdn.example.com/a.jpg",
        "https://cdn.example.com/a.jpg\n",
        " https://cdn.example.com/a.jpg",
        "https://[::1/bad",
    ):
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(_make_offer_payload(image_url=bad_img))


def test_google_shopping_url_attribution_validation_and_cache_roundtrip() -> None:
    """T3.8 — Google Shopping URLs enforce attribution and cache JSON round-trips safely."""
    google_url = "https://www.google.com/shopping/product/123"

    with pytest.raises(OfferValidationError):
        validate_regional_offer_url(
            google_url,
            country=CountryCode.EG,
            store=StoreId.AMAZON,
            merchant_attribution=None,
        )

    with pytest.raises(ValidationError):
        ProductOffer.model_validate(_make_offer_payload(url=google_url))

    with pytest.raises(ValidationError):
        ProductOffer.model_validate(
            _make_offer_payload(url=google_url),
            context={"merchant_attribution": None},
        )

    with pytest.raises(ValidationError):
        ProductOffer.model_validate(
            _make_offer_payload(url=google_url),
            context={"merchant_attribution": "Unknown Seller"},
        )

    with pytest.raises(ValidationError):
        ProductOffer.model_validate(
            _make_offer_payload(url=google_url),
            context={"merchant_attribution": "Amazon.sa"},
        )

    with pytest.raises(ValidationError):
        ProductOffer.model_validate(
            _make_offer_payload(url="https://www.google.com.sa/shopping/product/123"),
            context={"merchant_attribution": "Amazon.eg"},
        )

    for bad_google_url in (
        "https://www.google.com/search?q=iphone",
        "https://www.google.com/shopping-evil/product/123",
        "https://www.google.com/shopping/../search?q=iphone",
    ):
        with pytest.raises(ValidationError):
            ProductOffer.model_validate(
                _make_offer_payload(url=bad_google_url),
                context={"merchant_attribution": "Amazon.eg"},
            )

    attributed_offer = ProductOffer.model_validate(
        _make_offer_payload(url=google_url),
        context={"merchant_attribution": "Amazon.eg"},
    )
    offer_json = attributed_offer.model_dump_json()
    with pytest.raises(ValidationError):
        ProductOffer.model_validate_json(offer_json)

    cached_payload = CatalogSearchResult(
        offers=[attributed_offer],
        source_mode=CatalogSourceMode.LIVE,
        cache_hit=False,
    ).model_dump_json()
    with pytest.raises(ValidationError):
        CatalogSearchResult.model_validate_json(cached_payload)
    with pytest.raises(ValidationError):
        CatalogSearchResult.model_validate_json(
            cached_payload,
            context={"allow_verified_google_shopping_from_cache": "yes"},
        )
    with pytest.raises(ValidationError):
        CatalogSearchResult.model_validate_json(
            cached_payload,
            context={
                "allow_verified_google_shopping_from_cache": True,
                "merchant_attribution": "ThirdParty",
            },
        )

    restored = CatalogSearchResult.model_validate_json(
        cached_payload,
        context={"allow_verified_google_shopping_from_cache": True},
    )
    assert restored.offers[0].url == google_url

    ranked_restored = RankedOffer(
        rank=1,
        offer=restored.offers[0],
        value_score=88.5,
        price_norm=0.75,
        bayesian_rating=4.5,
    )
    assert ranked_restored.offer.url == google_url

    tampered_search_json = cached_payload.replace("/shopping/product/123", "/search?q=iphone")
    with pytest.raises(ValidationError):
        CatalogSearchResult.model_validate_json(tampered_search_json)
    with pytest.raises(ValidationError):
        CatalogSearchResult.model_validate_json(
            tampered_search_json,
            context={"allow_verified_google_shopping_from_cache": True},
        )


def test_search_intent_validation_edge_cases() -> None:
    """T3.2 — SearchIntent separates ar/en, folds Arabic orthography, and hashes punctuation."""
    for bad_query in ("", "   "):
        with pytest.raises(ValidationError):
            SearchIntent(query=bad_query, country=CountryCode.EG)

    max_allowed = SearchIntent(
        query="AirPods", country=CountryCode.SA, max_budget=Decimal("10000000.00")
    )
    assert max_allowed.max_budget == Decimal("10000000.00")

    for bad_budget in (
        Decimal("0"),
        Decimal("-50"),
        Decimal("0.001"),
        Decimal("10000000.01"),
        Decimal("1e50"),
    ):
        with pytest.raises(ValidationError):
            SearchIntent(query="AirPods", country=CountryCode.SA, max_budget=bad_budget)

    for bad_rating in (-0.1, 5.1):
        with pytest.raises(ValidationError):
            SearchIntent(query="AirPods", country=CountryCode.AE, min_rating=bad_rating)

    ar_v1 = SearchIntent(
        query="  سَمَاعَةُ: أنْكَر؟! ",
        country=CountryCode.EG,
        store=StoreFilter.NOON,
        language="ar",
    )
    ar_v2 = SearchIntent(
        query="سماعه انكر",
        country=CountryCode.EG,
        store=StoreFilter.NOON,
        language="ar",
    )
    assert ar_v1.catalog_cache_key() == ar_v2.catalog_cache_key()
    assert ar_v1.normalized_cache_key() == ar_v2.normalized_cache_key()

    en_same_query = SearchIntent(
        query="سماعه انكر",
        country=CountryCode.EG,
        store=StoreFilter.NOON,
        language="en",
    )
    assert en_same_query.catalog_cache_key() != ar_v2.catalog_cache_key()
    assert en_same_query.normalized_cache_key() != ar_v2.normalized_cache_key()

    punct_a = SearchIntent(query="...", country=CountryCode.EG).catalog_cache_key()
    punct_b = SearchIntent(query="---", country=CountryCode.EG).catalog_cache_key()
    assert punct_a.startswith("eg:both:ar:q-")
    assert punct_a != punct_b


def test_phase2_models_reject_invalid_bounds() -> None:
    """T3.3 — Phase 2 domain models reject invalid bounds and extra fields."""
    valid_msg = LLMMessage(role="user", content="hello")
    with pytest.raises(ValidationError):
        LLMRequest(messages=())
    with pytest.raises(ValidationError):
        LLMRequest(messages=(valid_msg,), max_tokens=0)
    with pytest.raises(ValidationError):
        LLMRequest(messages=(valid_msg,), max_tokens=1025)
    with pytest.raises(ValidationError):
        LLMRequest(messages=(valid_msg,), temperature=1.1)
    with pytest.raises(ValidationError):
        TurnTelemetry(llm_calls=3)
    with pytest.raises(ValidationError):
        TurnTelemetry(llm_calls=-1)
    with pytest.raises(ValidationError):
        SessionState(session_id="   ")

    with pytest.raises(ValidationError):
        LLMMessage(role="user", content="hi", extra_field="bad")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        LLMRequest(messages=(valid_msg,), extra_field="bad")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        LLMResponse(
            content="ok",
            provider="gemini",
            model="m",
            extra_field="bad",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        SessionTurn(
            role="user",
            content="hi",
            created_at_iso="2026-11-15T12:00:00Z",
            extra_field="bad",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        TurnTelemetry(extra_field="bad")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        ChatTurnResult(
            session_id="s1",
            status=TurnStatus.OK,
            reply="ok",
            action=TurnAction.SEARCH,
            telemetry=TurnTelemetry(),
            extra_field="bad",  # type: ignore[call-arg]
        )


def test_ranked_offer_rejects_out_of_bounds() -> None:
    """T3.10 — RankedOffer and RankingResult reject out-of-range scores, ranks, and counts."""
    offer = ProductOffer.model_validate(_make_offer_payload())
    for bad_rank in (0, 4):
        with pytest.raises(ValidationError):
            RankedOffer(
                rank=bad_rank,
                offer=offer,
                value_score=80.0,
                price_norm=0.5,
                bayesian_rating=4.2,
            )

    for field_name, bad_val in (
        ("value_score", -0.1),
        ("value_score", 100.1),
        ("price_norm", -0.01),
        ("price_norm", 1.01),
        ("bayesian_rating", -0.1),
        ("bayesian_rating", 5.01),
    ):
        kwargs: dict[str, object] = {
            "rank": 1,
            "offer": offer,
            "value_score": 80.0,
            "price_norm": 0.5,
            "bayesian_rating": 4.2,
        }
        kwargs[field_name] = bad_val
        with pytest.raises(ValidationError):
            RankedOffer(**kwargs)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        RankingResult(
            ranked_offers=[],
            total_candidates=-1,
            filtered_accessories_count=0,
            filtered_outliers_count=0,
            degraded_fewer_than_k=True,
        )


def test_env_example_and_pii_exclusion() -> None:
    """T3.11 — .env.example has zero secrets, .gitignore ignores secrets/caches, no PII."""
    env_example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    for secret_key in (
        "SERPER_API_KEY",
        "REDIS_URL",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "LLM_CUSTOM_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ):
        matching_lines = [
            line.strip()
            for line in env_example.splitlines()
            if line.strip().startswith(f"{secret_key}=")
        ]
        assert len(matching_lines) == 1
        assert matching_lines[0] == f"{secret_key}="

    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (
        ".env",
        ".env.*",
        "!.env.example",
        "__pycache__/",
        "*.py[cod]",
        ".venv/",
        "*.db",
        ".pytest_cache/",
        ".ruff_cache/",
        ".mypy_cache/",
        "*.egg-info/",
    ):
        assert pattern in gitignore

    pii_and_payment_fields = {
        "card_number",
        "cvv",
        "expiry",
        "iban",
        "password",
        "email",
        "phone",
        "ssn",
        "national_id",
        "passport",
        "address",
    }
    assert set(ProductOffer.model_fields.keys()).isdisjoint(pii_and_payment_fields)
    assert set(SearchIntent.model_fields.keys()).isdisjoint(pii_and_payment_fields)


def test_app_settings_freshness_versioning_and_product_offer_fetched_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.2/T1.7 — Freshness settings validation and ProductOffer.fetched_at UTC rules."""
    monkeypatch.setenv("SALE_MODE", "true  # black friday")
    monkeypatch.setenv("SALE_MODE_CACHE_TTL_SECONDS", "600  # 10m")
    monkeypatch.setenv("CATALOG_VERSION", "2026-04-01  # seasonal")
    monkeypatch.setenv("RESPONSE_CACHE_ENABLED", "false  # disable l2")
    sale_settings = AppSettings(_env_file=None)
    assert sale_settings.sale_mode is True
    assert sale_settings.sale_mode_cache_ttl_seconds == 600
    assert sale_settings.effective_cache_ttl_seconds == 600
    assert sale_settings.catalog_version == "2026-04-01"
    assert sale_settings.response_cache_enabled is False

    # Base cache_ttl_seconds lower than sale_mode_cache_ttl_seconds caps effective TTL via min().
    capped = AppSettings(_env_file=None, cache_ttl_seconds=300, sale_mode=True)
    assert capped.effective_cache_ttl_seconds == 300

    for bad_version in ("", "bad/version", "bad version", "x" * 33):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, catalog_version=bad_version)

    # ProductOffer.fetched_at defaults to None, converts aware offsets to UTC, rejects naive/epoch.
    base_kwargs: dict[str, object] = {
        "offer_id": "offer-utc-1",
        "title": "Anker Soundcore R50i",
        "price": Decimal("999.00"),
        "currency": CurrencyCode.EGP,
        "store": StoreId.NOON,
        "country": CountryCode.EG,
        "url": "https://www.noon.com/egypt-en/anker/p/",
    }
    offer_none = ProductOffer(**base_kwargs)  # type: ignore[arg-type]
    assert offer_none.fetched_at is None

    cairo_tz = UTC if False else datetime.fromisoformat("2026-06-01T14:30:00+02:00").tzinfo
    aware_non_utc = datetime(2026, 6, 1, 14, 30, tzinfo=cairo_tz)
    offer_aware = ProductOffer(**base_kwargs, fetched_at=aware_non_utc)  # type: ignore[arg-type]
    assert offer_aware.fetched_at == datetime(2026, 6, 1, 12, 30, tzinfo=UTC)
    assert offer_aware.fetched_at is not None and offer_aware.fetched_at.tzinfo == UTC

    offer_iso = ProductOffer(**base_kwargs, fetched_at="2026-06-01T12:30:00Z")  # type: ignore[arg-type]
    assert offer_iso.fetched_at == datetime(2026, 6, 1, 12, 30, tzinfo=UTC)
    restored = ProductOffer.model_validate_json(offer_iso.model_dump_json())
    assert restored.fetched_at == datetime(2026, 6, 1, 12, 30, tzinfo=UTC)

    for bad_ts in (
        datetime(2026, 6, 1, 12, 30),  # naive datetime
        "2026-06-01T12:30:00",  # naive ISO string
        "2026-06-01",  # date-only string
        1780317000,  # integer epoch
        "not-a-timestamp",
    ):
        with pytest.raises(ValidationError):
            ProductOffer(**base_kwargs, fetched_at=bad_ts)  # type: ignore[arg-type]

    # Legacy payloads lacking fetched_at, cache_layer, or trace versions remain valid.
    legacy_offer_json = offer_none.model_dump_json(exclude={"fetched_at"})
    assert ProductOffer.model_validate_json(legacy_offer_json).fetched_at is None
    assert TurnTelemetry.model_validate({"llm_calls": 1}).cache_layer is None
    assert (
        TurnTraceRecord.model_validate(
            {
                "request_id": "req-legacy",
                "session_id": "sess-legacy",
                "user_input": "hello",
                "action": TurnAction.CLARIFY,
                "status": TurnStatus.CLARIFY,
                "language": "en",
                "country": CountryCode.EG,
            }
        ).prompt_version
        is None
    )
    assert timedelta(seconds=1).total_seconds() == 1.0


def test_distributed_lock_settings_bounds_and_domain_exports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.1/T1.6 — distributed_lock_* settings validation, .env.example, and domain exports."""
    assert issubclass(DistributedLockError, DomainError)
    assert hasattr(DistributedLock, "acquire")
    assert hasattr(DistributedLock, "release")
    assert hasattr(DistributedLock, "aclose")

    monkeypatch.setenv("DISTRIBUTED_LOCK_ENABLED", "false  # off")
    monkeypatch.setenv("DISTRIBUTED_LOCK_TTL_MS", "5000  # 5s")
    monkeypatch.setenv("DISTRIBUTED_LOCK_POLL_INTERVAL_MS", "100  # 100ms")
    monkeypatch.setenv("DISTRIBUTED_LOCK_OPERATION_TIMEOUT_SECONDS", "0.5  # 500ms")
    monkeypatch.setenv("DISTRIBUTED_LOCK_REDIS_COOLDOWN_SECONDS", "45.0  # cooldown")
    monkeypatch.setenv("DISTRIBUTED_LOCK_KEY_PREFIX", "custom:lock:catalog:  # trimmed")

    parsed = AppSettings(_env_file=None)
    assert parsed.distributed_lock_enabled is False
    assert parsed.distributed_lock_ttl_ms == 5000
    assert parsed.distributed_lock_poll_interval_ms == 100
    assert parsed.distributed_lock_operation_timeout_seconds == 0.5
    assert parsed.distributed_lock_redis_cooldown_seconds == 45.0
    assert parsed.distributed_lock_key_prefix == "custom:lock:catalog"

    for bad_ttl in (499, 10001):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, distributed_lock_ttl_ms=bad_ttl)
    for bad_poll in (9, 501):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, distributed_lock_poll_interval_ms=bad_poll)
    for bad_op_timeout in (0.0, -0.1, 1.01, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, distributed_lock_operation_timeout_seconds=bad_op_timeout)
    for bad_cooldown in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, distributed_lock_redis_cooldown_seconds=bad_cooldown)
    for bad_prefix in ("", "   ", "# comment only", ":::"):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, distributed_lock_key_prefix=bad_prefix)

    env_example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    for expected_line in (
        "DISTRIBUTED_LOCK_ENABLED=true",
        "DISTRIBUTED_LOCK_TTL_MS=3500",
        "DISTRIBUTED_LOCK_POLL_INTERVAL_MS=50",
        "DISTRIBUTED_LOCK_OPERATION_TIMEOUT_SECONDS=0.25",
        "DISTRIBUTED_LOCK_REDIS_COOLDOWN_SECONDS=30.0",
        "DISTRIBUTED_LOCK_KEY_PREFIX=commerce_ai:lock:catalog",
    ):
        assert expected_line in env_example


async def test_f04_app_settings_hides_inputs_and_scrubs_startup_and_warm_cache_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-01 / F-04 — ValidationError, warm_cache stderr, and create_app hide raw secrets."""
    from commerce_ai.main import create_app
    from commerce_ai.ops.warm_cache import run_warm_cache

    assert AppSettings.model_config.get("hide_input_in_errors") is True

    synth_lf_pass = "SYNTH_LF_PASS_88"
    synth_short_signing = "SYNTH_SHORT_SIGNING_SECRET_99"
    synth_serper_key = "SYNTH_OPAQUE_WARM_SERPER_99"

    with pytest.raises(ValidationError) as lf_exc:
        AppSettings(
            _env_file=None,
            langfuse_host=f"https://user:{synth_lf_pass}@lf.example.invalid",
        )
    assert synth_lf_pass not in str(lf_exc.value)
    assert synth_lf_pass not in repr(lf_exc.value)

    with pytest.raises(ValidationError) as prod_exc:
        AppSettings(
            _env_file=None,
            app_env="production",
            session_signing_secret=SecretStr(synth_short_signing),
        )
    assert synth_short_signing not in str(prod_exc.value)
    assert "HORT_SIGNING_SECRET_99" not in str(prod_exc.value)

    monkeypatch.setenv("LANGFUSE_HOST", f"https://user:{synth_lf_pass}@lf.example.invalid")
    monkeypatch.setenv("SERPER_API_KEY", synth_serper_key)

    out = io.StringIO()
    err = io.StringIO()
    rc = await run_warm_cache(["--market", "eg", "--top", "1"], stdout=out, stderr=err)
    assert rc == 2
    assert "ERROR:" in err.getvalue()
    assert synth_lf_pass not in err.getvalue()
    assert synth_serper_key not in err.getvalue()

    with pytest.raises(ValueError) as app_exc:
        create_app()
    formatted_app_tb = "".join(
        traceback.format_exception(
            type(app_exc.value),
            app_exc.value,
            app_exc.value.__traceback__,
        )
    )
    assert app_exc.value.__cause__ is None
    assert app_exc.value.__suppress_context__ is True
    assert synth_lf_pass not in str(app_exc.value)
    assert synth_lf_pass not in formatted_app_tb

    # Even if a validator or settings init raises a raw ValueError containing an env secret,
    # create_app scrubs it and breaks __context__ via `raise ... from None`.
    def _boom_settings() -> AppSettings:
        raise ValueError(f"bad config https://u:{synth_lf_pass}@lf.invalid raw={synth_serper_key}")

    monkeypatch.setattr("commerce_ai.main.AppSettings", _boom_settings)
    with pytest.raises(ValueError) as wrapped_exc:
        create_app()
    wrapped_tb = "".join(
        traceback.format_exception(
            type(wrapped_exc.value),
            wrapped_exc.value,
            wrapped_exc.value.__traceback__,
        )
    )
    assert wrapped_exc.value.__cause__ is None
    assert wrapped_exc.value.__suppress_context__ is True
    assert synth_lf_pass not in wrapped_tb
    assert synth_serper_key not in wrapped_tb


def test_f04_f05_scrub_regex_gaps_and_redis_username_token() -> None:
    """INV-01 / P1 — Scrub query keys, Basic auth, JSON-quoted KV, and Redis username tokens."""
    # 1. Query keys: key=, sslpassword, X-Amz-Signature
    url_with_queries = (
        "https://api.example.invalid/v1/search"
        "?key=SYNTH_GEMINI_QKEY_11&sslpassword=SYNTH_PG_SSLPW_22"
        "&X-Amz-Signature=SYNTH_AMZ_SIG_33&q=earbuds"
    )
    redacted_url = redact_url_password(url_with_queries)
    assert redacted_url is not None
    for secret in ("SYNTH_GEMINI_QKEY_11", "SYNTH_PG_SSLPW_22", "SYNTH_AMZ_SIG_33"):
        assert secret not in redacted_url
    assert "key=***" in redacted_url
    assert "sslpassword=***" in redacted_url
    assert "X-Amz-Signature=***" in redacted_url
    assert "q=earbuds" in redacted_url

    rel_scrubbed = scrub_sensitive_text(
        "GET /v1beta/models/gemini:generateContent"
        "?key=SYNTH_REL_KEY_12&X-Amz-Signature=SYNTH_SIG_13"
    )
    assert "SYNTH_REL_KEY_12" not in rel_scrubbed
    assert "SYNTH_SIG_13" not in rel_scrubbed

    # 2. Basic <b64> (both padded and unpadded, with and without Authorization header)
    b64_padded = base64.b64encode(b"pk-lf-synth:sk-lf-synth").decode("ascii")
    b64_unpadded = base64.b64encode(b"user:pass").decode("ascii")  # dXNlcjpwYXNz
    basic_scrubbed = scrub_sensitive_text(
        f"Authorization: Basic {b64_padded} ; header Basic {b64_unpadded}"
    )
    assert b64_padded not in basic_scrubbed
    assert b64_unpadded not in basic_scrubbed
    assert "Basic ***" in basic_scrubbed

    # Normal shopping prose starting with "Basic" must not be corrupted.
    assert scrub_sensitive_text("Basic wireless earbuds") == "Basic wireless earbuds"
    assert scrub_sensitive_text("Basic BluetoothPro headset") == "Basic BluetoothPro headset"

    # 3. JSON-quoted and escaped KV secrets preserve valid JSON structure
    raw_json_blob = json.dumps(
        {
            "api_key": "SYNTH_JSON_APIKEY_55",
            "password": "SYNTH_JSON_PW_66",
            "sslpassword": "SYNTH_JSON_SSLPW_77",
            "query": "anker earbuds",
        }
    )
    scrubbed_json_blob = scrub_sensitive_text(raw_json_blob)
    for secret in ("SYNTH_JSON_APIKEY_55", "SYNTH_JSON_PW_66", "SYNTH_JSON_SSLPW_77"):
        assert secret not in scrubbed_json_blob
    parsed_blob = json.loads(scrubbed_json_blob)
    assert parsed_blob["api_key"] == "***"
    assert parsed_blob["password"] == "***"
    assert parsed_blob["sslpassword"] == "***"
    assert parsed_blob["query"] == "anker earbuds"

    escaped_json_text = r"upstream payload {\"api_key\": \"SYNTH_ESC_APIKEY_88\"}"
    scrubbed_escaped = scrub_sensitive_text(escaped_json_text)
    assert "SYNTH_ESC_APIKEY_88" not in scrubbed_escaped

    # 4. Redis username-slot token (redis://TOKEN@h and rediss://TOKEN@h)
    redis_token = "SYNTH_REDIS_USER_TOKEN_77"
    redis_url = f"redis://{redis_token}@redis.internal:6379/0"
    rediss_url = f"rediss://{redis_token}@upstash.invalid:6379/0"
    assert redact_url_password(redis_url) == "redis://***@redis.internal:6379/0"
    assert redact_url_password(rediss_url) == "rediss://***@upstash.invalid:6379/0"
    assert (
        redact_url_password("redis://default@redis.internal:6379/0")
        == "redis://default@redis.internal:6379/0"
    )
    badport_token_url = f"redis://{redis_token}@redis.internal:badport/0"
    badport_redacted = redact_url_password(badport_token_url)
    assert badport_redacted is not None
    assert redis_token not in badport_redacted

    redis_settings = AppSettings(_env_file=None, redis_url=redis_url)
    assert redis_token in collect_settings_secrets(redis_settings)
    assert redis_token not in repr(redis_settings)
    assert redis_token not in scrub_sensitive_text(
        f"standalone token leak {redis_token}",
        settings=redis_settings,
    )

    default_user_settings = AppSettings(
        _env_file=None,
        redis_url="redis://default@redis.internal:6379/0",
    )
    assert "default" not in collect_settings_secrets(default_user_settings)

    # Short plain ACL Redis username (< 16 chars) is not treated as an opaque token.
    acl_user_url = "redis://app@redis.internal:6379/0"
    assert redact_url_password(acl_user_url) == acl_user_url
    acl_user_settings = AppSettings(_env_file=None, redis_url=acl_user_url)
    assert "app" not in collect_settings_secrets(acl_user_settings)
    assert (
        scrub_sensitive_text("app status healthy", settings=acl_user_settings)
        == "app status healthy"
    )

    # Short secrets (< 8 chars) skip bare exact replacement while still scrubbing URL/KV forms.
    short_secret_settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("true"),
        groq_api_key=SecretStr("123"),
        database_url="postgresql+asyncpg://commerce:true@db.internal:5432/commerce_ai",
    )
    assert (
        scrub_sensitive_text(
            '{"event": "chat_turn_completed", "degraded": true, "tokens_in": 123}',
            settings=short_secret_settings,
        )
        == '{"event": "chat_turn_completed", "degraded": true, "tokens_in": 123}'
    )
    short_kv_url_scrubbed = scrub_sensitive_text(
        "url=postgresql+asyncpg://commerce:true@db.internal:5432/commerce_ai "
        "password=true token=123",
        settings=short_secret_settings,
    )
    assert "commerce:***@db.internal:5432/commerce_ai" in short_kv_url_scrubbed
    assert "password=***" in short_kv_url_scrubbed
    assert "token=***" in short_kv_url_scrubbed


def test_f06_staging_and_production_validators_telemetry_hmac_and_serper_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-06 / F-57 — Strict staging/production config validators, telemetry_hmac_key, serper."""
    from commerce_ai.config.settings import collect_env_secrets

    valid_secret = SecretStr("prod-valid-signing-secret-32-bytes!!")
    valid_pg = "postgresql+asyncpg://commerce:pgsecret99@db.internal:5432/commerce_ai"
    valid_redis = "redis://:redissecret99@redis.internal:6379/0"
    valid_cors = ["https://shop.example.com"]

    # 1. telemetry_hmac_key cleaning, secret collection, masking, and scrubbing
    hmac_secret = "SYNTH_TELEMETRY_HMAC_KEY_99887766"
    monkeypatch.setenv("TELEMETRY_HMAC_KEY", f"{hmac_secret}  # inline note")
    monkeypatch.setenv("SERPER_NUM_RESULTS", "25  # custom page size")
    env_secrets = collect_env_secrets()
    assert hmac_secret in env_secrets

    env_loaded = AppSettings(_env_file=None)
    assert env_loaded.telemetry_hmac_key is not None
    assert env_loaded.telemetry_hmac_key.get_secret_value() == hmac_secret
    assert env_loaded.serper_num_results == 25
    assert hmac_secret in collect_settings_secrets(env_loaded)
    assert hmac_secret not in repr(env_loaded)
    assert hmac_secret not in str(env_loaded)
    assert hmac_secret not in env_loaded.model_dump_json()
    assert env_loaded.safe_summary()["telemetry_hmac_key"] == "***"
    assert env_loaded.safe_summary()["serper_num_results"] == 25
    assert hmac_secret not in json.dumps(env_loaded.safe_summary())
    scrubbed_hmac = scrub_sensitive_text(
        f"telemetry_hmac_key={hmac_secret} raw={hmac_secret}",
        settings=env_loaded,
    )
    assert hmac_secret not in scrubbed_hmac

    monkeypatch.setenv("TELEMETRY_HMAC_KEY", "   # blank comment")
    monkeypatch.delenv("SERPER_NUM_RESULTS", raising=False)
    blank_hmac = AppSettings(_env_file=None)
    assert blank_hmac.telemetry_hmac_key is None
    assert blank_hmac.serper_num_results == 10

    # 2. serper_num_results bounds [10, 40]
    assert AppSettings(_env_file=None, serper_num_results=10).serper_num_results == 10
    assert AppSettings(_env_file=None, serper_num_results=40).serper_num_results == 40
    for bad_num in (9, 41, 0, -5):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, serper_num_results=bad_num)

    # 3. staging requires >= 32 UTF-8 byte session_signing_secret without leaking secret on error
    with pytest.raises(ValidationError, match="session_signing_secret"):
        AppSettings(_env_file=None, app_env="staging")

    short_staging_secret = "SYNTH_SHORT_STAGING_KEY_12345"
    with pytest.raises(ValidationError, match="32 bytes") as staging_exc:
        AppSettings(
            _env_file=None,
            app_env="staging",
            session_signing_secret=SecretStr(short_staging_secret),
        )
    assert short_staging_secret not in str(staging_exc.value)

    staging_ok = AppSettings(
        _env_file=None,
        app_env="staging",
        session_signing_secret=valid_secret,
    )
    assert staging_ok.app_env == "staging"

    # 4. production requires explicit prod modes (F-68), API keys, asyncpg PG, Redis & safe CORS
    prod_base: dict[str, Any] = {
        "_env_file": None,
        "app_env": "production",
        "catalog_mode": "serper",
        "llm_mode": "live",
        "observability_mode": "noop",
        "serper_api_key": SecretStr("prod-serper-key-99"),
        "groq_api_key": SecretStr("prod-groq-key-99"),
        "session_signing_secret": valid_secret,
        "database_url": valid_pg,
        "redis_url": valid_redis,
        "cors_allowed_origins": valid_cors,
    }
    prod_ok = AppSettings(**prod_base)
    assert prod_ok.app_env == "production"

    # Rejects default SQLite and non-asyncpg database_url in production without leaking creds
    for bad_db in (
        "sqlite+aiosqlite:///./commerce_ai.db",
        "postgresql://commerce:pgsecret99@db.internal:5432/commerce_ai",
    ):
        with pytest.raises(ValidationError, match="postgresql\\+asyncpg") as db_exc:
            AppSettings(**{**prod_base, "database_url": bad_db})
        assert "pgsecret99" not in str(db_exc.value)

    # Rejects unset/blank redis_url in production
    for bad_redis in (None, "   "):
        with pytest.raises(ValidationError, match="redis_url"):
            AppSettings(**{**prod_base, "redis_url": bad_redis})

    # Rejects default localhost CORS, wildcards, 127.0.0.1, [::1], and mixed bad origins
    prod_no_cors = {k: v for k, v in prod_base.items() if k != "cors_allowed_origins"}
    with pytest.raises(ValidationError, match="cors_allowed_origins"):
        AppSettings(**prod_no_cors)

    for bad_origins in (
        ["*"],
        ["https://*.example.com"],
        ["http://localhost:3000"],
        ["https://localhost"],
        ["http://sub.localhost:8080"],
        ["http://127.0.0.1:3000"],
        ["https://127.0.0.1"],
        ["http://[::1]:3000"],
        ["[::1]"],
        ["https://shop.example.com", "http://localhost:3000"],
    ):
        with pytest.raises(ValidationError, match="cors_allowed_origins"):
            AppSettings(**{**prod_base, "cors_allowed_origins": bad_origins})


def test_w1b_f68_f45_f64_f24_f98_f63_settings_validators_and_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-68/F-45/F-64/F-24/F-98/F-63/F-97 — Prod modes, SCORING__*, lock TTL, secret redaction."""
    from commerce_ai.config.settings import collect_env_secrets

    valid_prod: dict[str, Any] = {
        "_env_file": None,
        "app_env": "production",
        "catalog_mode": "serper",
        "llm_mode": "live",
        "observability_mode": "langfuse",
        "serper_api_key": SecretStr("prod-serper-key-01"),
        "groq_api_key": SecretStr("prod-groq-key-01"),
        "langfuse_public_key": SecretStr("pk-lf-prod-01"),
        "langfuse_secret_key": SecretStr("sk-lf-prod-01"),
        "session_signing_secret": SecretStr("prod-valid-signing-secret-32-bytes!!"),
        "database_url": "postgresql+asyncpg://commerce:pgsecret@db.internal:5432/commerce_ai",
        "redis_url": "redis://:redissecret@redis.internal:6379/0",
        "cors_allowed_origins": ["https://shop.example.com"],
    }
    prod_langfuse = AppSettings(**valid_prod)
    assert prod_langfuse.catalog_mode == "serper"
    assert prod_langfuse.llm_mode == "live"
    assert prod_langfuse.observability_mode == "langfuse"

    # F-68: production rejects auto/seed catalog, auto/fake llm, auto observability, & blank keys.
    for bad_catalog in ("auto", "seed"):
        with pytest.raises(ValidationError, match="catalog_mode"):
            AppSettings(**{**valid_prod, "catalog_mode": bad_catalog})
    for bad_llm in ("auto", "fake"):
        with pytest.raises(ValidationError, match="llm_mode"):
            AppSettings(**{**valid_prod, "llm_mode": bad_llm})
    with pytest.raises(ValidationError, match="observability_mode"):
        AppSettings(**{**valid_prod, "observability_mode": "auto"})
    with pytest.raises(ValidationError, match="serper_api_key"):
        AppSettings(**{**valid_prod, "serper_api_key": None})
    with pytest.raises(ValidationError, match="groq_api_key"):
        AppSettings(**{**valid_prod, "groq_api_key": None})
    with pytest.raises(ValidationError, match="gemini_api_key"):
        AppSettings(
            **{
                **valid_prod,
                "llm_primary_model": "gemini/gemini-2.5-flash-lite",
                "gemini_api_key": None,
            }
        )
    with pytest.raises(ValidationError, match="langfuse_public_key"):
        AppSettings(**{**valid_prod, "langfuse_secret_key": None})

    # Explicit observability_mode="noop" is allowed in production without Langfuse keys.
    prod_noop = AppSettings(
        **{
            **valid_prod,
            "observability_mode": "noop",
            "langfuse_public_key": None,
            "langfuse_secret_key": None,
        }
    )
    assert prod_noop.observability_mode == "noop"

    # F-45: SCORING__* nested env vars and deterministic scoring_fingerprint.
    base_fp = AppSettings(_env_file=None).scoring_fingerprint
    assert base_fp == AppSettings(_env_file=None).scoring_fingerprint
    monkeypatch.setenv("SCORING__PRICE_WEIGHT", "0.70")
    monkeypatch.setenv("SCORING__RATING_WEIGHT", "0.30")
    monkeypatch.setenv("SCORING__BAYESIAN_PRIOR_COUNT", "40")
    tuned = AppSettings(_env_file=None)
    assert tuned.scoring.price_weight == 0.70
    assert tuned.scoring.rating_weight == 0.30
    assert tuned.scoring.bayesian_prior_count == 40
    assert tuned.scoring_fingerprint != base_fp
    monkeypatch.delenv("SCORING__PRICE_WEIGHT")
    monkeypatch.delenv("SCORING__RATING_WEIGHT")
    monkeypatch.delenv("SCORING__BAYESIAN_PRIOR_COUNT")

    # F-64: distributed_lock_ttl_ms must be >= int(serper_timeout_seconds * 1000).
    exact_boundary = AppSettings(
        _env_file=None,
        serper_timeout_seconds=2.2,
        distributed_lock_ttl_ms=2200,
    )
    assert exact_boundary.distributed_lock_ttl_ms == 2200
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(
            _env_file=None,
            serper_timeout_seconds=2.2,
            distributed_lock_ttl_ms=2199,
        )
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(
            _env_file=None,
            serper_timeout_seconds=2.2,
            distributed_lock_ttl_ms=2000,
        )
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(
            _env_file=None,
            serper_timeout_seconds=4.0,
            distributed_lock_ttl_ms=3500,
        )

    # F-24 & F-98: previous signing secret & beta invite codes redacted in summary/secrets/scrub.
    prev_secret = "SYNTH_PREV_SESSION_SIGNING_SECRET_32B!!"
    invite_a = "BETA-INVITE-ALPHA-99"
    invite_b = "BETA-INVITE-BRAVO-88"
    monkeypatch.setenv("SESSION_SIGNING_PREVIOUS_SECRET", prev_secret)
    monkeypatch.setenv("BETA_INVITE_CODES", f"{invite_a}, {invite_b}")
    monkeypatch.setenv("BETA_ACCESS_ENABLED", "true  # closed beta")
    monkeypatch.setenv("LANGFUSE_SAMPLE_RATE", "0.25  # 25% sampling")
    monkeypatch.setenv("APP_RELEASE", "0.1.0-rc3+build1  # release")

    env_secrets = collect_env_secrets()
    assert prev_secret in env_secrets
    assert invite_a in env_secrets
    assert invite_b in env_secrets

    wave_settings = AppSettings(_env_file=None)
    assert wave_settings.beta_access_enabled is True
    assert wave_settings.langfuse_sample_rate == 0.25
    assert wave_settings.app_release == "0.1.0-rc3+build1"
    secret_vals = wave_settings.secret_values()
    assert prev_secret in secret_vals
    assert invite_a in secret_vals
    assert invite_b in secret_vals
    summary = wave_settings.safe_summary()
    assert summary["session_signing_previous_secret"] == "***"
    assert summary["beta_invite_codes"] == "***"
    assert summary["beta_access_enabled"] is True
    assert summary["langfuse_sample_rate"] == 0.25
    for leak in (prev_secret, invite_a, invite_b):
        assert leak not in repr(wave_settings)
        assert leak not in str(wave_settings)
        assert leak not in wave_settings.model_dump_json()
        assert leak not in json.dumps(summary)
        scrubbed = scrub_sensitive_text(
            f"session_signing_previous_secret={prev_secret} code={invite_a} raw={invite_b}",
            settings=wave_settings,
        )
        assert leak not in scrubbed

    # Beta access enabled with blank/empty codes fails fast; langfuse_sample_rate bounds enforced.
    monkeypatch.delenv("BETA_INVITE_CODES", raising=False)
    monkeypatch.delenv("BETA_ACCESS_ENABLED", raising=False)
    monkeypatch.delenv("SESSION_SIGNING_PREVIOUS_SECRET", raising=False)
    monkeypatch.delenv("LANGFUSE_SAMPLE_RATE", raising=False)
    monkeypatch.delenv("APP_RELEASE", raising=False)
    with pytest.raises(ValidationError, match="beta_invite_codes"):
        AppSettings(_env_file=None, beta_access_enabled=True, beta_invite_codes=None)
    with pytest.raises(ValidationError, match="beta_invite_codes"):
        AppSettings(_env_file=None, beta_access_enabled=True, beta_invite_codes=SecretStr(" , , "))
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, langfuse_sample_rate=-0.01)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, langfuse_sample_rate=1.01)
    with pytest.raises(ValidationError, match="session_signing_previous_secret"):
        AppSettings(
            **{
                **valid_prod,
                "session_signing_previous_secret": SecretStr("too-short-prev"),
            }
        )


async def test_f01_create_app_single_instantiation_in_lifespan_and_non_lifespan_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-01 — Lifespan builds SeedCatalogProvider & workflow once; non-lifespan still works."""
    from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
    from commerce_ai.agent.graph import ShoppingAssistantWorkflow
    from commerce_ai.main import create_app

    seed_inits = 0
    workflow_inits = 0
    orig_seed_init = SeedCatalogProvider.__init__
    orig_wf_init = ShoppingAssistantWorkflow.__init__

    def _counting_seed_init(self: SeedCatalogProvider, *args: object, **kwargs: object) -> None:
        nonlocal seed_inits
        seed_inits += 1
        orig_seed_init(self, *args, **kwargs)  # type: ignore[arg-type]

    def _counting_wf_init(self: ShoppingAssistantWorkflow, *args: object, **kwargs: object) -> None:
        nonlocal workflow_inits
        workflow_inits += 1
        orig_wf_init(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(SeedCatalogProvider, "__init__", _counting_seed_init)
    monkeypatch.setattr(ShoppingAssistantWorkflow, "__init__", _counting_wf_init)

    settings = AppSettings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        catalog_mode="seed",
        llm_mode="fake",
    )

    # 1. Lifespan-managed app: create_app() + lifespan enters -> EXACTLY 1 init each
    app = create_app(settings)
    assert seed_inits == 0
    assert workflow_inits == 0
    async with app.router.lifespan_context(app):
        assert app.state.catalog_provider is not None
        assert isinstance(app.state.workflow, ShoppingAssistantWorkflow)
    assert seed_inits == 1
    assert workflow_inits == 1

    # 2. Non-lifespan ASGI fallback: direct attribute read still initializes lazily once
    seed_inits = 0
    workflow_inits = 0
    fallback_app = create_app(settings)
    assert isinstance(fallback_app.state.workflow, ShoppingAssistantWorkflow)
    assert fallback_app.state.catalog_provider is not None
    assert seed_inits == 1
    assert workflow_inits == 1

    # 3. Cached seed providers in conftest are mutation-isolated across instances (#23)
    p1 = SeedCatalogProvider()
    p2 = SeedCatalogProvider()
    orig_title = p2._datasets[CountryCode.EG].items[0].offer.title
    p1._datasets[CountryCode.EG].items[0].offer.title = "MUTATED_IN_TEST"
    p1._indexed[CountryCode.EG][0].tokens.add("mutated_token_only_p1")
    assert p2._datasets[CountryCode.EG].items[0].offer.title == orig_title
    assert "mutated_token_only_p1" not in p2._indexed[CountryCode.EG][0].tokens


def test_f64_distributed_lock_ttl_autoscale_and_explicit_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-64 — Auto-scale default distributed_lock_ttl_ms when unset; reject explicit under-TTL."""
    monkeypatch.delenv("SERPER_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("DISTRIBUTED_LOCK_TTL_MS", raising=False)

    # 1. Unset distributed_lock_ttl_ms auto-scales safely above raised serper_timeout_seconds.
    scaled = AppSettings(_env_file=None, serper_timeout_seconds=4.0)
    assert 4000 <= scaled.distributed_lock_ttl_ms <= 10000
    assert scaled.distributed_lock_ttl_ms == 5000
    assert scaled.safe_summary()["distributed_lock_ttl_ms"] == 5000

    # 2. Auto-scaling respects the upper le=10000 bound cleanly.
    clamped_near_max = AppSettings(_env_file=None, serper_timeout_seconds=9.5)
    assert clamped_near_max.distributed_lock_ttl_ms == 10000
    clamped_at_max = AppSettings(_env_file=None, serper_timeout_seconds=10.0)
    assert clamped_at_max.distributed_lock_ttl_ms == 10000

    # 3. Timeout exceeding the max lock TTL bound still fails F-64 loudly.
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(_env_file=None, serper_timeout_seconds=10.5)

    # 4. Explicit unsafe distributed_lock_ttl_ms kwargs still raise ValidationError.
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(_env_file=None, serper_timeout_seconds=4.0, distributed_lock_ttl_ms=3500)
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(_env_file=None, serper_timeout_seconds=2.2, distributed_lock_ttl_ms=2000)

    # 5. Real developer .env / env-var workflow: SERPER_TIMEOUT_SECONDS raised without lock TTL.
    dev_env = tmp_path / ".env"
    dev_env.write_text("SERPER_TIMEOUT_SECONDS=4.0\n", encoding="utf-8")
    from_env_file = AppSettings(_env_file=dev_env)
    assert from_env_file.serper_timeout_seconds == 4.0
    assert 4000 <= from_env_file.distributed_lock_ttl_ms <= 10000
    assert from_env_file.distributed_lock_ttl_ms == 5000

    # Explicit DISTRIBUTED_LOCK_TTL_MS in .env (even matching the default 3500) is still rejected.
    unsafe_env = tmp_path / ".env.unsafe"
    unsafe_env.write_text(
        "SERPER_TIMEOUT_SECONDS=4.0\nDISTRIBUTED_LOCK_TTL_MS=3500\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(_env_file=unsafe_env)

    # Same via process environment variables.
    monkeypatch.setenv("SERPER_TIMEOUT_SECONDS", "4.0")
    from_proc_env = AppSettings(_env_file=None)
    assert from_proc_env.distributed_lock_ttl_ms == 5000

    monkeypatch.setenv("DISTRIBUTED_LOCK_TTL_MS", "3500")
    with pytest.raises(ValidationError, match="distributed_lock_ttl_ms"):
        AppSettings(_env_file=None)


def test_openrouter_and_custom_llm_settings_validation_and_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenRouter and custom LLM settings validate URLs, scrub secrets, and enforce prod rules."""
    import logging

    from commerce_ai.adapters.observability.logging import configure_logging
    from commerce_ai.config.settings import collect_env_secrets

    or_key = "sk-or-v1-synth-openrouter-key-9988776655"
    custom_key = "csk-synth-cerebras-key-4433221100"

    monkeypatch.setenv("OPENROUTER_API_KEY", f"{or_key}  # inline note")
    monkeypatch.setenv("LLM_CUSTOM_API_KEY", f"{custom_key}  # cerebras")
    monkeypatch.setenv("LLM_CUSTOM_BASE_URL", "http://localhost:11434/v1/  # local ollama")

    env_secrets = collect_env_secrets()
    assert or_key in env_secrets
    assert custom_key in env_secrets

    loaded = AppSettings(_env_file=None)
    assert loaded.openrouter_api_key is not None
    assert loaded.openrouter_api_key.get_secret_value() == or_key
    assert loaded.llm_custom_api_key is not None
    assert loaded.llm_custom_api_key.get_secret_value() == custom_key
    assert loaded.llm_custom_base_url == "http://localhost:11434/v1"

    summary = loaded.safe_summary()
    assert summary["openrouter_api_key"] == "***"
    assert summary["llm_custom_api_key"] == "***"
    assert summary["llm_custom_base_url"] == "http://localhost:11434/v1"

    # Secrets must never leak via repr, str, dump, scrub, or JSON logs.
    for secret in (or_key, custom_key):
        assert secret in collect_settings_secrets(loaded)
        assert secret not in repr(loaded)
        assert secret not in str(loaded)
        assert secret not in loaded.model_dump_json()
        assert secret not in json.dumps(summary)
        # Prefix-based & KV scrubbing works even without passing settings.
        scrubbed_bare = scrub_sensitive_text(
            f"openrouter_api_key={or_key} llm_custom_api_key={custom_key} raw={secret}"
        )
        assert secret not in scrubbed_bare

    stream = io.StringIO()
    configure_logging(loaded, stream=stream)
    try:
        logging.getLogger("test.openrouter.scrub").info(
            "config dump",
            extra={
                "openrouter_api_key": or_key,
                "llm_custom_api_key": custom_key,
                "raw": f"leaked {or_key} and {custom_key}",
            },
        )
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]
    log_output = stream.getvalue()
    assert or_key not in log_output
    assert custom_key not in log_output

    # Blank / comment-only values normalize to None.
    monkeypatch.setenv("OPENROUTER_API_KEY", "  # blank")
    monkeypatch.setenv("LLM_CUSTOM_API_KEY", "")
    monkeypatch.setenv("LLM_CUSTOM_BASE_URL", "   # empty")
    blank = AppSettings(_env_file=None)
    assert blank.openrouter_api_key is None
    assert blank.llm_custom_api_key is None
    assert blank.llm_custom_base_url is None

    # Invalid llm_custom_base_url rejected without leaking embedded passwords.
    for bad_url in (
        "ftp://api.example.com/v1",
        "https://api.example.com/v1?api_key=secret123",
        "https://api.example.com/v1#frag",
        "https://user:embedPass99@api.example.com/v1",
        "https://api.example.com/v1\nbad",
        "not-a-url",
    ):
        with pytest.raises(ValidationError) as exc_info:
            AppSettings(_env_file=None, llm_custom_base_url=bad_url)
        assert "embedPass99" not in str(exc_info.value)
        assert "secret123" not in str(exc_info.value)

    # Production rules for openrouter and custom providers.
    prod_base: dict[str, Any] = {
        "_env_file": None,
        "app_env": "production",
        "catalog_mode": "serper",
        "llm_mode": "live",
        "observability_mode": "noop",
        "serper_api_key": SecretStr("prod-serper-key-01"),
        "session_signing_secret": SecretStr("prod-valid-signing-secret-32-bytes!!"),
        "database_url": "postgresql+asyncpg://commerce:pgsecret@db.internal:5432/commerce_ai",
        "redis_url": "redis://:redissecret@redis.internal:6379/0",
        "cors_allowed_origins": ["https://shop.example.com"],
    }

    with pytest.raises(ValidationError, match="openrouter_api_key"):
        AppSettings(**{**prod_base, "llm_primary_model": "openrouter/openai/gpt-4o-mini"})

    prod_or = AppSettings(
        **{
            **prod_base,
            "llm_primary_model": "openrouter/openai/gpt-4o-mini",
            "openrouter_api_key": SecretStr(or_key),
        }
    )
    assert prod_or.openrouter_api_key is not None

    with pytest.raises(ValidationError, match="llm_custom_api_key"):
        AppSettings(
            **{
                **prod_base,
                "llm_primary_model": "custom/llama-3.3-70b",
                "llm_custom_base_url": "https://api.cerebras.ai/v1",
            }
        )
    with pytest.raises(ValidationError, match="llm_custom_base_url"):
        AppSettings(
            **{
                **prod_base,
                "llm_primary_model": "custom/llama-3.3-70b",
                "llm_custom_api_key": SecretStr(custom_key),
            }
        )
    for bad_prod_url in (
        "http://api.cerebras.ai/v1",
        "https://localhost:8080/v1",
        "https://127.0.0.1:8080/v1",
    ):
        with pytest.raises(ValidationError, match="llm_custom_base_url"):
            AppSettings(
                **{
                    **prod_base,
                    "llm_primary_model": "custom/llama-3.3-70b",
                    "llm_custom_api_key": SecretStr(custom_key),
                    "llm_custom_base_url": bad_prod_url,
                }
            )
    prod_custom = AppSettings(
        **{
            **prod_base,
            "llm_primary_model": "custom/llama-3.3-70b",
            "llm_custom_api_key": SecretStr(custom_key),
            "llm_custom_base_url": "https://api.cerebras.ai/v1",
        }
    )
    assert prod_custom.llm_custom_base_url == "https://api.cerebras.ai/v1"
