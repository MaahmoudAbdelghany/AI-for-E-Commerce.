"""Pre-sale L1 catalog cache warming CLI (safe dry-run by default; --execute to fetch)."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO

import httpx
from pydantic import ValidationError

from commerce_ai.adapters.cache.factory import create_cache_store
from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import RedisCacheStore
from commerce_ai.adapters.catalog.cached_provider import build_l1_catalog_cache_key
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.lock import (
    InMemoryDistributedLock,
    RedisDistributedLock,
    create_distributed_lock,
)
from commerce_ai.adapters.quota.factory import create_spend_ledger
from commerce_ai.config.settings import (
    AppSettings,
    collect_env_secrets,
    redact_url_password,
    scrub_sensitive_text,
)
from commerce_ai.domain.errors import CacheStoreError
from commerce_ai.domain.models import CatalogSourceMode, CountryCode, SearchIntent
from commerce_ai.domain.ports import (
    CacheOnlyCatalogProvider,
    CacheStore,
    CatalogProvider,
    DistributedLock,
    SpendLedger,
)
from commerce_ai.domain.resilience import CircuitBreakerRegistry

_DEFAULT_INTENTS_DIR = Path(__file__).resolve().parent / "warm_intents"
_MAX_TOP = 100
_MAX_INPUT_ENTRIES = 500
_VALID_MARKETS = ("eg", "sa", "ae")


class _ArgumentParseError(ValueError):
    """Raised on CLI argument validation failures to avoid sys.exit inside library calls."""


class _SilentArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises _ArgumentParseError instead of terminating the process."""

    def error(self, message: str) -> Any:
        raise _ArgumentParseError(message)


def _build_parser() -> _SilentArgumentParser:
    parser = _SilentArgumentParser(
        prog="python -m commerce_ai.ops.warm_cache",
        description="Warm L1 catalog cache entries safely before sale-day traffic.",
    )
    parser.add_argument(
        "--market",
        default="all",
        help="Target market: EG, SA, AE, or all (default: all).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=20,
        help="Maximum curated intents per market (1..100, default: 20).",
    )
    parser.add_argument(
        "--input",
        dest="input_path",
        default=None,
        help="Optional path to JSON array of {country, query, language?, store?} intents (<= 500).",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Execute live cache checks and upstream fetches (omit for dry-run).",
    )
    return parser


def _parse_market_selection(raw_market: str) -> tuple[str, ...]:
    normalized = raw_market.strip().lower()
    if normalized == "all":
        return _VALID_MARKETS
    if normalized in _VALID_MARKETS:
        return (normalized,)
    raise _ArgumentParseError(
        f"Invalid --market {raw_market!r}; expected one of EG, SA, AE, or all."
    )


def _load_curated_market_intents(
    market_code: str,
    *,
    top: int,
    intents_dir: Path,
) -> list[SearchIntent]:
    path = intents_dir / f"{market_code}.json"
    if not path.is_file():
        raise _ArgumentParseError(f"Missing curated warm-intents file: {path}")
    try:
        raw_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _ArgumentParseError(f"Invalid JSON in {path}: {exc}") from exc

    if not isinstance(raw_data, list):
        raise _ArgumentParseError(f"Curated file {path} must contain a JSON array.")

    expected_country = CountryCode(market_code.upper())
    validated: list[SearchIntent] = []
    for idx, entry in enumerate(raw_data):
        if not isinstance(entry, dict):
            raise _ArgumentParseError(f"Entry #{idx} in {path} must be a JSON object.")
        payload = dict(entry)
        payload.setdefault("country", expected_country.value)
        try:
            intent = SearchIntent.model_validate(payload)
        except ValidationError as exc:
            raise _ArgumentParseError(f"Invalid intent #{idx} in {path}: {exc}") from exc
        if intent.country != expected_country:
            raise _ArgumentParseError(
                f"Entry #{idx} in {path} has country {intent.country.value}, "
                f"expected {expected_country.value}."
            )
        validated.append(intent)
    return validated[:top]


