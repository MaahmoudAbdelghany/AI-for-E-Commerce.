"""Offline structural tests for load-test dependency group isolation and Locust script."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
PYPROJECT_PATH = BACKEND_DIR / "pyproject.toml"
UV_LOCK_PATH = BACKEND_DIR / "uv.lock"
LOCUSTFILE_PATH = BACKEND_DIR / "loadtest" / "locustfile.py"
BACKEND_DOCKERFILE_PATH = REPO_ROOT / "infra" / "docker" / "backend.Dockerfile"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def test_t1_10_and_t5_3_loadtest_group_isolation_and_lockfile() -> None:
    """T1.10 & T5.3 — locust lives exclusively in [dependency-groups].loadtest; image & CI clean."""
    pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))

    runtime_deps = [dep.lower() for dep in pyproject["project"]["dependencies"]]
    assert not any(dep.startswith("locust") for dep in runtime_deps), (
        "locust must never appear in project.dependencies"
    )

    dep_groups = pyproject.get("dependency-groups", {})
    dev_deps = [dep.lower() for dep in dep_groups.get("dev", [])]
    assert not any(dep.startswith("locust") for dep in dev_deps), (
        "locust must never appear in [dependency-groups].dev"
    )

    loadtest_deps = [dep.lower() for dep in dep_groups.get("loadtest", [])]
    assert any(dep.startswith("locust") for dep in loadtest_deps), (
        "locust must be declared under [dependency-groups].loadtest"
    )

    default_groups = pyproject.get("tool", {}).get("uv", {}).get("default-groups", [])
    assert "loadtest" not in default_groups, "loadtest must not be in tool.uv.default-groups"

    # uv.lock contains locust resolution
    assert UV_LOCK_PATH.is_file()
    lock_text = UV_LOCK_PATH.read_text(encoding="utf-8")
    assert 'name = "locust"' in lock_text

    # Runtime Dockerfile and offline CI must not install loadtest group
    dockerfile_text = BACKEND_DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert "--no-dev" in dockerfile_text
    assert "loadtest" not in dockerfile_text

    ci_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "loadtest" not in ci_text
    assert "locust" not in ci_text


def test_t1_10_locustfile_ast_endpoints_throughput_and_secret_safety() -> None:
    """T1.10 — locustfile.py parses cleanly with 1 req/s, token reuse, 4 routes, zero secrets."""
    assert LOCUSTFILE_PATH.is_file(), f"Missing {LOCUSTFILE_PATH}"
    source = LOCUSTFILE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(LOCUSTFILE_PATH))

    # Module docstring documents mock-provider env vars and smoke/target commands
    docstring = ast.get_docstring(tree) or ""
    for required_doc in (
        "CATALOG_MODE=seed",
        "LLM_MODE=fake",
        "OBSERVABILITY_MODE=noop",
        "RATE_LIMIT_RPM=0",
        "DAILY_SESSION_QUOTA=0",
        "DAILY_IP_QUOTA=0",
        "--headless -u 10",
        "-u 120",
    ):
        assert required_doc in docstring, f"locustfile docstring missing {required_doc!r}"

    # Verify HttpUser subclass, constant_throughput(1), default host, and on_start
    user_classes = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and any(isinstance(base, ast.Name) and base.id == "HttpUser" for base in node.bases)
    ]
    assert len(user_classes) == 1, "Expected one HttpUser subclass in locustfile.py"
    user_cls = user_classes[0]
    method_names = {node.name for node in user_cls.body if isinstance(node, ast.FunctionDef)}
    assert "on_start" in method_names

    assert "constant_throughput(1)" in source
    assert "http://127.0.0.1:8000" in source
    assert "X-Session-Token" in source
    assert "request_id" in source

    for endpoint in ("/api/v1/chat", "/api/v1/chat/stream", "/api/v1/search", "/health"):
        assert endpoint in source, f"locustfile.py missing endpoint {endpoint}"

    for secret_re in (
        r"AIza[0-9A-Za-z_-]{10,}",
        r"gsk_[0-9A-Za-z]{10,}",
        r"sk-[0-9A-Za-z]{10,}",
        r"pk-lf-[0-9A-Za-z_-]{6,}",
        r"sk-lf-[0-9A-Za-z_-]{6,}",
    ):
        assert re.search(secret_re, source) is None
