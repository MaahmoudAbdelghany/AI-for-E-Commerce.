"""Offline unit, edge-case & subprocess tests for the pre-sale L1 cache warming CLI."""

from __future__ import annotations

import io
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import (
    CachedCatalogProvider,
    build_l1_catalog_cache_key,
)
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.quota.memory import InMemorySpendLedger
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CatalogProviderError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    SearchIntent,
)
from commerce_ai.domain.ports import (
    CacheStore,
    CatalogProvider,
    DistributedLock,
    SpendLedger,
)
from commerce_ai.ops.warm_cache import main as warm_cache_main
from commerce_ai.ops.warm_cache import run_warm_cache

BACKEND_DIR = Path(__file__).resolve().parents[2]
WARM_INTENTS_DIR = BACKEND_DIR / "src" / "commerce_ai" / "ops" / "warm_intents"


class _ForbiddenTouchProxy:
    """Fails immediately if any method is invoked during dry-run or invalid-input abort."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"Dry-run or early validation must not touch {name}()")


async def test_t1_7_curated_warm_intents_valid_country_consistent_and_deduped(
    tmp_path: Path,
) -> None:
    """T1.7 — Curated eg/sa/ae.json files have 10-100 valid unique intents and --input dedupes."""
    for market_file, expected_country in (
        ("eg.json", CountryCode.EG),
        ("sa.json", CountryCode.SA),
        ("ae.json", CountryCode.AE),
    ):
        path = WARM_INTENTS_DIR / market_file
        assert path.is_file(), f"Missing curated warm intents: {path}"
        entries = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(entries, list)
        assert 10 <= len(entries) <= 100
        seen_keys: set[str] = set()
        for item in entries:
            intent = SearchIntent.model_validate(item)
            assert intent.country == expected_country
            key = build_l1_catalog_cache_key(intent, catalog_version="1")
            assert key not in seen_keys, f"Duplicate L1 key {key} in {market_file}"
            seen_keys.add(key)

    # --market EG --top 4 + --input containing 1 duplicate (with Arabic orthography variant) + 1 new
    custom_file = tmp_path / "extra.json"
    first_eg = json.loads((WARM_INTENTS_DIR / "eg.json").read_text(encoding="utf-8"))[0]
    custom_file.write_text(
        json.dumps(
            [
                {
                    "country": "EG",
                    "query": first_eg["query"],
                    "language": first_eg["language"],
                    "store": first_eg["store"],
                },
                {
                    "country": "EG",
                    "query": "سماعة أبل إيربودز ماكس",
                    "language": "ar",
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out = io.StringIO()
    err = io.StringIO()
    code = await run_warm_cache(
        ["--market", "EG", "--top", "4", "--input", str(custom_file)],
        settings=AppSettings(_env_file=None, catalog_mode="seed", llm_mode="fake"),
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert err.getvalue() == ""
    assert "5 unique intent(s)" in out.getvalue()


async def test_t1_8_warming_dry_run_performs_zero_io_and_prints_plan() -> None:
    """T1.8 — Default dry-run touches zero cache/lock/provider/ledger and prints SALE_MODE TTL."""
    forbidden = _ForbiddenTouchProxy()
    settings = AppSettings(
        _env_file=None,
        sale_mode=True,
        sale_mode_cache_ttl_seconds=600,
        catalog_version="2026-sale",
        serper_cost_per_call_usd=Decimal("0.0005"),
    )
    out = io.StringIO()
    err = io.StringIO()
    code = await run_warm_cache(
        ["--market", "SA", "--top", "6"],
        settings=settings,
        cache_store=cast(CacheStore, forbidden),
        distributed_lock=cast(DistributedLock, forbidden),
        catalog_provider=cast(CatalogProvider, forbidden),
        spend_ledger=cast(SpendLedger, forbidden),
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert err.getvalue() == ""
    output = out.getvalue()
    assert "DRY RUN" in output
    assert "Effective TTL: 600s" in output
    assert "6 unique intent(s)" in output
    assert "$0.003" in output
    assert "l1:live:2026-sale:sa:" in output


async def test_t1_9_warming_cli_invalid_inputs_exit_2_before_io(tmp_path: Path) -> None:
    """T1.9 — Invalid --market, --top, or --input exits 2 before any I/O."""
    forbidden = _ForbiddenTouchProxy()
    base_settings = AppSettings(_env_file=None)

    bad_json_file = tmp_path / "bad.json"
    bad_json_file.write_text("{not valid json", encoding="utf-8")

    bad_obj_file = tmp_path / "obj.json"
    bad_obj_file.write_text('{"query": "test"}', encoding="utf-8")

    too_many_file = tmp_path / "too_many.json"
    too_many_file.write_text(
        json.dumps([{"country": "EG", "query": f"item {i}"} for i in range(501)]),
        encoding="utf-8",
    )

    bad_intent_file = tmp_path / "bad_intent.json"
    bad_intent_file.write_text(json.dumps([{"country": "EG", "query": "   "}]), encoding="utf-8")

    invalid_invocations = [
        ["--market", "US"],
        ["--top", "0"],
        ["--top", "101"],
        ["--refresh-within", "-1"],
        ["--concurrency", "0"],
        ["--concurrency", "33"],
        ["--input", str(tmp_path / "missing.json")],
        ["--input", str(bad_json_file)],
        ["--input", str(bad_obj_file)],
        ["--input", str(too_many_file)],
        ["--input", str(bad_intent_file)],
    ]
    for argv in invalid_invocations:
        out = io.StringIO()
        err = io.StringIO()
        code = await run_warm_cache(
            argv,
            settings=base_settings,
            cache_store=cast(CacheStore, forbidden),
            distributed_lock=cast(DistributedLock, forbidden),
            catalog_provider=cast(CatalogProvider, forbidden),
            spend_ledger=cast(SpendLedger, forbidden),
            stdout=out,
            stderr=err,
        )
        assert code == 2, f"Expected exit 2 for {argv}, got {code}"
        assert "ERROR:" in err.getvalue()


async def test_t2_6_and_t2_7_warming_execute_ttl_skip_warm_and_spend_cap(tmp_path: Path) -> None:
    """T2.6 & T2.7 — --execute uses SALE_MODE TTL, skips warm keys, records spend, stops at cap."""
    seed = SeedCatalogProvider()
    upstream_calls = 0

    class _LiveRecordingProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            nonlocal upstream_calls
            upstream_calls += 1
            seeded = await seed.search_offers(intent)
            return seeded.model_copy(
                update={"source_mode": CatalogSourceMode.LIVE, "billable_credits": 1}
            )

    recorded_ttls: list[int] = []
    cache = InMemoryTTLCache()
    orig_set = cache.set

    async def _recording_set(key: str, value: str, ttl_seconds: int) -> None:
        recorded_ttls.append(ttl_seconds)
        await orig_set(key, value, ttl_seconds)

    cache.set = _recording_set  # type: ignore[method-assign]

    settings = AppSettings(
        _env_file=None,
        sale_mode=True,
        sale_mode_cache_ttl_seconds=600,
        spend_cap_enabled=True,
        daily_spend_cap_usd=Decimal("0.0020"),
        serper_cost_per_call_usd=Decimal("0.0005"),
    )
    cached_provider = CachedCatalogProvider(
        _LiveRecordingProvider(),
        cache,
        ttl_seconds=settings.effective_cache_ttl_seconds,
        catalog_version=settings.catalog_version,
    )
    ledger = InMemorySpendLedger()

    # Pre-warm the 1st EG intent before running --execute on top 3.
    first_intent = SearchIntent.model_validate(
        json.loads((WARM_INTENTS_DIR / "eg.json").read_text(encoding="utf-8"))[0]
    )
    await cached_provider.search_offers(first_intent)
    assert upstream_calls == 1

    out = io.StringIO()
    err = io.StringIO()
    code = await run_warm_cache(
        ["--market", "eg", "--top", "3", "--execute", "--allow-memory"],
        settings=settings,
        cache_store=cache,
        catalog_provider=cached_provider,
        spend_ledger=ledger,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert err.getvalue() == ""
    # Only the 2 cold intents hit upstream; pre-warmed 1st intent skipped at 0 spend.
    assert upstream_calls == 3
    assert all(ttl == 600 for ttl in recorded_ttls)
    summary_out = out.getvalue()
    assert "warmed=2 already_warm=1 failed=0 skipped_by_cap=0" in summary_out
    assert "spend_recorded_usd=$0.001" in summary_out
    assert "effective_ttl=600s" in summary_out

    # T2.7: Run 4 more intents where daily cap ($0.0020) allows only 2 more fetches (spend starts
    # at $0.0010 from the 2 live fetches above), then aborts with exit 3!
    custom_input = tmp_path / "cap_test.json"
    custom_input.write_text(
        json.dumps(
            [
                {"country": "SA", "query": "Anker earbuds", "language": "en"},
                {"country": "SA", "query": "iPhone 15", "language": "en"},
                {"country": "AE", "query": "Anker earbuds", "language": "en"},
                {"country": "AE", "query": "iPhone 15", "language": "en"},
            ]
        ),
        encoding="utf-8",
    )
    out2 = io.StringIO()
    err2 = io.StringIO()
    code2 = await run_warm_cache(
        [
            "--market",
            "eg",
            "--top",
            "1",
            "--input",
            str(custom_input),
            "--execute",
            "--allow-memory",
        ],
        settings=settings,
        cache_store=cache,
        catalog_provider=cached_provider,
        spend_ledger=ledger,
        stdout=out2,
        stderr=err2,
    )
    assert code2 == 3
    out2_text = out2.getvalue()
    assert "STOPPED: daily spend cap active" in out2_text
    assert "warmed=2 already_warm=1 failed=0 skipped_by_cap=2" in out2_text


async def test_t3_5_warming_execute_handles_errors_seed_memory_warnings_and_redaction() -> None:
    """T3.5 — Continues past upstream error, exits 1, warns on seed/memory, scrubs Redis URL."""
    secret_pw = "warm-secret-pw"

    # (a) Real provider resolution under catalog_mode='seed' and InMemoryTTLCache emits warnings.
    seed_only_settings = AppSettings(
        _env_file=None,
        catalog_mode="seed",
        redis_url=None,
        spend_cap_enabled=False,
    )
    seed_out = io.StringIO()
    seed_err = io.StringIO()
    seed_code = await run_warm_cache(
        ["--market", "eg", "--top", "2", "--execute", "--allow-memory"],
        settings=seed_only_settings,
        stdout=seed_out,
        stderr=seed_err,
    )
    assert seed_code == 0
    assert seed_err.getvalue() == ""
    assert "WARNING: Catalog mode resolved to 'seed'" in seed_out.getvalue()
    assert "WARNING: Cache backend is in-memory" in seed_out.getvalue()
    assert "warmed=2 already_warm=0 failed=0 skipped_by_cap=0" in seed_out.getvalue()

    # (b) Partial upstream provider error continues, exits 1, and scrubs Redis/API secrets.
    seed = SeedCatalogProvider()
    call_idx = 0

    class _PartialFailingProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            nonlocal call_idx
            call_idx += 1
            if call_idx == 2:
                raise CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason=f"upstream timeout redis://default:{secret_pw}@redis.internal:6379/0",
                )
            return await seed.search_offers(intent)

    settings = AppSettings(
        _env_file=None,
        catalog_mode="serper",
        redis_url=f"redis://default:{secret_pw}@redis.internal:6379/0",
        serper_api_key=SecretStr("serper-warm-secret"),
        spend_cap_enabled=False,
    )
    out = io.StringIO()
    err = io.StringIO()
    code = await run_warm_cache(
        ["--market", "eg", "--top", "3", "--execute", "--allow-memory"],
        settings=settings,
        cache_store=InMemoryTTLCache(),
        catalog_provider=_PartialFailingProvider(),
        spend_ledger=InMemorySpendLedger(),
        stdout=out,
        stderr=err,
    )
    assert code == 1
    out_text = out.getvalue()
    err_text = err.getvalue()
    assert "WARNING: Cache backend is in-memory" in out_text
    assert "warmed=2 already_warm=0 failed=1 skipped_by_cap=0" in out_text
    assert "redis://default:***@redis.internal:6379/0" in out_text
    assert secret_pw not in out_text
    assert secret_pw not in err_text
    assert "serper-warm-secret" not in out_text
    assert "serper-warm-secret" not in err_text
    assert "FAILED [" in err_text


def test_t7_1_warming_cli_subprocess_dry_run_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """T7.1 — Real CLI __main__ entrypoint exits 0 in dry-run without network or Redis."""
    monkeypatch.setenv("SALE_MODE", "true")
    monkeypatch.setenv("SALE_MODE_CACHE_TTL_SECONDS", "600")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setattr(
        sys,
        "argv",
        ["commerce_ai.ops.warm_cache", "--market", "eg", "--top", "3"],
    )

    with pytest.raises(SystemExit) as exc_info:
        warm_cache_main()

    captured = capsys.readouterr()
    assert exc_info.value.code == 0, f"stderr={captured.err!r}\nstdout={captured.out!r}"
    assert captured.err == ""
    assert "DRY RUN" in captured.out
    assert "eg:" in captured.out
    assert "Effective TTL: 600s" in captured.out


async def test_f57_f59_warm_cache_redis_guard_billable_credits_logs_refresh_and_concurrency() -> (
    None
):
    """F-57 / F-59 — Redis fail-fast, multi/failed credits, spend_recorded log, refresh, pool."""
    import asyncio

    import fakeredis.aioredis

    from commerce_ai.adapters.cache.redis_store import RedisCacheStore
    from commerce_ai.adapters.observability.logging import configure_logging

    # 1. Redis fail-fast guard: --execute without --allow-memory aborts (exit 2) with 0 calls!
    forbidden = _ForbiddenTouchProxy()
    out_guard = io.StringIO()
    err_guard = io.StringIO()
    code_guard = await run_warm_cache(
        ["--market", "eg", "--top", "2", "--execute"],
        settings=AppSettings(_env_file=None, catalog_mode="seed", redis_url=None),
        cache_store=InMemoryTTLCache(),
        catalog_provider=cast(CatalogProvider, forbidden),
        spend_ledger=InMemorySpendLedger(),
        stdout=out_guard,
        stderr=err_guard,
    )
    assert code_guard == 2
    assert "--allow-memory" in err_guard.getvalue()

    # 2. Multi-credit billing + failed CatalogProviderError credits + spend_recorded JSON logs
    #    over real RedisCacheStore(fakeredis) WITHOUT needing --allow-memory!
    seed = SeedCatalogProvider()
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_cache = RedisCacheStore(client=fake_redis)
    log_stream = io.StringIO()
    log_settings = AppSettings(
        _env_file=None,
        sale_mode=True,
        sale_mode_cache_ttl_seconds=600,
        serper_cost_per_call_usd=Decimal("0.0010"),
        spend_cap_enabled=False,
        log_json=True,
    )
    configure_logging(log_settings, stream=log_stream)

    call_num = 0

    class _CreditsAndFailureProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                seeded = await seed.search_offers(intent)
                return CatalogSearchResult(
                    offers=seeded.offers,
                    source_mode=CatalogSourceMode.LIVE,
                    cache_hit=False,
                    billable_credits=2,
                )
            if call_num == 2:
                raise CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason="503 after retry",
                    billable_credits=2,
                )
            seeded = await seed.search_offers(intent)
            return CatalogSearchResult(
                offers=seeded.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=1,
            )

    try:
        cached = CachedCatalogProvider(
            _CreditsAndFailureProvider(),
            redis_cache,
            ttl_seconds=600,
            catalog_version=log_settings.catalog_version,
        )
        ledger = InMemorySpendLedger()
        out = io.StringIO()
        err = io.StringIO()
        code = await run_warm_cache(
            ["--market", "eg", "--top", "3", "--execute", "--concurrency", "1"],
            settings=log_settings,
            cache_store=redis_cache,
            catalog_provider=cached,
            spend_ledger=ledger,
            stdout=out,
            stderr=err,
        )
        assert code == 1  # 1 failed intent, 2 warmed
        # Total billed credits = 2 (success #1) + 2 (failed #2) + 1 (success #3) = 5 ($0.0050)!
        assert "spend_recorded_usd=$0.005" in out.getvalue()
        spend_check = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert spend_check.current_spend_usd == Decimal("0.0050")

        # Verify structured spend_recorded logs match CloudWatch SpendUsdFilter!
        spend_events = [
            json.loads(line)
            for line in log_stream.getvalue().splitlines()
            if line.strip().startswith("{") and '"spend_recorded"' in line
        ]
        assert len(spend_events) == 3
        assert all(evt["event"] == "spend_recorded" for evt in spend_events)
        assert all(evt["source"] == "warm_cache" for evt in spend_events)
        assert sorted(round(evt["cost_usd"], 4) for evt in spend_events) == [0.001, 0.002, 0.002]

        # 3. --refresh-within refreshes keys nearing expiry (<= 180s) and skips fresh keys (> 180s),
        #    while --force refreshes ALL warm keys!
        eg_entries = json.loads((WARM_INTENTS_DIR / "eg.json").read_text(encoding="utf-8"))
        intent_0 = SearchIntent.model_validate(eg_entries[0])
        intent_2 = SearchIntent.model_validate(eg_entries[2])
        key_0 = cached.cache_key(intent_0)
        key_2 = cached.cache_key(intent_2)
        # Age key_0 to 120s remaining (nearing expiry in SALE_MODE); keep key_2 fresh at 550s.
        await fake_redis.expire(key_0, 120)
        await fake_redis.expire(key_2, 550)

        refresh_calls: list[str] = []

        class _TrackingLiveProvider:
            async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
                refresh_calls.append(intent.query)
                seeded = await seed.search_offers(intent)
                return CatalogSearchResult(
                    offers=seeded.offers,
                    source_mode=CatalogSourceMode.LIVE,
                    cache_hit=False,
                    billable_credits=1,
                )

        cached_refresh = CachedCatalogProvider(
            _TrackingLiveProvider(),
            redis_cache,
            ttl_seconds=600,
            catalog_version=log_settings.catalog_version,
        )
        out_rw = io.StringIO()
        err_rw = io.StringIO()
        code_rw = await run_warm_cache(
            ["--market", "eg", "--top", "3", "--execute", "--refresh-within", "180"],
            settings=log_settings,
            cache_store=redis_cache,
            catalog_provider=cached_refresh,
            spend_ledger=InMemorySpendLedger(),
            stdout=out_rw,
            stderr=err_rw,
        )
        assert code_rw == 0
        # key_0 (ttl 120 <= 180) + key_1 (cold/failed earlier) refreshed; key_2 (ttl 550) skipped!
        assert "warmed=2 already_warm=1 failed=0" in out_rw.getvalue()
        assert await fake_redis.ttl(key_0) > 500
        assert intent_0.query in refresh_calls
        assert intent_2.query not in refresh_calls

        # --force refreshes ALL 3 even though all 3 are now warm with > 500s remaining!
        refresh_calls.clear()
        out_force = io.StringIO()
        err_force = io.StringIO()
        code_force = await run_warm_cache(
            ["--market", "eg", "--top", "3", "--execute", "--force"],
            settings=log_settings,
            cache_store=redis_cache,
            catalog_provider=cached_refresh,
            spend_ledger=InMemorySpendLedger(),
            stdout=out_force,
            stderr=err_force,
        )
        assert code_force == 0
        assert "warmed=3 already_warm=0 failed=0" in out_force.getvalue()
        assert len(refresh_calls) == 3
    finally:
        await fake_redis.aclose()

    # 4. Bounded --concurrency 2 runs genuinely in parallel and never exceeds 2 in-flight calls.
    active = 0
    max_active = 0
    two_entered = asyncio.Event()

    class _ConcurrentBarrierProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            if active >= 2:
                two_entered.set()
            try:
                await asyncio.wait_for(two_entered.wait(), timeout=0.5)
                await asyncio.sleep(0)
            finally:
                active -= 1
            seeded = await seed.search_offers(intent)
            return CatalogSearchResult(
                offers=seeded.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=1,
            )

    conc_cache = InMemoryTTLCache()
    conc_cached = CachedCatalogProvider(_ConcurrentBarrierProvider(), conc_cache, ttl_seconds=600)
    out_c = io.StringIO()
    err_c = io.StringIO()
    code_c = await run_warm_cache(
        ["--market", "eg", "--top", "4", "--execute", "--allow-memory", "--concurrency", "2"],
        settings=log_settings,
        cache_store=conc_cache,
        catalog_provider=conc_cached,
        spend_ledger=InMemorySpendLedger(),
        stdout=out_c,
        stderr=err_c,
    )
    assert code_c == 0
    assert max_active == 2
    assert "warmed=4 already_warm=0 failed=0" in out_c.getvalue()