def _load_custom_input_intents(input_path: Path) -> list[SearchIntent]:
    if not input_path.is_file():
        raise _ArgumentParseError(f"--input file not found: {input_path}")
    try:
        raw_data = json.loads(input_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _ArgumentParseError(f"Invalid JSON in --input file {input_path}: {exc}") from exc

    if not isinstance(raw_data, list):
        raise _ArgumentParseError("--input JSON root must be an array of intent objects.")
    if len(raw_data) > _MAX_INPUT_ENTRIES:
        raise _ArgumentParseError(
            f"--input exceeds maximum of {_MAX_INPUT_ENTRIES} entries (got {len(raw_data)})."
        )

    validated: list[SearchIntent] = []
    for idx, entry in enumerate(raw_data):
        if not isinstance(entry, dict):
            raise _ArgumentParseError(f"--input entry #{idx} must be a JSON object.")
        try:
            validated.append(SearchIntent.model_validate(entry))
        except ValidationError as exc:
            raise _ArgumentParseError(f"Invalid --input intent #{idx}: {exc}") from exc
    return validated


def _dedupe_intents(
    intents: list[SearchIntent],
    *,
    catalog_version: str,
) -> list[tuple[str, SearchIntent]]:
    seen_keys: set[str] = set()
    unique: list[tuple[str, SearchIntent]] = []
    for intent in intents:
        l1_key = build_l1_catalog_cache_key(intent, catalog_version=catalog_version)
        if l1_key in seen_keys:
            continue
        seen_keys.add(l1_key)
        unique.append((l1_key, intent))
    return unique


async def _close_if_owned(resource: object | None, *, settings: AppSettings) -> None:
    if resource is None:
        return
    closer = getattr(resource, "aclose", None)
    if not callable(closer):
        closer = getattr(resource, "close", None)
    if not callable(closer):
        return
    try:
        outcome = closer()
        if inspect.isawaitable(outcome):
            await outcome
    except Exception as exc:
        safe_reason = scrub_sensitive_text(f"{type(exc).__name__}: {exc}", settings=settings)
        # Keep cleanup non-fatal; only diagnostics are needed if a transport fails on close.
        _ = safe_reason


def _effective_catalog_label(settings: AppSettings, *, custom_provider: bool) -> str:
    if custom_provider:
        return "custom"
    if settings.catalog_mode == "seed":
        return "seed"
    if settings.catalog_mode == "serper":
        return "serper"
    has_key = settings.serper_api_key is not None and bool(
        settings.serper_api_key.get_secret_value().strip()
    )
    return "serper" if has_key else "seed"


def _cache_backend_label(cache: CacheStore) -> str:
    if isinstance(cache, RedisCacheStore):
        return "redis"
    if isinstance(cache, InMemoryTTLCache):
        return "memory"
    return "custom"


def _lock_backend_label(lock: DistributedLock | None) -> str:
    if lock is None:
        return "disabled"
    if isinstance(lock, RedisDistributedLock):
        return "redis"
    if isinstance(lock, InMemoryDistributedLock):
        return "memory"
    return "custom"


def _format_usd(amount: Decimal) -> str:
    normalized = amount.normalize()
    text = format(normalized, "f")
    if "." not in text:
        return f"{text}.00"
    whole, frac = text.split(".", 1)
    if len(frac) == 1:
        frac = f"{frac}0"
    return f"{whole}.{frac}"


async def run_warm_cache(
    argv: list[str] | None = None,
    *,
    settings: AppSettings | None = None,
    cache_store: CacheStore | None = None,
    distributed_lock: DistributedLock | None = None,
    catalog_provider: CatalogProvider | None = None,
    spend_ledger: SpendLedger | None = None,
    intents_dir: Path | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute cache warming CLI (dry-run by default; --execute performs live warming)."""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    resolved_intents_dir = intents_dir if intents_dir is not None else _DEFAULT_INTENTS_DIR

    parser = _build_parser()
    try:
        parsed = parser.parse_args(argv)
        markets = _parse_market_selection(str(parsed.market))
        if not (1 <= int(parsed.top) <= _MAX_TOP):
            raise _ArgumentParseError(
                f"Invalid --top {parsed.top}; must be between 1 and {_MAX_TOP}."
            )

        loaded_intents: list[SearchIntent] = []
        for market_code in markets:
            loaded_intents.extend(
                _load_curated_market_intents(
                    market_code,
                    top=int(parsed.top),
                    intents_dir=resolved_intents_dir,
                )
            )
        if parsed.input_path is not None:
            loaded_intents.extend(_load_custom_input_intents(Path(str(parsed.input_path))))

        resolved_settings = settings if settings is not None else AppSettings()
    except (_ArgumentParseError, ValidationError, ValueError) as exc:
        safe_exc = scrub_sensitive_text(
            str(exc),
            settings=settings,
            extra_secrets=collect_env_secrets(),
            strip_traceback=True,
        )
        err.write(f"ERROR: {safe_exc}\n")
        return 2

    deduped = _dedupe_intents(loaded_intents, catalog_version=resolved_settings.catalog_version)
    effective_ttl = resolved_settings.effective_cache_ttl_seconds
    max_estimated_cost = Decimal(len(deduped)) * resolved_settings.serper_cost_per_call_usd

    if not parsed.execute:
        out.write(
            f"Cache Warm Plan: {len(deduped)} unique intent(s) | "
            f"Effective TTL: {effective_ttl}s (sale_mode={resolved_settings.sale_mode}) | "
            f"Max estimated Serper cost: ${_format_usd(max_estimated_cost)} USD\n"
        )
        for idx, (l1_key, intent) in enumerate(deduped, start=1):
            out.write(
                f"  {idx:3d}. [{intent.country.value}] {l1_key} "
                f"(store={intent.store.value}, lang={intent.language}, query={intent.query!r})\n"
            )
        out.write("DRY RUN — no requests sent. Re-run with --execute.\n")
        return 0

    owns_cache = cache_store is None
    owns_lock = distributed_lock is None and catalog_provider is None
    owns_provider = catalog_provider is None
    owns_ledger = spend_ledger is None
    owns_http = catalog_provider is None

    active_cache: CacheStore | None = cache_store
    active_lock: DistributedLock | None = distributed_lock
    active_provider: CatalogProvider | None = catalog_provider
    active_ledger: SpendLedger | None = spend_ledger
    shared_http_client: httpx.AsyncClient | None = None

    warmed = 0
    already_warm = 0
    failed = 0
    skipped_by_cap = 0
    spend_recorded = Decimal("0")
    cap_aborted = False

    try:
        if active_cache is None:
            active_cache = await create_cache_store(resolved_settings)

        shared_redis_client = (
            active_cache._client if isinstance(active_cache, RedisCacheStore) else None
        )
        if active_lock is None and catalog_provider is None:
            active_lock = create_distributed_lock(
                resolved_settings,
                redis_client=shared_redis_client,
            )

        if active_provider is None:
            shared_http_client = httpx.AsyncClient()
            active_provider = create_catalog_provider(
                resolved_settings,
                cache=active_cache,
                http_client=shared_http_client,
                circuit_breakers=CircuitBreakerRegistry.from_settings(resolved_settings),
                distributed_lock=active_lock,
            )

        if active_ledger is None:
            active_ledger = await create_spend_ledger(
                resolved_settings,
                redis_client=shared_redis_client,
            )

        catalog_label = _effective_catalog_label(
            resolved_settings,
            custom_provider=catalog_provider is not None,
        )
        cache_label = _cache_backend_label(active_cache)
        lock_label = _lock_backend_label(active_lock)

        if catalog_label == "seed":
            out.write(
                "WARNING: Catalog mode resolved to 'seed'; warming offline seed offers only.\n"
            )
        if cache_label == "memory":
            out.write(
                "WARNING: Cache backend is in-memory; warmed entries exist only in this process.\n"
            )

        for idx, (l1_key, intent) in enumerate(deduped):
            is_warm = False
            try:
                if isinstance(active_provider, CacheOnlyCatalogProvider):
                    is_warm = (await active_provider.get_cached_offers(intent)) is not None
                else:
                    is_warm = (await active_cache.get(l1_key)) is not None
            except CacheStoreError:
                is_warm = False

            if is_warm:
                already_warm += 1
                continue

            if resolved_settings.spend_cap_enabled:
                spend_check = await active_ledger.check_spend_cap(
                    cap_usd=resolved_settings.daily_spend_cap_usd
                )
                if spend_check.spend_cap_active:
                    skipped_by_cap = len(deduped) - idx
                    cap_aborted = True
                    out.write(
                        "STOPPED: daily spend cap active "
                        f"({spend_check.reason or 'spend_cap_exceeded'}); "
                        f"skipped {skipped_by_cap} remaining intent(s).\n"
                    )
                    break

            try:
                result = await active_provider.search_offers(intent)
            except Exception as exc:
                failed += 1
                safe_reason = scrub_sensitive_text(
                    f"{type(exc).__name__}: {exc}",
                    settings=resolved_settings,
                )
                err.write(f"FAILED [{l1_key}]: {safe_reason}\n")
                continue

            if (
                result.source_mode == CatalogSourceMode.LIVE
                and not result.cache_hit
                and resolved_settings.serper_cost_per_call_usd > Decimal("0")
            ):
                await active_ledger.record_spend(resolved_settings.serper_cost_per_call_usd)
                spend_recorded += resolved_settings.serper_cost_per_call_usd
            warmed += 1

        redacted_redis = redact_url_password(resolved_settings.redis_url) or "none"
        summary = (
            f"Summary: warmed={warmed} already_warm={already_warm} "
            f"failed={failed} skipped_by_cap={skipped_by_cap} | "
            f"spend_recorded_usd=${_format_usd(spend_recorded)} | "
            f"effective_ttl={effective_ttl}s | "
            f"backends: catalog={catalog_label} cache={cache_label} "
            f"lock={lock_label} redis={redacted_redis}\n"
        )
        out.write(scrub_sensitive_text(summary, settings=resolved_settings) + "\n")
    finally:
        if owns_provider:
            await _close_if_owned(active_provider, settings=resolved_settings)
        if owns_lock:
            await _close_if_owned(active_lock, settings=resolved_settings)
        if owns_ledger:
            await _close_if_owned(active_ledger, settings=resolved_settings)
        if owns_cache:
            await _close_if_owned(active_cache, settings=resolved_settings)
        if owns_http:
            await _close_if_owned(shared_http_client, settings=resolved_settings)

    if cap_aborted:
        return 3
    if failed > 0:
        return 1
    return 0


def main() -> None:
    """CLI entrypoint for `python -m commerce_ai.ops.warm_cache`."""
    raise SystemExit(asyncio.run(run_warm_cache()))


if __name__ == "__main__":
    main()
