"""Shared pytest session fixtures to eliminate redundant immutable parsing overhead.

Speeds up offline test runs without altering or weakening any production behavior or
test assertions by memoizing strictly read-only, immutable computations:
1. Default bundled seed catalog datasets in ``SeedCatalogProvider._load_all_markets`` when
   loading the immutable repository seed directory (custom ``seeds_dir`` paths always read
   and validate fresh from disk).
2. Static ``StateGraph`` compilation in ``ShoppingAssistantWorkflow._build_graph`` via a
   ``ContextVar``-dispatched proxy invoking the real ``_build_graph`` once per session while
   preserving per-instance dynamic method lookup, concurrency isolation, subclass overrides,
   and explicit ``@pytest.mark.no_graph_proxy`` opt-out for real uncached canary tests.
3. Read-only AST import extraction (``get_src_imported_modules``) across ``src/commerce_ai``
   for hexagonal boundary tests (keyed by path + ``mtime_ns`` + file size).
4. Immutable default ``httpx`` CA-bundle ``ssl.SSLContext`` (skips repeated X.509 PEM bundle
   re-parsing in offline ``ASGITransport``/``MockTransport`` clients; honors custom ``verify``,
   ``cert``, and ``SSL_CERT_FILE``/``SSL_CERT_DIR`` env overrides).
5. Immutable ``AppSettings`` field-descriptor complexity/alias metadata in ``pydantic_settings``
   (live ``os.environ`` and ``.env`` values are still read fresh on every instantiation).

Every third-party private/internal shim is guarded by explicit distribution version,
callable signature, and normalized source SHA-256 checks so future dependency bumps fail
loudly instead of silently changing test behavior.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.metadata
import inspect
import os
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

from commerce_ai.adapters.catalog import seed_provider as seed_provider_module
from commerce_ai.agent import graph as graph_module
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import CountryCode

_ACTIVE_WORKFLOW_CTX: ContextVar[graph_module.ShoppingAssistantWorkflow | None] = ContextVar(
    "_test_active_shopping_workflow",
    default=None,
)
_ORIG_WORKFLOW_BUILD_GRAPH: Callable[[graph_module.ShoppingAssistantWorkflow], Any] | None = None
_ORIG_WORKFLOW_RUN_TURN: Callable[..., Any] | None = None


@lru_cache(maxsize=256)
def _cached_imported_modules(
    resolved_path: str,
    mtime_ns: int,
    file_size: int,
) -> tuple[str, ...]:
    _ = (mtime_ns, file_size)
    path = Path(resolved_path)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=resolved_path)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.append(node.module)
    return tuple(imported)


def get_src_imported_modules(file_path: Path) -> tuple[str, ...]:
    """Return immutable imported module names for a Python source file, cached per session."""
    stat = file_path.stat()
    return _cached_imported_modules(str(file_path.resolve()), stat.st_mtime_ns, stat.st_size)


class _WorkflowDispatchProxy:
    """Delegates compiled StateGraph node/edge calls to the active workflow in ContextVar."""

    def __getattr__(self, name: str) -> Any:
        orig_attr = getattr(graph_module.ShoppingAssistantWorkflow, name)
        if inspect.iscoroutinefunction(orig_attr):

            async def _async_dispatch(state: Any) -> Any:
                wf = _ACTIVE_WORKFLOW_CTX.get()
                if wf is None:
                    raise RuntimeError(
                        "ShoppingAssistantWorkflow compiled_graph invoked outside run_turn()"
                    )
                return await getattr(wf, name)(state)

            _async_dispatch.__name__ = name
            return _async_dispatch

        def _sync_dispatch(state: Any) -> Any:
            wf = _ACTIVE_WORKFLOW_CTX.get()
            if wf is None:
                raise RuntimeError(
                    "ShoppingAssistantWorkflow compiled_graph invoked outside run_turn()"
                )
            return getattr(wf, name)(state)

        _sync_dispatch.__name__ = name
        return _sync_dispatch


# Explicit version, signature, and source-digest guards for third-party shims.
# Any upstream change fails loudly at pytest session startup instead of drifting silently.
_EXPECTED_LANGGRAPH_MIN_VERSION = (1, 0, 10)
_EXPECTED_LANGGRAPH_VERSION_PREFIX = "1."
_EXPECTED_LANGGRAPH_COMPILE_PARAMS = (
    "self",
    "checkpointer",
    "cache",
    "store",
    "interrupt_before",
    "interrupt_after",
    "debug",
    "name",
    "transformers",
)

_EXPECTED_HTTPX_VERSION_PREFIX = "0.28."
_EXPECTED_HTTPX_CREATE_SSL_CONTEXT_PARAMS = ("verify", "cert", "trust_env")
_EXPECTED_HTTPX_CREATE_SSL_CONTEXT_SHA256 = (
    "9be7e17a2eea5af51fe82d3fff56635820ee42b10412dadf1f95902867e574cc"
)

_EXPECTED_PYDANTIC_SETTINGS_VERSION_PREFIX = "2.16."
_EXPECTED_PS_EXTRACT_FIELD_INFO_PARAMS = ("self", "field", "field_name", "model_config")
_EXPECTED_PS_EXTRACT_FIELD_INFO_SHA256 = (
    "ac1b1437093a8173d8885378e16cd6c47edb0fe4d4f922f90f1dab7747801c07"
)
_EXPECTED_PS_FIELD_IS_COMPLEX_PARAMS = ("self", "field")
_EXPECTED_PS_FIELD_IS_COMPLEX_SHA256 = (
    "ad1a1f9a53667b43b51b0904573d84ddfebbf29f3c40f140c92c5f360a8f0831"
)


def _normalized_source_sha256(obj: object) -> str | None:
    try:
        raw = inspect.getsource(obj)  # type: ignore[arg-type]
    except (OSError, TypeError):
        return None
    normalized = "\n".join(raw.splitlines())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _parse_numeric_version_tuple(version_str: str) -> tuple[int, ...]:
    parts: list[int] = []
    for segment in version_str.split("."):
        digits = "".join(ch for ch in segment if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _verify_shim_target(
    *,
    label: str,
    dist_name: str,
    expected_version_prefix: str,
    target: object,
    expected_params: tuple[str, ...],
    expected_source_sha256: str | None = None,
    min_version: tuple[int, ...] | None = None,
) -> str:
    """Fail loudly if a shimmed library symbol changes version, signature, or source digest."""
    installed_version = importlib.metadata.version(dist_name)
    if not installed_version.startswith(expected_version_prefix):
        raise RuntimeError(
            f"conftest shim guard failed for {label}: installed {dist_name}=={installed_version} "
            f"does not match expected version prefix {expected_version_prefix!r}. "
            "Re-validate the test shim in backend/tests/conftest.py before updating the guard."
        )
    if min_version is not None:
        parsed_version = _parse_numeric_version_tuple(installed_version)
        if parsed_version < min_version:
            raise RuntimeError(
                f"conftest shim guard failed for {label}: installed "
                f"{dist_name}=={installed_version} is below minimum {min_version!r}."
            )
    actual_params = tuple(inspect.signature(target).parameters)  # type: ignore[arg-type]
    if actual_params != expected_params:
        raise RuntimeError(
            f"conftest shim guard failed for {label}: signature params {actual_params!r} "
            f"!= expected {expected_params!r} ({dist_name}=={installed_version}). "
            "Re-validate the test shim in backend/tests/conftest.py."
        )
    if expected_source_sha256 is not None:
        actual_sha256 = _normalized_source_sha256(target)
        if actual_sha256 != expected_source_sha256:
            raise RuntimeError(
                f"conftest shim guard failed for {label}: source SHA-256 {actual_sha256!r} "
                f"!= expected {expected_source_sha256!r} ({dist_name}=={installed_version}). "
                "Re-validate the test shim in backend/tests/conftest.py and update the digest."
            )
    return installed_version


def _clone_seed_cache(
    datasets: dict[CountryCode, seed_provider_module.SeedCatalogFile],
    indexed: dict[CountryCode, tuple[seed_provider_module._IndexedSeedItem, ...]],
) -> tuple[
    dict[CountryCode, seed_provider_module.SeedCatalogFile],
    dict[CountryCode, tuple[seed_provider_module._IndexedSeedItem, ...]],
]:
    """Deep-clone cached seed datasets and index entries so tests cannot leak mutations."""
    cloned_datasets: dict[CountryCode, seed_provider_module.SeedCatalogFile] = {}
    cloned_indexed: dict[CountryCode, tuple[seed_provider_module._IndexedSeedItem, ...]] = {}
    for country, dataset in datasets.items():
        cloned_items = tuple(
            item.model_copy(update={"offer": item.offer.model_copy()}) for item in dataset.items
        )
        cloned_datasets[country] = dataset.model_copy(update={"items": cloned_items})
        item_by_offer_id = {item.offer.offer_id: item for item in cloned_items}
        entries: list[seed_provider_module._IndexedSeedItem] = []
        for entry in indexed[country]:
            cloned_entry = object.__new__(seed_provider_module._IndexedSeedItem)
            cloned_entry.item = item_by_offer_id[entry.item.offer.offer_id]
            cloned_entry.haystack = entry.haystack
            cloned_entry.tokens = set(entry.tokens)
            entries.append(cloned_entry)
        cloned_indexed[country] = tuple(entries)
    return cloned_datasets, cloned_indexed


@pytest.fixture(scope="session", autouse=True)
def _memoize_immutable_test_parsing() -> Iterator[None]:
    """Memoize immutable seed JSON, LangGraph topology, SSLContext, and pydantic metadata."""
    global _ORIG_WORKFLOW_BUILD_GRAPH, _ORIG_WORKFLOW_RUN_TURN
    mp = pytest.MonkeyPatch()

    # 1. Cache parsed/indexed default bundled seed catalogs after the first real disk load.
    default_seeds_dir = seed_provider_module._DEFAULT_SEEDS_DIR
    orig_load_all_markets = seed_provider_module.SeedCatalogProvider._load_all_markets
    cached_default_seeds: (
        tuple[
            dict[CountryCode, seed_provider_module.SeedCatalogFile],
            dict[CountryCode, tuple[seed_provider_module._IndexedSeedItem, ...]],
        ]
        | None
    ) = None

    def _cached_load_all_markets(self: seed_provider_module.SeedCatalogProvider) -> None:
        nonlocal cached_default_seeds
        if self._seeds_dir != default_seeds_dir:
            orig_load_all_markets(self)
            return
        if cached_default_seeds is None:
            orig_load_all_markets(self)
            cached_default_seeds = _clone_seed_cache(self._datasets, self._indexed)
            return
        datasets, indexed = _clone_seed_cache(*cached_default_seeds)
        self._datasets = datasets
        self._indexed = indexed

    mp.setattr(
        seed_provider_module.SeedCatalogProvider,
        "_load_all_markets",
        _cached_load_all_markets,
    )

    # 2. Cache the static compiled LangGraph 1.x StateGraph topology across
    #    ShoppingAssistantWorkflow instances while dispatching every node/edge dynamically to
    #    the active instance. Re-validated against langgraph>=1.0.10,<2.0; individual canary
    #    tests opt out cleanly via @pytest.mark.no_graph_proxy.
    from langgraph.graph import StateGraph
    from langgraph.graph.state import CompiledStateGraph

    _verify_shim_target(
        label="langgraph.graph.StateGraph.compile",
        dist_name="langgraph",
        expected_version_prefix=_EXPECTED_LANGGRAPH_VERSION_PREFIX,
        min_version=_EXPECTED_LANGGRAPH_MIN_VERSION,
        target=StateGraph.compile,
        expected_params=_EXPECTED_LANGGRAPH_COMPILE_PARAMS,
    )
    astream_params = tuple(inspect.signature(CompiledStateGraph.astream).parameters)
    if "input" not in astream_params or "stream_mode" not in astream_params:
        raise RuntimeError(
            "conftest shim guard failed for CompiledStateGraph.astream: "
            f"missing required parameters in {astream_params!r}."
        )

    workflow_cls = graph_module.ShoppingAssistantWorkflow
    orig_build_graph = workflow_cls._build_graph
    orig_run_turn = workflow_cls.run_turn
    if tuple(inspect.signature(orig_build_graph).parameters) != ("self",):
        raise RuntimeError("conftest shim guard failed: _build_graph signature changed.")
    if not inspect.iscoroutinefunction(orig_run_turn):
        raise RuntimeError("conftest shim guard failed: run_turn is no longer async.")

    _ORIG_WORKFLOW_BUILD_GRAPH = orig_build_graph
    _ORIG_WORKFLOW_RUN_TURN = orig_run_turn
    cached_compiled_graph: Any = None

    def _cached_build_graph(self: graph_module.ShoppingAssistantWorkflow) -> Any:
        nonlocal cached_compiled_graph
        if type(self) is not workflow_cls:
            return orig_build_graph(self)
        if cached_compiled_graph is None:
            cached_compiled_graph = orig_build_graph(_WorkflowDispatchProxy())  # type: ignore[arg-type]
        return cached_compiled_graph

    async def _bound_run_turn(
        self: graph_module.ShoppingAssistantWorkflow,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        token = _ACTIVE_WORKFLOW_CTX.set(self)
        try:
            return await orig_run_turn(self, *args, **kwargs)
        finally:
            _ACTIVE_WORKFLOW_CTX.reset(token)

    mp.setattr(workflow_cls, "_build_graph", _cached_build_graph)
    mp.setattr(workflow_cls, "run_turn", _bound_run_turn)

    # 3. Cache default read-only CA-bundle SSLContext for offline httpx clients
    #    (guarded by version, signature, and source SHA-256 digest).
    from httpx import _config as httpx_config
    from httpx._transports import default as httpx_default_transport

    _verify_shim_target(
        label="httpx._config.create_ssl_context",
        dist_name="httpx",
        expected_version_prefix=_EXPECTED_HTTPX_VERSION_PREFIX,
        target=httpx_config.create_ssl_context,
        expected_params=_EXPECTED_HTTPX_CREATE_SSL_CONTEXT_PARAMS,
        expected_source_sha256=_EXPECTED_HTTPX_CREATE_SSL_CONTEXT_SHA256,
    )
    if (
        getattr(httpx_default_transport, "create_ssl_context", None)
        is not httpx_config.create_ssl_context
    ):
        raise RuntimeError(
            "conftest shim guard failed: httpx._transports.default.create_ssl_context "
            "no longer aliases httpx._config.create_ssl_context."
        )

    orig_create_ssl_context = httpx_config.create_ssl_context
    cached_default_ssl_ctx: Any = None

    def _cached_create_ssl_context(
        verify: Any = True,
        cert: Any = None,
        trust_env: bool = True,
    ) -> Any:
        nonlocal cached_default_ssl_ctx
        has_custom_ssl_env = bool(
            trust_env and (os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"))
        )
        if verify is True and cert is None and not has_custom_ssl_env:
            if cached_default_ssl_ctx is None:
                cached_default_ssl_ctx = orig_create_ssl_context(
                    verify=True,
                    cert=None,
                    trust_env=False,
                )
            return cached_default_ssl_ctx
        return orig_create_ssl_context(verify=verify, cert=cert, trust_env=trust_env)

    mp.setattr(httpx_config, "create_ssl_context", _cached_create_ssl_context)
    mp.setattr(
        httpx_default_transport,
        "create_ssl_context",
        _cached_create_ssl_context,
    )

    # 4. Cache static AppSettings field-descriptor metadata in pydantic_settings (never env values;
    #    guarded by version, signature, and source SHA-256 digests).
    from pydantic_settings.sources import base as ps_base
    from pydantic_settings.sources.providers import env as ps_env

    _verify_shim_target(
        label="pydantic_settings.PydanticBaseEnvSettingsSource._extract_field_info",
        dist_name="pydantic-settings",
        expected_version_prefix=_EXPECTED_PYDANTIC_SETTINGS_VERSION_PREFIX,
        target=ps_base.PydanticBaseEnvSettingsSource._extract_field_info,
        expected_params=_EXPECTED_PS_EXTRACT_FIELD_INFO_PARAMS,
        expected_source_sha256=_EXPECTED_PS_EXTRACT_FIELD_INFO_SHA256,
    )
    _verify_shim_target(
        label="pydantic_settings.EnvSettingsSource._field_is_complex",
        dist_name="pydantic-settings",
        expected_version_prefix=_EXPECTED_PYDANTIC_SETTINGS_VERSION_PREFIX,
        target=ps_env.EnvSettingsSource._field_is_complex,
        expected_params=_EXPECTED_PS_FIELD_IS_COMPLEX_PARAMS,
        expected_source_sha256=_EXPECTED_PS_FIELD_IS_COMPLEX_SHA256,
    )

    orig_extract_field_info = ps_base.PydanticBaseEnvSettingsSource._extract_field_info
    extract_cache: dict[tuple[Any, ...], list[tuple[str, str, bool]]] = {}

    def _cached_extract_field_info(
        self: Any,
        field: Any,
        field_name: str,
        model_config: Any = None,
    ) -> list[tuple[str, str, bool]]:
        if model_config is not None or self.settings_cls is not AppSettings:
            return list(orig_extract_field_info(self, field, field_name, model_config))
        key = (
            type(self),
            field_name,
            id(field),
            self.case_sensitive,
            self.env_prefix,
            getattr(self, "env_prefix_target", None),
        )
        cached = extract_cache.get(key)
        if cached is None:
            cached = orig_extract_field_info(self, field, field_name, None)
            extract_cache[key] = cached
        return cached

    mp.setattr(
        ps_base.PydanticBaseEnvSettingsSource,
        "_extract_field_info",
        _cached_extract_field_info,
    )

    orig_field_is_complex = ps_env.EnvSettingsSource._field_is_complex
    complex_cache: dict[tuple[Any, ...], tuple[bool, bool]] = {}

    def _cached_field_is_complex(self: Any, field: Any) -> tuple[bool, bool]:
        if self.settings_cls is not AppSettings:
            return tuple(orig_field_is_complex(self, field))  # type: ignore[return-value]
        key = (type(self), id(field))
        cached = complex_cache.get(key)
        if cached is None:
            cached = orig_field_is_complex(self, field)
            complex_cache[key] = cached
        return cached

    mp.setattr(
        ps_env.EnvSettingsSource,
        "_field_is_complex",
        _cached_field_is_complex,
    )

    try:
        yield
    finally:
        _ORIG_WORKFLOW_BUILD_GRAPH = None
        _ORIG_WORKFLOW_RUN_TURN = None
        mp.undo()


@pytest.fixture(autouse=True)
def _respect_no_graph_proxy_marker(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Restore real uncached ShoppingAssistantWorkflow methods for @pytest.mark.no_graph_proxy."""
    if request.node.get_closest_marker("no_graph_proxy") is None:
        return
    if _ORIG_WORKFLOW_BUILD_GRAPH is not None:
        monkeypatch.setattr(
            graph_module.ShoppingAssistantWorkflow,
            "_build_graph",
            _ORIG_WORKFLOW_BUILD_GRAPH,
        )
    if _ORIG_WORKFLOW_RUN_TURN is not None:
        monkeypatch.setattr(
            graph_module.ShoppingAssistantWorkflow,
            "run_turn",
            _ORIG_WORKFLOW_RUN_TURN,
        )
