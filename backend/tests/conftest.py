"""Shared pytest session fixtures to eliminate redundant immutable parsing overhead.

Speeds up offline test runs without altering or weakening any production behavior or
test assertions by memoizing strictly read-only, immutable computations:
1. Pure syntactic AST nonlocal-name extraction inside LangGraph's ``get_function_nonlocals``
   (keyed by immutable ``CodeType``; live closure/global lookup still runs on every call).
2. Default bundled seed catalog datasets in ``SeedCatalogProvider._load_all_markets`` when
   loading the immutable repository seed directory (custom ``seeds_dir`` paths always read
   and validate fresh from disk).
3. Static ``StateGraph`` compilation in ``ShoppingAssistantWorkflow._build_graph`` via a
   ``ContextVar``-dispatched proxy invoking the real ``_build_graph`` once per session while
   preserving per-instance dynamic method lookup, concurrency isolation, and subclass overrides.
4. Read-only AST import extraction (``get_src_imported_modules``) across ``src/commerce_ai``
   for hexagonal boundary tests (keyed by path + ``mtime_ns`` + file size).
5. Immutable default ``httpx`` CA-bundle ``ssl.SSLContext`` (skips repeated X.509 PEM bundle
   re-parsing in offline ``ASGITransport``/``MockTransport`` clients; honors custom ``verify``,
   ``cert``, and ``SSL_CERT_FILE``/``SSL_CERT_DIR`` env overrides).
6. Immutable ``AppSettings`` field-descriptor complexity/alias metadata in ``pydantic_settings``
   (live ``os.environ`` and ``.env`` values are still read fresh on every instantiation).
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import os
import textwrap
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from types import CodeType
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


# Expected normalized SHA-256 digests of LangGraph's upstream AST helpers (langgraph==0.6.11).
# If LangGraph changes either symbol on upgrade, the test shim skips itself cleanly rather than
# silently drifting from upstream behavior.
_EXPECTED_LANGGRAPH_GET_NONLOCALS_SHA256 = (
    "37d804f541ef25ef935db8a17a15747f9721a8aaaf57a0b115f8edd0c5de3953"
)
_EXPECTED_LANGGRAPH_VISITOR_SHA256 = (
    "1849dd78c60c807403dafdda00e908d728e887b8e206f818346c01445e8ee7a5"
)


def _normalized_source_sha256(obj: object) -> str | None:
    try:
        raw = inspect.getsource(obj)  # type: ignore[arg-type]
    except (OSError, TypeError):
        return None
    normalized = "\n".join(raw.splitlines())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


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
    """Memoize immutable LangGraph AST parsing and default seed JSON parsing per session."""
    mp = pytest.MonkeyPatch()

    # 1. Cache pure AST nonlocal-name extraction (CodeType -> frozenset[str]) in LangGraph.
    try:
        from langgraph.pregel import _utils as lg_utils
    except ImportError:  # pragma: no cover - defensive guard
        lg_utils = None  # type: ignore[assignment]

    if (
        lg_utils is not None
        and hasattr(lg_utils, "get_function_nonlocals")
        and hasattr(lg_utils, "FunctionNonLocals")
        and _normalized_source_sha256(lg_utils.get_function_nonlocals)
        == _EXPECTED_LANGGRAPH_GET_NONLOCALS_SHA256
        and _normalized_source_sha256(lg_utils.FunctionNonLocals)
        == _EXPECTED_LANGGRAPH_VISITOR_SHA256
    ):
        orig_get_nonlocals = lg_utils.get_function_nonlocals
        nonlocal_visitor_cls = lg_utils.FunctionNonLocals
        ast_nonlocals_cache: dict[CodeType, frozenset[str] | None] = {}

        def _cached_get_function_nonlocals(func: Callable[..., Any]) -> list[Any]:
            try:
                unwrapped = inspect.unwrap(func)
            except ValueError:
                unwrapped = func
            code_obj = getattr(unwrapped, "__code__", None)
            if not isinstance(code_obj, CodeType):
                return list(orig_get_nonlocals(func))

            if code_obj not in ast_nonlocals_cache:
                try:
                    source = inspect.getsource(func)
                    tree = ast.parse(textwrap.dedent(source))
                    visitor = nonlocal_visitor_cls()
                    visitor.visit(tree)
                    ast_nonlocals_cache[code_obj] = frozenset(visitor.nonlocals)
                except (SyntaxError, TypeError, OSError, SystemError):
                    ast_nonlocals_cache[code_obj] = None

            nonlocal_names = ast_nonlocals_cache[code_obj]
            if nonlocal_names is None:
                return []

            try:
                closure = (
                    inspect.getclosurevars(func.__wrapped__)
                    if hasattr(func, "__wrapped__") and callable(func.__wrapped__)
                    else inspect.getclosurevars(func)
                )
            except (SyntaxError, TypeError, OSError, SystemError):
                return []

            values: list[Any] = []
            candidates = {**closure.globals, **closure.nonlocals}
            for name, value in candidates.items():
                if name in nonlocal_names:
                    values.append(value)
                for dotted in nonlocal_names:
                    if "." in dotted and dotted.startswith(name):
                        resolved = value
                        for part in dotted.split(".")[1:]:
                            if resolved is None:
                                break
                            try:
                                resolved = getattr(resolved, part)
                            except AttributeError:
                                break
                        else:
                            values.append(resolved)
            return values

        mp.setattr(lg_utils, "get_function_nonlocals", _cached_get_function_nonlocals)

    # 2. Cache parsed/indexed default bundled seed catalogs after the first real disk load.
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

    # 3. Cache the static compiled LangGraph StateGraph topology across ShoppingAssistantWorkflow
    #    instances while dispatching every node/edge dynamically to the active instance.
    workflow_cls = graph_module.ShoppingAssistantWorkflow
    orig_build_graph = workflow_cls._build_graph
    orig_run_turn = workflow_cls.run_turn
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

    # 4. Cache default read-only CA-bundle SSLContext for offline httpx clients.
    try:
        from httpx import _config as httpx_config
        from httpx._transports import default as httpx_default_transport
    except ImportError:  # pragma: no cover - defensive guard
        httpx_config = None  # type: ignore[assignment]
        httpx_default_transport = None  # type: ignore[assignment]

    if httpx_config is not None and hasattr(httpx_config, "create_ssl_context"):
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
        if httpx_default_transport is not None and hasattr(
            httpx_default_transport, "create_ssl_context"
        ):
            mp.setattr(
                httpx_default_transport,
                "create_ssl_context",
                _cached_create_ssl_context,
            )

    # 5. Cache static AppSettings field-descriptor metadata in pydantic_settings (never env values).
    try:
        from pydantic_settings.sources import base as ps_base
        from pydantic_settings.sources.providers import env as ps_env
    except ImportError:  # pragma: no cover - defensive guard
        ps_base = None  # type: ignore[assignment]
        ps_env = None  # type: ignore[assignment]

    if ps_base is not None and hasattr(
        ps_base.PydanticBaseEnvSettingsSource, "_extract_field_info"
    ):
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

    if ps_env is not None and hasattr(ps_env.EnvSettingsSource, "_field_is_complex"):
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
        mp.undo()
