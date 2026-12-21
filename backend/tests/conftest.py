"""Shared pytest session fixtures to eliminate redundant immutable parsing overhead.

Speeds up offline test runs without altering or weakening any production behavior or
test assertions by memoizing two strictly read-only, immutable computations:
1. Pure syntactic AST nonlocal-name extraction inside LangGraph's ``get_function_nonlocals``
   (keyed by immutable ``CodeType``; live closure/global lookup still runs on every call).
2. Default bundled seed catalog datasets in ``SeedCatalogProvider._load_all_markets`` when
   loading the immutable repository seed directory (custom ``seeds_dir`` paths always read
   and validate fresh from disk).
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Callable, Iterator
from types import CodeType
from typing import Any

import pytest

from commerce_ai.adapters.catalog import seed_provider as seed_provider_module
from commerce_ai.domain.models import CountryCode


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
            cached_default_seeds = (dict(self._datasets), dict(self._indexed))
            return
        datasets, indexed = cached_default_seeds
        self._datasets = dict(datasets)
        self._indexed = dict(indexed)

    mp.setattr(
        seed_provider_module.SeedCatalogProvider,
        "_load_all_markets",
        _cached_load_all_markets,
    )

    try:
        yield
    finally:
        mp.undo()
