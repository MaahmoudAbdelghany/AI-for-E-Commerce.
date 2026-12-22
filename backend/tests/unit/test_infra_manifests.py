"""Offline static, schema, and security verification for Feature 4.2 infra & CI manifests.

Covers Validation Criteria:
- T1.4: Dockerfiles & .dockerignore static hardening
- T1.5: docker-compose.yml schema & zero-key demo parity
- T1.6: .github/workflows/ci.yml least-privilege permissions, SHA pinning & CI gates
- T1.7: AWS App Runner (eu-central-1) templates (VPC ingress, DNS egress, autoscaling, no :latest)
- T1.8: AWS ECS Fargate + ALB + WAFv2 (me-central-1) templates (WAF transforms, split IAM, RO FS)
- T1.9: Operator handover runbook completeness (infra/aws/RUNBOOK.md)
- T3.3: Secret & insecure-policy scanner across all infra/CI files (plus negative policy tests)
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterator
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA_DIR = REPO_ROOT / "infra"
DOCKER_DIR = INFRA_DIR / "docker"
APP_RUNNER_DIR = INFRA_DIR / "aws" / "app-runner"
ECS_FARGATE_DIR = INFRA_DIR / "aws" / "ecs-fargate"
OBSERVABILITY_DIR = INFRA_DIR / "aws" / "observability"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
LIVE_EVAL_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "live-evals.yml"
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
DOCKERIGNORE_PATH = REPO_ROOT / ".dockerignore"
RUNBOOK_PATH = INFRA_DIR / "aws" / "RUNBOOK.md"
BACKEND_ENV_EXAMPLE_PATH = REPO_ROOT / "backend" / ".env.example"

CFN_INTRINSIC_TAGS = (
    "!And",
    "!Base64",
    "!Cidr",
    "!Condition",
    "!Equals",
    "!FindInMap",
    "!GetAZs",
    "!GetAtt",
    "!If",
    "!ImportValue",
    "!Join",
    "!Not",
    "!Or",
    "!Ref",
    "!Select",
    "!Split",
    "!Sub",
    "!Transform",
)

SECRET_PREFIX_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google/Gemini API key prefix", re.compile(r"AIza[0-9A-Za-z\-_]{8,}")),
    ("OpenAI/Anthropic key prefix", re.compile(r"(?<![A-Za-z0-9_])sk-(?!lf-)[A-Za-z0-9\-_]{8,}")),
    ("Groq API key prefix", re.compile(r"gsk_[A-Za-z0-9\-_]{8,}")),
    ("Langfuse public key prefix", re.compile(r"pk-lf-[A-Za-z0-9\-_]{6,}")),
    ("Langfuse secret key prefix", re.compile(r"sk-lf-[A-Za-z0-9\-_]{6,}")),
    ("AWS Access Key ID prefix", re.compile(r"AKIA[0-9A-Z]{8,}")),
]

FORBIDDEN_MANAGED_POLICY_MARKERS = (
    "AdministratorAccess",
    "SecretsManagerReadWrite",
    "PowerUserAccess",
    "IAMFullAccess",
)

SHA_PINNED_ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")


_BaseSafeLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _CloudFormationSafeLoader(_BaseSafeLoader):  # type: ignore[valid-type, misc]
    """YAML SafeLoader that safely parses CloudFormation short-form intrinsic tags."""


def _cfn_tag_constructor(
    loader: Any,
    tag_suffix: str,
    node: yaml.Node,
) -> dict[str, Any]:
    key = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    if isinstance(node, yaml.MappingNode):
        return {key: loader.construct_mapping(node, deep=True)}
    return {key: None}


for _tag in CFN_INTRINSIC_TAGS:
    _tag_name = _tag.lstrip("!")
    _CloudFormationSafeLoader.add_constructor(
        _tag,
        lambda loader, node, name=_tag_name: _cfn_tag_constructor(loader, name, node),
    )


@lru_cache(maxsize=64)
def _load_cfn_yaml_cached(resolved_path: str, mtime_ns: int, size: int) -> dict[str, Any]:
    _ = (mtime_ns, size)
    data = yaml.load(
        Path(resolved_path).read_text(encoding="utf-8"),
        Loader=_CloudFormationSafeLoader,
    )
    assert isinstance(data, dict), f"Expected top-level mapping in {resolved_path}"
    return data


def _load_cfn_yaml(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Missing CloudFormation template: {path}"
    stat = path.stat()
    return copy.deepcopy(_load_cfn_yaml_cached(str(path.resolve()), stat.st_mtime_ns, stat.st_size))


@lru_cache(maxsize=64)
def _load_plain_yaml_cached(resolved_path: str, mtime_ns: int, size: int) -> dict[str, Any]:
    _ = (mtime_ns, size)
    data = yaml.load(
        Path(resolved_path).read_text(encoding="utf-8"),
        Loader=_BaseSafeLoader,
    )
    assert isinstance(data, dict), f"Expected top-level mapping in {resolved_path}"
    return data


def _load_plain_yaml(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Missing YAML file: {path}"
    stat = path.stat()
    return copy.deepcopy(
        _load_plain_yaml_cached(str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    )


def _load_json(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Missing JSON file: {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"Expected top-level JSON object in {path}"
    return data


def _parse_compose_env(raw_env: Any) -> dict[str, str]:
    """Normalize Compose `environment` (mapping or list of KEY=VAL) into a dict."""
    if isinstance(raw_env, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw_env.items()}
    if isinstance(raw_env, list):
        parsed: dict[str, str] = {}
        for item in raw_env:
            text = str(item)
            if "=" in text:
                key, val = text.split("=", 1)
                parsed[key.strip()] = val.strip()
            else:
                parsed[text.strip()] = ""
        return parsed
    return {}


def _iter_strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                yield k
            yield from _iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _iter_strings(item)


def _iter_value_strings(obj: Any) -> Iterator[str]:
    """Yield only string values (excluding dict keys like 'Fn::Sub' or 'Ref')."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_value_strings(v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _iter_value_strings(item)


def _flatten_scalars(obj: Any) -> set[Any]:
    out: set[Any] = set()
    if isinstance(obj, dict):
        for v in obj.values():
            out.update(_flatten_scalars(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            out.update(_flatten_scalars(item))
    elif isinstance(obj, (str, int, float, bool)):
        out.add(obj)
    return out


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _extract_ref_logical_id(value: Any) -> str | None:
    """Resolve a CloudFormation Ref or GetAtt target logical ID."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if "Ref" in value and isinstance(value["Ref"], str):
            return value["Ref"]
        get_att = value.get("Fn::GetAtt")
        if isinstance(get_att, list) and get_att and isinstance(get_att[0], str):
            return get_att[0]
        if isinstance(get_att, str) and "." in get_att:
            return get_att.split(".", 1)[0]
    return None


def _iter_role_statements(role_props: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for policy in role_props.get("Policies", []) or []:
        if not isinstance(policy, dict):
            continue
        doc = policy.get("PolicyDocument", {})
        if isinstance(doc, dict):
            for stmt in doc.get("Statement", []) or []:
                if isinstance(stmt, dict):
                    yield stmt


def _iter_iam_statements(template: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    resources = template.get("Resources", {})
    if not isinstance(resources, dict):
        return
    for logical_id, resource in resources.items():
        if not isinstance(resource, dict):
            continue
        res_type = resource.get("Type")
        props = resource.get("Properties", {})
        if not isinstance(props, dict):
            continue
        if res_type == "AWS::IAM::Role":
            for stmt in _iter_role_statements(props):
                yield str(logical_id), stmt
        elif res_type in {"AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"}:
            doc = props.get("PolicyDocument", {})
            if isinstance(doc, dict):
                for stmt in doc.get("Statement", []) or []:
                    if isinstance(stmt, dict):
                        yield str(logical_id), stmt


def _contains_wildcard(value: Any) -> bool:
    return any("*" in s for s in _iter_value_strings(value))


def _assert_iam_least_privilege(
    template: dict[str, Any],
    template_name: str,
    *,
    require_statements: bool = True,
) -> None:
    resources = template.get("Resources", {})
    assert isinstance(resources, dict), f"{template_name}: missing Resources"

    # Validate ManagedPolicyArns on every IAM role
    for logical_id, res in resources.items():
        if not isinstance(res, dict) or res.get("Type") != "AWS::IAM::Role":
            continue
        props = res.get("Properties", {})
        if not isinstance(props, dict):
            continue
        for managed_arn in _as_list(props.get("ManagedPolicyArns")):
            arn_text = " ".join(_iter_value_strings(managed_arn))
            for forbidden in FORBIDDEN_MANAGED_POLICY_MARKERS:
                assert forbidden not in arn_text, (
                    f"{template_name}: IAM role `{logical_id}` attaches overly broad managed "
                    f"policy `{forbidden}`: {managed_arn!r}"
                )

    statements = list(_iter_iam_statements(template))
    if require_statements:
        assert statements, f"{template_name}: expected IAM inline/managed policy statements"

    for role_id, stmt in statements:
        actions = [str(a) for a in _as_list(stmt.get("Action"))]
        stmt_resources = _as_list(stmt.get("Resource"))

        # Block blanket admin wildcard (`Action: "*"` with any wildcard Resource)
        if any(a == "*" for a in actions):
            for res in stmt_resources:
                assert not _contains_wildcard(res), (
                    f"{template_name}: IAM `{role_id}` grants wildcard Action '*' "
                    f"on wildcard Resource {res!r}"
                )

        # Block wildcard Secrets Manager actions or ANY `*` inside Secrets Manager resources
        secrets_actions = [a for a in actions if a.lower().startswith("secretsmanager:")]
        if secrets_actions:
            for action in secrets_actions:
                assert "*" not in action, (
                    f"{template_name}: IAM `{role_id}` uses wildcard Secrets Manager "
                    f"action `{action}`"
                )
            assert stmt_resources, (
                f"{template_name}: IAM `{role_id}` secretsmanager statement has empty Resource"
            )
            for res in stmt_resources:
                assert not _contains_wildcard(res), (
                    f"{template_name}: IAM `{role_id}` uses wildcard '*' inside Secrets Manager "
                    f"Resource {res!r}"
                )


def _extract_final_dockerfile_user(dockerfile_text: str) -> str | None:
    """Return the final USER directive strictly inside the last FROM build stage."""
    stages = re.split(r"(?mi)^\s*FROM\b", dockerfile_text)
    if len(stages) < 2:
        return None
    final_stage = stages[-1]
    users = re.findall(r"(?mi)^\s*USER\s+([^\s#]+)", final_stage)
    return users[-1].strip() if users else None


def _resolve_public_alb_sg_ids(template: dict[str, Any]) -> set[str]:
    """Identify Security Groups attached to internet-facing ALB resources strictly by reference."""
    resources = template.get("Resources", {})
    if not isinstance(resources, dict):
        return set()
    public_alb_sgs: set[str] = set()
    for res in resources.values():
        if not isinstance(res, dict):
            continue
        if res.get("Type") != "AWS::ElasticLoadBalancingV2::LoadBalancer":
            continue
        props = res.get("Properties", {})
        if not isinstance(props, dict):
            continue
        if str(props.get("Scheme", "")).lower() != "internet-facing":
            continue
        for sg_ref in _as_list(props.get("SecurityGroups")):
            sg_id = _extract_ref_logical_id(sg_ref)
            if sg_id:
                public_alb_sgs.add(sg_id)
    return public_alb_sgs


def _assert_private_security_groups_block_public_ingress(
    template: dict[str, Any],
    template_name: str,
    *,
    min_total_sgs: int = 1,
    min_private_sgs: int = 1,
) -> None:
    resources = template.get("Resources", {})
    assert isinstance(resources, dict)

    sg_resources: dict[str, dict[str, Any]] = {
        str(lid): res
        for lid, res in resources.items()
        if isinstance(res, dict) and res.get("Type") == "AWS::EC2::SecurityGroup"
    }
    assert len(sg_resources) >= min_total_sgs, (
        f"{template_name}: expected at least {min_total_sgs} Security Group(s), "
        f"found {len(sg_resources)}"
    )

    public_alb_sg_ids = _resolve_public_alb_sg_ids(template)

    private_sgs_found = 0
    for lid, res in sg_resources.items():
        if lid in public_alb_sg_ids:
            continue
        private_sgs_found += 1
        props = res.get("Properties", {})
        if not isinstance(props, dict):
            continue
        for rule in props.get("SecurityGroupIngress", []) or []:
            if not isinstance(rule, dict):
                continue
            cidr4 = str(rule.get("CidrIp", ""))
            cidr6 = str(rule.get("CidrIpv6", ""))
            assert cidr4 != "0.0.0.0/0", (
                f"{template_name}: private SG `{lid}` allows public 0.0.0.0/0 ingress"
            )
            assert cidr6 != "::/0", (
                f"{template_name}: private SG `{lid}` allows public ::/0 ingress"
            )

    # Audit every standalone AWS::EC2::SecurityGroupIngress targeting a non-public-ALB SG
    for lid, res in resources.items():
        if not isinstance(res, dict) or res.get("Type") != "AWS::EC2::SecurityGroupIngress":
            continue
        props = res.get("Properties", {})
        if not isinstance(props, dict):
            continue
        target_sg_id = _extract_ref_logical_id(props.get("GroupId"))
        if target_sg_id in public_alb_sg_ids:
            continue
        assert str(props.get("CidrIp", "")) != "0.0.0.0/0", (
            f"{template_name}: standalone ingress `{lid}` allows 0.0.0.0/0 to private SG "
            f"`{target_sg_id}`"
        )
        assert str(props.get("CidrIpv6", "")) != "::/0", (
            f"{template_name}: standalone ingress `{lid}` allows ::/0 "
            f"to private SG `{target_sg_id}`"
        )

    assert private_sgs_found >= min_private_sgs, (
        f"{template_name}: expected at least {min_private_sgs} private Security Group(s), "
        f"found {private_sgs_found}"
    )


# ---------------------------------------------------------------------------
# T1.4 — Dockerfiles & .dockerignore static hardening
# ---------------------------------------------------------------------------


def test_t1_4_backend_dockerfile_hardening() -> None:
    path = DOCKER_DIR / "backend.Dockerfile"
    assert path.is_file(), f"Missing {path}"
    content = path.read_text(encoding="utf-8")

    from_stages = re.findall(r"(?mi)^\s*FROM\s+", content)
    assert len(from_stages) >= 2, "backend.Dockerfile must use multi-stage builds (>=2 FROM)"
    assert "3.11" in content, "backend.Dockerfile must target Python 3.11"
    assert "uv sync" in content and "--frozen" in content and "--no-dev" in content, (
        "backend.Dockerfile must install locked production deps with `uv sync --frozen --no-dev`"
    )

    final_user = _extract_final_dockerfile_user(content)
    assert final_user is not None, "backend.Dockerfile final stage must set a non-root USER"
    assert final_user.lower() not in {"root", "0", "0:0"}, (
        f"backend.Dockerfile final USER must be non-root, got {final_user!r}"
    )

    assert re.search(r"(?mi)^\s*HEALTHCHECK\b", content), (
        "backend.Dockerfile must define HEALTHCHECK"
    )
    assert "/health" in content, "backend.Dockerfile HEALTHCHECK must probe /health"
    assert "8000" in content, "backend.Dockerfile must expose/run on port 8000"
    assert "uvicorn" in content and "--no-proxy-headers" in content, (
        "backend.Dockerfile must run uvicorn with --no-proxy-headers so TRUSTED_PROXY_CIDRS "
        "in middleware.py is the single proxy-trust boundary"
    )
    assert not re.search(r"(?mi)^\s*COPY\s+[^\n]*\.env\b", content), (
        "backend.Dockerfile must never COPY .env files into the image"
    )


def test_t1_4_frontend_dockerfile_hardening() -> None:
    path = DOCKER_DIR / "frontend.Dockerfile"
    assert path.is_file(), f"Missing {path}"
    content = path.read_text(encoding="utf-8")

    from_stages = re.findall(r"(?mi)^\s*FROM\s+", content)
    assert len(from_stages) >= 2, "frontend.Dockerfile must use multi-stage builds (>=2 FROM)"
    assert "node:24" in content.lower(), "frontend.Dockerfile must use Node 24 base image"
    assert "npm ci" in content, "frontend.Dockerfile must use locked `npm ci`"
    assert ".next/standalone" in content and ".next/static" in content, (
        "frontend.Dockerfile must copy Next.js standalone and static outputs"
    )

    final_user = _extract_final_dockerfile_user(content)
    assert final_user is not None, "frontend.Dockerfile final stage must set a non-root USER"
    assert final_user.lower() not in {"root", "0", "0:0"}, (
        f"frontend.Dockerfile final USER must be non-root, got {final_user!r}"
    )

    unwrapped = re.sub(r"\\\r?\n", " ", content)
    hc_match = re.search(r"(?mi)^\s*HEALTHCHECK\b.*$", unwrapped)
    assert hc_match is not None, "frontend.Dockerfile must define HEALTHCHECK"
    hc_block = hc_match.group(0)
    assert "http://127.0.0.1:3000/" in hc_block, (
        "frontend.Dockerfile HEALTHCHECK must probe local liveness http://127.0.0.1:3000/"
    )
    assert "/api/health" not in hc_block, (
        "frontend.Dockerfile HEALTHCHECK must not couple liveness to /api/health (INV-08)"
    )

    assert "3000" in content, "frontend.Dockerfile must expose/run on port 3000"
    assert "HOSTNAME" in content, "frontend.Dockerfile must bind HOSTNAME (0.0.0.0)"

    # Must not bake a hardcoded NEXT_PUBLIC_API_BASE_URL at build time
    assert not re.search(r"(?mi)^\s*(ARG|ENV)\s+NEXT_PUBLIC_API_BASE_URL\s*=\s*\S+", content), (
        "frontend.Dockerfile must not hardcode NEXT_PUBLIC_API_BASE_URL at build time"
    )
    assert not re.search(r"(?mi)^\s*COPY\s+[^\n]*\.env\b", content), (
        "frontend.Dockerfile must never COPY .env files into the image"
    )


def test_t1_4_dockerignore_excludes_secrets_and_dev_artifacts() -> None:
    assert DOCKERIGNORE_PATH.is_file(), f"Missing {DOCKERIGNORE_PATH}"
    lines = [
        line.strip()
        for line in DOCKERIGNORE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    joined = "\n".join(lines)

    assert ".git" in lines or ".git/" in lines, ".dockerignore must exclude .git"
    assert any(line.startswith(".env") for line in lines), ".dockerignore must exclude .env*"
    assert any(".venv" in line for line in lines), ".dockerignore must exclude .venv"
    assert any("node_modules" in line for line in lines), ".dockerignore must exclude node_modules"
    assert any(".next" in line for line in lines), ".dockerignore must exclude .next"
    assert any(".db" in line for line in lines), ".dockerignore must exclude local SQLite *.db"
    assert any(line.rstrip("/") == "spec" for line in lines), ".dockerignore must exclude spec/"
    assert any(line.rstrip("/") == ".agents" for line in lines), (
        ".dockerignore must exclude .agents/"
    )
    assert "__pycache__" in joined, ".dockerignore must exclude __pycache__"
    assert any("*.pem" in line for line in lines), ".dockerignore must exclude *.pem keys"
    assert any("*.key" in line for line in lines), ".dockerignore must exclude *.key secrets"
    assert any(line.rstrip("/") == ".aws" for line in lines), ".dockerignore must exclude .aws/"


def test_t1_4_negative_dockerfile_user_only_in_builder_stage_fails() -> None:
    """Negative test (#16): a USER directive in stage 1 without USER in stage 2 must return None."""
    bad_dockerfile = (
        "FROM python:3.11-slim AS builder\n"
        "USER appuser\n"
        "RUN echo build\n"
        "FROM python:3.11-slim AS runtime\n"
        'CMD ["uvicorn", "commerce_ai.main:app"]\n'
    )
    assert _extract_final_dockerfile_user(bad_dockerfile) is None


# ---------------------------------------------------------------------------
# T1.5 — docker-compose.yml schema & zero-key demo parity
# ---------------------------------------------------------------------------


def test_t1_5_docker_compose_schema_and_parity() -> None:
    compose = _load_plain_yaml(COMPOSE_PATH)
    services = compose.get("services")
    assert isinstance(services, dict), "docker-compose.yml must define `services`"

    for svc_name in ("postgres", "redis", "backend", "frontend"):
        assert svc_name in services, f"docker-compose.yml missing service `{svc_name}`"
        assert isinstance(services[svc_name], dict)

    # Postgres
    pg = services["postgres"]
    assert str(pg.get("image", "")).startswith("postgres:16"), "postgres must use postgres:16*"
    assert "healthcheck" in pg, "postgres must define a healthcheck"
    assert "pg_isready" in " ".join(_iter_strings(pg["healthcheck"])), (
        "postgres healthcheck must use pg_isready"
    )
    assert pg.get("volumes"), "postgres must mount a persistent named volume"
    top_volumes = compose.get("volumes")
    assert isinstance(top_volumes, dict) and top_volumes, (
        "docker-compose.yml must declare top-level named volume(s) for postgres"
    )

    # Redis
    redis_svc = services["redis"]
    assert str(redis_svc.get("image", "")).startswith("redis:7"), "redis must use redis:7*"
    assert "healthcheck" in redis_svc, "redis must define a healthcheck"
    redis_hc_text = " ".join(_iter_strings(redis_svc["healthcheck"])).lower()
    assert "redis-cli" in redis_hc_text and "ping" in redis_hc_text, (
        "redis healthcheck must use redis-cli ping"
    )

    # Backend
    backend = services["backend"]
    backend_build = backend.get("build", {})
    assert "infra/docker/backend.Dockerfile" in " ".join(_iter_strings(backend_build)), (
        "backend service must build from infra/docker/backend.Dockerfile"
    )
    backend_deps = backend.get("depends_on", {})
    assert isinstance(backend_deps, dict), "backend depends_on must use condition mapping"
    for dep in ("postgres", "redis"):
        assert dep in backend_deps, f"backend must depend_on {dep}"
        assert backend_deps[dep].get("condition") == "service_healthy", (
            f"backend depends_on.{dep} must require condition: service_healthy"
        )
    backend_ports = [str(p) for p in _as_list(backend.get("ports"))]
    assert any(p.startswith("127.0.0.1:") and ":8000" in p for p in backend_ports), (
        f"backend ports must bind loopback 127.0.0.1:8000:8000, got {backend_ports!r}"
    )
    backend_env = _parse_compose_env(backend.get("environment"))
    assert "redis://redis:6379/0" in backend_env.get("REDIS_URL", ""), (
        "backend REDIS_URL must point to redis://redis:6379/0"
    )
    db_url = backend_env.get("DATABASE_URL", "")
    assert "postgresql+asyncpg://" in db_url and "postgres" in db_url, (
        "backend DATABASE_URL must use postgresql+asyncpg pointing to postgres service"
    )
    for mode_var in ("CATALOG_MODE", "LLM_MODE", "OBSERVABILITY_MODE"):
        val = backend_env.get(mode_var, "")
        assert val == "auto" or ":-auto}" in val, (
            f"backend {mode_var} must default to 'auto' for zero-key offline parity, got {val!r}"
        )
    assert "RATE_LIMIT_KEY_PREFIX" in backend_env, (
        "backend environment must forward RATE_LIMIT_KEY_PREFIX"
    )
    assert "RATE_LIMIT_REDIS_COOLDOWN_SECONDS" in backend_env, (
        "backend environment must forward RATE_LIMIT_REDIS_COOLDOWN_SECONDS"
    )
    assert "healthcheck" in backend, "backend service must define a healthcheck"
    assert "/health" in " ".join(_iter_strings(backend["healthcheck"]))

    # Frontend
    frontend = services["frontend"]
    frontend_build = frontend.get("build", {})
    assert "infra/docker/frontend.Dockerfile" in " ".join(_iter_strings(frontend_build)), (
        "frontend service must build from infra/docker/frontend.Dockerfile"
    )
    frontend_deps = frontend.get("depends_on", {})
    assert isinstance(frontend_deps, dict) and "backend" in frontend_deps
    assert frontend_deps["backend"].get("condition") == "service_healthy", (
        "frontend depends_on.backend must require condition: service_healthy"
    )
    frontend_ports = [str(p) for p in _as_list(frontend.get("ports"))]
    assert any(p.startswith("127.0.0.1:") and ":3000" in p for p in frontend_ports), (
        f"frontend ports must bind loopback 127.0.0.1:3000:3000, got {frontend_ports!r}"
    )
    frontend_env = _parse_compose_env(frontend.get("environment"))
    assert "http://backend:8000" in frontend_env.get("BACKEND_API_URL", ""), (
        "frontend BACKEND_API_URL must resolve to http://backend:8000"
    )
    trust_proxy = frontend_env.get("TRUST_PROXY_HEADERS", "").lower()
    assert trust_proxy in {"false", "${trust_proxy_headers:-false}"}, (
        f"frontend TRUST_PROXY_HEADERS must default to false locally, got {trust_proxy!r}"
    )
    assert "healthcheck" in frontend, "frontend service must define a healthcheck"
    fe_hc_text = " ".join(_iter_strings(frontend["healthcheck"]))
    assert "http://127.0.0.1:3000/" in fe_hc_text, (
        "frontend compose healthcheck must probe local liveness http://127.0.0.1:3000/"
    )
    assert "/api/health" not in fe_hc_text, (
        "frontend compose healthcheck must not couple liveness to /api/health (INV-08)"
    )


# ---------------------------------------------------------------------------
# T1.6 — .github/workflows/ci.yml security & gate check
# ---------------------------------------------------------------------------


def test_t1_6_github_actions_ci_security_and_gates() -> None:
    workflow = _load_plain_yaml(CI_WORKFLOW_PATH)

    # PyYAML YAML 1.1 parses unquoted top-level `on:` as boolean True
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict), "CI workflow must define `on:` triggers"
    assert "push" in triggers and "pull_request" in triggers, (
        "CI workflow must trigger on both push and pull_request"
    )
    push_branches = triggers["push"].get("branches", [])
    pr_branches = triggers["pull_request"].get("branches", [])
    assert "main" in push_branches and any("phase/" in str(b) for b in push_branches), (
        "CI push trigger must cover `main` and `phase/**`"
    )
    assert "main" in pr_branches, "CI pull_request trigger must cover `main`"

    # Strict least-privilege permissions
    permissions = workflow.get("permissions")
    assert permissions == {"contents": "read"}, (
        f"CI top-level permissions must be strictly {{'contents': 'read'}}, got {permissions!r}"
    )

    concurrency = workflow.get("concurrency")
    assert isinstance(concurrency, dict) and concurrency.get("cancel-in-progress") is True, (
        "CI workflow must configure concurrency with cancel-in-progress: true"
    )

    jobs = workflow.get("jobs", {})
    assert isinstance(jobs, dict)
    for job_name in ("backend-quality", "frontend-quality", "docker-verify"):
        assert job_name in jobs, f"CI workflow missing required job `{job_name}`"
        job_perms = jobs[job_name].get("permissions")
        if job_perms is not None:
            assert job_perms == {"contents": "read"}, (
                f"CI job `{job_name}` must not escalate permissions: {job_perms!r}"
            )

    # Every `uses:` action must be pinned to a full 40-char commit SHA
    uses_entries: list[str] = []
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps", []) or []:
            if isinstance(step, dict) and "uses" in step:
                action_ref = str(step["uses"]).strip()
                uses_entries.append(action_ref)
                assert SHA_PINNED_ACTION_RE.match(action_ref), (
                    f"CI job `{job_name}` uses unpinned GitHub Action `{action_ref}` "
                    "(must be pinned to a 40-char commit SHA)"
                )
    assert uses_entries, "CI workflow must define pinned `uses:` actions"

    def _job_run_commands(job: dict[str, Any]) -> str:
        steps = job.get("steps", []) or []
        return "\n".join(str(s.get("run", "")) for s in steps if isinstance(s, dict))

    # backend-quality gates
    be_runs = _job_run_commands(jobs["backend-quality"])
    assert "uv lock" in be_runs and "--check" in be_runs, "backend-quality must run uv lock --check"
    assert "ruff check" in be_runs, "backend-quality must run ruff check"
    assert "ruff format" in be_runs and "--check" in be_runs, (
        "backend-quality must run ruff format --check"
    )
    assert "mypy src" in be_runs, "backend-quality must run mypy src"
    assert "pytest" in be_runs, "backend-quality must run pytest"
    assert "tests/evals" in be_runs, "backend-quality must run mandatory `pytest tests/evals`"

    # frontend-quality gates
    fe_runs = _job_run_commands(jobs["frontend-quality"])
    assert "npm ci" in fe_runs or ("npm" in fe_runs and " ci" in fe_runs), (
        "frontend-quality must run npm ci"
    )
    assert "run lint" in fe_runs, "frontend-quality must run lint"
    assert "run typecheck" in fe_runs, "frontend-quality must run typecheck"
    assert "test" in fe_runs, "frontend-quality must run tests"
    assert "run build" in fe_runs, "frontend-quality must run build"

    # docker-verify gates
    docker_job = jobs["docker-verify"]
    docker_needs = _as_list(docker_job.get("needs"))
    assert "backend-quality" in docker_needs and "frontend-quality" in docker_needs, (
        "docker-verify must depend on both backend-quality and frontend-quality"
    )
    docker_runs = _job_run_commands(docker_job)
    assert "docker compose config" in docker_runs, "docker-verify must run docker compose config"
    assert "infra/docker/backend.Dockerfile" in docker_runs, (
        "docker-verify must build infra/docker/backend.Dockerfile"
    )
    assert "infra/docker/frontend.Dockerfile" in docker_runs, (
        "docker-verify must build infra/docker/frontend.Dockerfile"
    )


# ---------------------------------------------------------------------------
# T1.7 — AWS App Runner (eu-central-1) templates check
# ---------------------------------------------------------------------------


def _assert_apprunner_autoscaling_bounds(template: dict[str, Any]) -> None:
    params = template.get("Parameters", {})
    assert isinstance(params, dict)
    for req_param in (
        "AutoScalingMinSize",
        "AutoScalingMaxSize",
        "AutoScalingMaxConcurrency",
        "SaleMode",
    ):
        assert req_param in params, f"App Runner template missing parameter `{req_param}`"

    min_p = params["AutoScalingMinSize"]
    max_p = params["AutoScalingMaxSize"]
    conc_p = params["AutoScalingMaxConcurrency"]
    assert min_p.get("Type") == "Number" and min_p.get("Default") == 1
    assert isinstance(min_p.get("MaxValue"), int) and min_p["MaxValue"] <= 10
    assert max_p.get("Type") == "Number"
    assert isinstance(max_p.get("Default"), int) and max_p["Default"] <= 5
    assert isinstance(max_p.get("MaxValue"), int) and max_p["MaxValue"] <= 10
    assert conc_p.get("Type") == "Number" and conc_p.get("Default") == 100

    sale_p = params["SaleMode"]
    assert sale_p.get("Default") == "false"
    assert set(sale_p.get("AllowedValues") or []) == {"true", "false"}

    resources = template.get("Resources", {})
    asg_list = [
        res
        for res in resources.values()
        if isinstance(res, dict) and res.get("Type") == "AWS::AppRunner::AutoScalingConfiguration"
    ]
    assert len(asg_list) >= 1
    asg_props = asg_list[0].get("Properties", {})
    assert asg_props.get("MinSize") == {"Ref": "AutoScalingMinSize"}
    assert asg_props.get("MaxSize") == {"Ref": "AutoScalingMaxSize"}
    assert asg_props.get("MaxConcurrency") == {"Ref": "AutoScalingMaxConcurrency"}

    backend_svc = resources.get("BackendAppRunnerService", {})
    env_vars = (
        backend_svc.get("Properties", {})
        .get("SourceConfiguration", {})
        .get("ImageRepository", {})
        .get("ImageConfiguration", {})
        .get("RuntimeEnvironmentVariables", [])
    )
    assert any(
        isinstance(item, dict)
        and item.get("Name") == "SALE_MODE"
        and item.get("Value") == {"Ref": "SaleMode"}
        for item in env_vars
    ), "BackendAppRunnerService must inject SALE_MODE from !Ref SaleMode"


def _assert_ecs_autoscaling_and_sale_mode(template: dict[str, Any]) -> None:
    params = template.get("Parameters", {})
    assert isinstance(params, dict)
    for req_param in (
        "ServiceMinCapacity",
        "ServiceMaxCapacity",
        "CpuTargetUtilization",
        "AlbRequestsPerTarget",
        "SaleMode",
    ):
        assert req_param in params, f"ECS template missing parameter `{req_param}`"

    min_p = params["ServiceMinCapacity"]
    max_p = params["ServiceMaxCapacity"]
    cpu_p = params["CpuTargetUtilization"]
    alb_p = params["AlbRequestsPerTarget"]
    sale_p = params["SaleMode"]

    assert min_p.get("Type") == "Number" and min_p.get("Default") == 1
    assert isinstance(min_p.get("MaxValue"), int) and min_p["MaxValue"] <= 10
    assert max_p.get("Type") == "Number"
    assert isinstance(max_p.get("Default"), int) and max_p["Default"] <= 5
    assert isinstance(max_p.get("MaxValue"), int) and max_p["MaxValue"] <= 10
    assert cpu_p.get("Type") == "Number" and cpu_p.get("Default") == 60
    assert alb_p.get("Type") == "Number" and alb_p.get("Default") == 1200
    assert sale_p.get("Default") == "false"
    assert set(sale_p.get("AllowedValues") or []) == {"true", "false"}

    resources = template.get("Resources", {})
    backend_td = resources.get("BackendTaskDefinition", {})
    be_env = (
        backend_td.get("Properties", {}).get("ContainerDefinitions", [{}])[0].get("Environment", [])
    )
    assert any(
        isinstance(item, dict)
        and item.get("Name") == "SALE_MODE"
        and item.get("Value") == {"Ref": "SaleMode"}
        for item in be_env
    ), "BackendTaskDefinition must inject SALE_MODE from !Ref SaleMode"

    for svc_id in ("BackendService", "FrontendService"):
        svc_props = resources[svc_id]["Properties"]
        assert svc_props.get("DesiredCount") == {"Ref": "ServiceMinCapacity"}
        dep_cfg = svc_props.get("DeploymentConfiguration", {})
        assert dep_cfg.get("MinimumHealthyPercent") == 100

    targets = {
        lid: res["Properties"]
        for lid, res in resources.items()
        if (
            isinstance(res, dict)
            and res.get("Type") == "AWS::ApplicationAutoScaling::ScalableTarget"
        )
    }
    assert len(targets) == 2, f"Expected 2 ECS ScalableTargets, got {list(targets.keys())}"
    for tid, tprops in targets.items():
        assert "RoleARN" not in tprops, f"{tid} must omit RoleARN and use service-linked role"
        assert tprops.get("ServiceNamespace") == "ecs"
        assert tprops.get("ScalableDimension") == "ecs:service:DesiredCount"
        assert tprops.get("MinCapacity") == {"Ref": "ServiceMinCapacity"}
        assert tprops.get("MaxCapacity") == {"Ref": "ServiceMaxCapacity"}

    policies = [
        (lid, res["Properties"])
        for lid, res in resources.items()
        if isinstance(res, dict) and res.get("Type") == "AWS::ApplicationAutoScaling::ScalingPolicy"
    ]
    assert len(policies) == 4, f"Expected 4 ECS ScalingPolicies (CPU+ALB x 2), got {len(policies)}"
    cpu_policies = [
        p
        for _, p in policies
        if p.get("TargetTrackingScalingPolicyConfiguration", {})
        .get("PredefinedMetricSpecification", {})
        .get("PredefinedMetricType")
        == "ECSServiceAverageCPUUtilization"
    ]
    alb_policies = [
        p
        for _, p in policies
        if p.get("TargetTrackingScalingPolicyConfiguration", {})
        .get("PredefinedMetricSpecification", {})
        .get("PredefinedMetricType")
        == "ALBRequestCountPerTarget"
    ]
    assert len(cpu_policies) == 2
    assert len(alb_policies) == 2
    for cp in cpu_policies:
        assert cp["PolicyType"] == "TargetTrackingScaling"
        assert cp["TargetTrackingScalingPolicyConfiguration"]["TargetValue"] == {
            "Ref": "CpuTargetUtilization"
        }
    alb_labels: list[str] = []
    for ap in alb_policies:
        assert ap["PolicyType"] == "TargetTrackingScaling"
        cfg = ap["TargetTrackingScalingPolicyConfiguration"]
        assert cfg["TargetValue"] == {"Ref": "AlbRequestsPerTarget"}
        label = str(cfg["PredefinedMetricSpecification"].get("ResourceLabel", ""))
        assert "/" in label
        alb_labels.append(label)
    assert any("InternalBackendAlb" in lbl and "BackendTargetGroup" in lbl for lbl in alb_labels)
    assert any(
        "ApplicationLoadBalancer" in lbl and "FrontendTargetGroup" in lbl for lbl in alb_labels
    )


def test_t1_7_aws_app_runner_templates() -> None:
    cfn_path = APP_RUNNER_DIR / "cloudformation-apprunner.yaml"
    be_cfg_path = APP_RUNNER_DIR / "apprunner-backend.yaml"
    fe_cfg_path = APP_RUNNER_DIR / "apprunner-frontend.yaml"

    template = _load_cfn_yaml(cfn_path)
    assert "AWSTemplateFormatVersion" in template
    assert "Parameters" in template and isinstance(template["Parameters"], dict)
    resources = template.get("Resources", {})
    assert isinstance(resources, dict) and resources

    by_type: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for logical_id, res in resources.items():
        if isinstance(res, dict) and "Type" in res:
            by_type.setdefault(str(res["Type"]), []).append((str(logical_id), res))

    assert len(by_type.get("AWS::ECR::Repository", [])) >= 2, (
        "App Runner CloudFormation must define backend & frontend ECR repositories"
    )
    assert len(by_type.get("AWS::IAM::Role", [])) >= 2, (
        "App Runner CloudFormation must define IAM AccessRole and InstanceRole"
    )
    assert len(by_type.get("AWS::AppRunner::VpcConnector", [])) >= 1, (
        "App Runner CloudFormation must define an AWS::AppRunner::VpcConnector"
    )
    assert len(by_type.get("AWS::EC2::VPCEndpoint", [])) >= 1, (
        "App Runner CloudFormation must define an AWS::EC2::VPCEndpoint for apprunner.requests"
    )
    assert len(by_type.get("AWS::AppRunner::VpcIngressConnection", [])) >= 1, (
        "App Runner CloudFormation must define an AWS::AppRunner::VpcIngressConnection for private "
        "backend ingress"
    )

    # Bounded parameterized autoscaling configuration to prevent runaway cost (A2)
    autoscaling = by_type.get("AWS::AppRunner::AutoScalingConfiguration", [])
    assert len(autoscaling) >= 1, (
        "App Runner CloudFormation must define AWS::AppRunner::AutoScalingConfiguration"
    )
    _assert_apprunner_autoscaling_bounds(template)

    # VPC Connector SG must allow DNS port 53 egress (UDP & TCP) to VPC CIDR
    sg_list = by_type.get("AWS::EC2::SecurityGroup", [])
    egress_rules: list[dict[str, Any]] = []
    for _, sg in sg_list:
        for rule in sg.get("Properties", {}).get("SecurityGroupEgress", []) or []:
            if isinstance(rule, dict):
                egress_rules.append(rule)
    has_udp_53 = any(
        str(r.get("IpProtocol", "")).lower() == "udp"
        and r.get("FromPort") == 53
        and r.get("ToPort") == 53
        for r in egress_rules
    )
    has_tcp_53 = any(
        str(r.get("IpProtocol", "")).lower() == "tcp"
        and r.get("FromPort") == 53
        and r.get("ToPort") == 53
        for r in egress_rules
    )
    assert has_udp_53 and has_tcp_53, (
        "App Runner VPC Connector SecurityGroup must allow UDP 53 and TCP 53 egress for VPC DNS"
    )

    ar_services = by_type.get("AWS::AppRunner::Service", [])
    assert len(ar_services) >= 2, (
        "App Runner CloudFormation must define backend & frontend App Runner services"
    )

    # Never use mutable `:latest` image tags in App Runner CloudFormation
    cfn_text = cfn_path.read_text(encoding="utf-8")
    assert ":latest" not in cfn_text, (
        "App Runner CloudFormation must use immutable image URIs (never `:latest`)"
    )

    hc_paths: list[str] = []
    for _, svc in ar_services:
        hc = svc.get("Properties", {}).get("HealthCheckConfiguration", {})
        if isinstance(hc, dict) and "Path" in hc:
            hc_paths.append(str(hc["Path"]))
    assert "/health" in hc_paths and "/" in hc_paths, (
        f"App Runner services must probe /health (backend) and / (frontend liveness), "
        f"got {hc_paths!r}"
    )

    all_ar_strings = " ".join(_iter_strings(ar_services))
    assert "RuntimeEnvironmentSecrets" in all_ar_strings, (
        "App Runner backend service must inject secrets via RuntimeEnvironmentSecrets"
    )

    _assert_iam_least_privilege(template, cfn_path.name)

    # Verify eu-central-1 target region is documented in App Runner templates
    combined_ar_text = (
        cfn_text + be_cfg_path.read_text(encoding="utf-8") + fe_cfg_path.read_text(encoding="utf-8")
    )
    assert "eu-central-1" in combined_ar_text, (
        "App Runner templates must reference target region eu-central-1"
    )

    # Declarative service descriptors
    be_cfg = _load_plain_yaml(be_cfg_path)
    fe_cfg = _load_plain_yaml(fe_cfg_path)
    be_text = " ".join(_iter_strings(be_cfg))
    fe_scalars = _flatten_scalars(fe_cfg)
    assert "/health" in be_text and ("8000" in be_text or 8000 in _flatten_scalars(be_cfg))
    assert "/" in fe_scalars and ("3000" in " ".join(_iter_strings(fe_cfg)) or 3000 in fe_scalars)


# ---------------------------------------------------------------------------
# T1.8 — AWS ECS Fargate + ALB + WAFv2 (me-central-1) templates check
# ---------------------------------------------------------------------------


def test_t1_8_aws_ecs_fargate_cloudformation_and_waf() -> None:
    cfn_path = ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml"
    template = _load_cfn_yaml(cfn_path)
    assert "AWSTemplateFormatVersion" in template
    resources = template.get("Resources", {})
    assert isinstance(resources, dict) and resources

    raw_text = cfn_path.read_text(encoding="utf-8")
    assert "me-central-1" in raw_text, "ECS Fargate stack must target me-central-1"

    by_type: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for logical_id, res in resources.items():
        if isinstance(res, dict) and "Type" in res:
            by_type.setdefault(str(res["Type"]), []).append((str(logical_id), res))

    # Security groups: strict resolution via internet-facing ALB; all 5 private SGs audited
    _assert_private_security_groups_block_public_ingress(
        template,
        cfn_path.name,
        min_total_sgs=6,
        min_private_sgs=5,
    )

    # Least-privilege IAM ExecutionRole(s) & TaskRole
    iam_roles = by_type.get("AWS::IAM::Role", [])
    assert len(iam_roles) >= 3, (
        "ECS stack must define separate BackendExecutionRole, FrontendTaskExecutionRole & TaskRole"
    )
    _assert_iam_least_privilege(template, cfn_path.name)

    # FrontendTaskExecutionRole must have ZERO Secrets Manager permissions
    fe_exec_roles = [(lid, res) for lid, res in iam_roles if lid == "FrontendTaskExecutionRole"]
    assert fe_exec_roles, "ECS stack must define dedicated `FrontendTaskExecutionRole`"
    fe_role_text = " ".join(_iter_value_strings(fe_exec_roles[0][1])).lower()
    assert "secretsmanager" not in fe_role_text, (
        "FrontendTaskExecutionRole must have ZERO secretsmanager permissions"
    )

    # ALB + Target Groups (backend /health, frontend / liveness)
    assert by_type.get("AWS::ElasticLoadBalancingV2::LoadBalancer"), "ECS stack must define ALB"
    target_groups = by_type.get("AWS::ElasticLoadBalancingV2::TargetGroup", [])
    assert len(target_groups) >= 2, "ECS stack must define backend and frontend TargetGroups"
    tg_hc_paths = [
        str(tg.get("Properties", {}).get("HealthCheckPath", "")) for _, tg in target_groups
    ]
    assert "/health" in tg_hc_paths and "/" in tg_hc_paths, (
        f"ALB TargetGroups must probe /health (backend) and / (frontend liveness), "
        f"got {tg_hc_paths!r}"
    )

    # ECS Cluster, TaskDefinitions (ReadonlyRootFilesystem + Drop ALL), & Services
    assert by_type.get("AWS::ECS::Cluster"), "ECS stack must define AWS::ECS::Cluster"
    assert len(by_type.get("AWS::ECS::Service", [])) >= 2, (
        "ECS stack must define backend and frontend AWS::ECS::Service"
    )
    ecs_tds = by_type.get("AWS::ECS::TaskDefinition", [])
    assert len(ecs_tds) >= 2, "ECS stack must define backend & frontend TaskDefinitions"
    for td_id, td in ecs_tds:
        containers = td.get("Properties", {}).get("ContainerDefinitions", []) or []
        assert containers, f"{td_id}: missing ContainerDefinitions"
        for c in containers:
            assert c.get("ReadonlyRootFilesystem") is True, (
                f"{td_id}: container `{c.get('Name')}` must set ReadonlyRootFilesystem: true"
            )
            drop_caps = c.get("LinuxParameters", {}).get("Capabilities", {}).get("Drop", []) or []
            assert "ALL" in [str(cap).upper() for cap in drop_caps], (
                f"{td_id}: container `{c.get('Name')}` must drop ALL Linux capabilities"
            )

    # AWS WAFv2 WebACL + ALB Association
    web_acls = by_type.get("AWS::WAFv2::WebACL", [])
    assert len(web_acls) >= 1, "ECS stack must define AWS::WAFv2::WebACL"
    assert by_type.get("AWS::WAFv2::WebACLAssociation"), (
        "ECS stack must associate WAFv2 WebACL with ALB"
    )

    waf_props = web_acls[0][1].get("Properties", {})
    assert waf_props.get("Scope") == "REGIONAL", "ALB WAFv2 WebACL Scope must be REGIONAL"
    waf_rules = waf_props.get("Rules", [])
    assert isinstance(waf_rules, list) and len(waf_rules) >= 3, (
        "WAFv2 WebACL must include custom rate-based rule + 2 AWS managed rule groups"
    )

    found_rate_rule = False
    found_waf_transforms = False
    found_common_ruleset = False
    found_bad_inputs_ruleset = False

    for rule in waf_rules:
        if not isinstance(rule, dict):
            continue
        stmt = rule.get("Statement", {})
        if not isinstance(stmt, dict):
            continue

        if "RateBasedStatement" in stmt:
            rbs = stmt["RateBasedStatement"]
            if isinstance(rbs, dict) and rbs.get("Limit") == 300:
                scope_down = rbs.get("ScopeDownStatement", {})
                scope_down_text = " ".join(_iter_strings(scope_down))
                if "/api/v1/" in scope_down_text:
                    found_rate_rule = True
                bms = (
                    scope_down.get("ByteMatchStatement", {}) if isinstance(scope_down, dict) else {}
                )
                transforms = bms.get("TextTransformations", []) or []
                t_map = {
                    str(t.get("Type")): int(t.get("Priority", 99))
                    for t in transforms
                    if isinstance(t, dict) and "Type" in t
                }
                if (
                    "URL_DECODE" in t_map
                    and "NORMALIZE_PATH" in t_map
                    and "LOWERCASE" in t_map
                    and t_map["URL_DECODE"] < t_map["NORMALIZE_PATH"] < t_map["LOWERCASE"]
                ):
                    found_waf_transforms = True

        if "ManagedRuleGroupStatement" in stmt:
            mrg = stmt["ManagedRuleGroupStatement"]
            if isinstance(mrg, dict):
                name = str(mrg.get("Name", ""))
                if name == "AWSManagedRulesCommonRuleSet":
                    found_common_ruleset = True
                if name == "AWSManagedRulesKnownBadInputsRuleSet":
                    found_bad_inputs_ruleset = True

    assert found_rate_rule, (
        "WAFv2 WebACL must define a RateBasedStatement with Limit=300 scoped to `/api/v1/`"
    )
    assert found_waf_transforms, (
        "WAFv2 ApiV1RateLimit300Per5Min must chain URL_DECODE -> NORMALIZE_PATH -> LOWERCASE "
        "in TextTransformations"
    )
    assert found_common_ruleset, "WAFv2 WebACL must include AWSManagedRulesCommonRuleSet"
    assert found_bad_inputs_ruleset, (
        "WAFv2 WebACL must include AWSManagedRulesKnownBadInputsRuleSet"
    )


def test_t1_8_ecs_task_definitions_backend_and_frontend() -> None:
    be_path = ECS_FARGATE_DIR / "task-definition-backend.json"
    fe_path = ECS_FARGATE_DIR / "task-definition-frontend.json"

    be_td = _load_json(be_path)
    fe_td = _load_json(fe_path)

    for label, td in (("backend", be_td), ("frontend", fe_td)):
        assert "FARGATE" in (td.get("requiresCompatibilities") or []), (
            f"{label} task definition must require FARGATE compatibility"
        )
        assert td.get("networkMode") == "awsvpc", f"{label} task definition must use awsvpc"
        containers = td.get("containerDefinitions") or []
        assert len(containers) >= 1, f"{label} task definition must define at least 1 container"
        c = containers[0]
        user = str(c.get("user", "")).strip()
        assert user and user.lower() not in {"root", "0", "0:0"}, (
            f"{label} task definition container must run as non-root user, got {user!r}"
        )
        assert c.get("readonlyRootFilesystem") is True, (
            f"{label} task definition container must set readonlyRootFilesystem: true"
        )
        drop_caps = c.get("linuxParameters", {}).get("capabilities", {}).get("drop", []) or []
        assert "ALL" in [str(cap).upper() for cap in drop_caps], (
            f"{label} task definition container must drop ALL Linux capabilities"
        )
        log_cfg = c.get("logConfiguration", {})
        assert log_cfg.get("logDriver") == "awslogs", (
            f"{label} task definition must use awslogs logDriver"
        )
        assert c.get("healthCheck"), f"{label} task definition must define healthCheck"

    # Backend-specific checks
    be_container = be_td["containerDefinitions"][0]
    be_env = {str(item["name"]): str(item["value"]) for item in be_container.get("environment", [])}
    assert "TRUSTED_PROXY_CIDRS" in be_env and be_env["TRUSTED_PROXY_CIDRS"].strip(), (
        "backend task definition must configure TRUSTED_PROXY_CIDRS"
    )
    be_secrets = be_container.get("secrets", [])
    assert isinstance(be_secrets, list) and len(be_secrets) >= 2, (
        "backend task definition must pull runtime secrets from AWS Secrets Manager"
    )
    for sec in be_secrets:
        val_from = str(sec.get("valueFrom", ""))
        assert "secretsmanager" in val_from.lower() and ":secret:" in val_from.lower(), (
            f"backend secret `{sec.get('name')}` valueFrom must reference Secrets Manager ARN: "
            f"{val_from!r}"
        )
        assert "*" not in val_from, (
            f"backend secret `{sec.get('name')}` valueFrom must not contain wildcard '*': "
            f"{val_from!r}"
        )
    assert "/health" in " ".join(_iter_strings(be_container["healthCheck"])), (
        "backend task definition healthCheck must probe /health"
    )

    # Frontend-specific checks
    fe_exec_arn = str(fe_td.get("executionRoleArn", ""))
    assert "frontend" in fe_exec_arn.lower(), (
        f"frontend task definition must reference dedicated frontend execution role, "
        f"got {fe_exec_arn!r}"
    )
    fe_container = fe_td["containerDefinitions"][0]
    assert not fe_container.get("secrets"), (
        "frontend task definition must not inject Secrets Manager secrets"
    )
    fe_env = {str(item["name"]): str(item["value"]) for item in fe_container.get("environment", [])}
    assert "BACKEND_API_URL" in fe_env and fe_env["BACKEND_API_URL"].strip(), (
        "frontend task definition must configure runtime BACKEND_API_URL"
    )
    assert fe_env.get("TRUST_PROXY_HEADERS", "").lower() == "true", (
        "frontend task definition must set TRUST_PROXY_HEADERS='true' behind ALB"
    )
    fe_hc_text = " ".join(_iter_strings(fe_container["healthCheck"]))
    assert "http://127.0.0.1:3000/" in fe_hc_text, (
        "frontend task definition healthCheck must probe local liveness http://127.0.0.1:3000/"
    )
    assert "/api/health" not in fe_hc_text, (
        "frontend task definition healthCheck must not couple liveness to /api/health (INV-08)"
    )


# ---------------------------------------------------------------------------
# T1.9 — Operator handover runbook completeness
# ---------------------------------------------------------------------------


def test_t1_9_operator_runbook_completeness() -> None:
    assert RUNBOOK_PATH.is_file(), f"Missing operator runbook: {RUNBOOK_PATH}"
    text = RUNBOOK_PATH.read_text(encoding="utf-8")
    lower = text.lower()

    required_topics: list[tuple[str, list[str]]] = [
        ("Local Docker Compose verification", ["docker compose", "up --build"]),
        ("AWS Secrets Manager setup", ["secrets manager", "secretsmanager"]),
        ("GitHub Actions OIDC IAM setup for ECR", ["oidc", "ecr"]),
        ("Topology A: AWS App Runner (eu-central-1)", ["app runner", "eu-central-1"]),
        ("Topology B: ECS Fargate + WAF (me-central-1)", ["fargate", "waf", "me-central-1"]),
        ("Proxy-trust header/CIDR alignment", ["trusted_proxy_cidrs", "trust_proxy_headers"]),
        ("Rollback procedures", ["rollback"]),
        ("Cost monitoring (Langfuse / CloudWatch)", ["cost", "cloudwatch"]),
        ("On-premise container portability", ["on-prem"]),
    ]

    for topic, keywords in required_topics:
        for kw in keywords:
            assert kw in lower, f"RUNBOOK.md missing required topic '{topic}' (keyword: {kw!r})"


# ---------------------------------------------------------------------------
# T3.3 — Secret & insecure-policy scanner + negative security policy tests
# ---------------------------------------------------------------------------


def _collect_scanned_infra_files() -> list[Path]:
    files: list[Path] = []
    if INFRA_DIR.is_dir():
        files.extend(sorted(p for p in INFRA_DIR.rglob("*") if p.is_file()))
    for single in (
        COMPOSE_PATH,
        CI_WORKFLOW_PATH,
        LIVE_EVAL_WORKFLOW_PATH,
        DOCKERIGNORE_PATH,
        BACKEND_ENV_EXAMPLE_PATH,
    ):
        if single.is_file():
            files.append(single)
    return files


def test_t3_3_zero_leaked_secrets_and_no_insecure_policies() -> None:
    scanned_files = _collect_scanned_infra_files()
    assert len(scanned_files) >= 10, (
        f"Expected at least 10 infra/CI/env files to scan, found {len(scanned_files)}"
    )

    for path in scanned_files:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)

        for label, pattern in SECRET_PREFIX_PATTERNS:
            match = pattern.search(text)
            assert match is None, (
                f"Potential leaked secret ({label}) detected in {rel}: {match.group(0)!r}"
            )

        # Explicitly ban GitHub Actions overly broad token permissions
        if path in {CI_WORKFLOW_PATH, LIVE_EVAL_WORKFLOW_PATH}:
            assert "write-all" not in text.lower(), (
                f"Overly broad `permissions: write-all` forbidden in {rel}"
            )

    # Re-verify every CloudFormation template under infra/aws/ obeys least-privilege IAM & SGs
    cfn_files = sorted((INFRA_DIR / "aws").rglob("cloudformation-*.yaml"))
    assert len(cfn_files) >= 2, "Expected App Runner and ECS Fargate CloudFormation templates"
    for cfn_path in cfn_files:
        template = _load_cfn_yaml(cfn_path)
        resources = template.get("Resources", {})
        is_observability_stack = cfn_path.parent == OBSERVABILITY_DIR
        if is_observability_stack:
            assert not any(
                isinstance(r, dict) and str(r.get("Type", "")).startswith("AWS::IAM::")
                for r in resources.values()
            ), f"{cfn_path.name}: observability stack must not define IAM resources"
        _assert_iam_least_privilege(
            template,
            str(cfn_path.relative_to(REPO_ROOT)),
            require_statements=not is_observability_stack,
        )
        if any(
            isinstance(r, dict) and r.get("Type") == "AWS::EC2::SecurityGroup"
            for r in resources.values()
        ):
            _assert_private_security_groups_block_public_ingress(
                template,
                str(cfn_path.relative_to(REPO_ROOT)),
            )


@pytest.mark.parametrize(
    "sg_logical_id",
    [
        "FrontendSecurityGroup",
        "InternalBackendAlbSecurityGroup",
        "BackendSecurityGroup",
    ],
)
def test_t3_3_negative_public_ingress_on_private_sg_fails(sg_logical_id: str) -> None:
    """Negative test (#16): 0.0.0.0/0 injected into private/internal-ALB SGs must fail audit."""
    base_template = _load_cfn_yaml(ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml")
    mutated = copy.deepcopy(base_template)
    sg = mutated["Resources"][sg_logical_id]
    ingress = sg["Properties"].setdefault("SecurityGroupIngress", [])
    ingress.append({"IpProtocol": "tcp", "FromPort": 8000, "ToPort": 8000, "CidrIp": "0.0.0.0/0"})

    with pytest.raises(AssertionError, match="0.0.0.0/0"):
        _assert_private_security_groups_block_public_ingress(
            mutated,
            "mutated-ecs-waf.yaml",
            min_total_sgs=6,
            min_private_sgs=5,
        )


@pytest.mark.parametrize(
    ("mutated_role", "match_pattern"),
    [
        (
            {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "Policies": [
                        {
                            "PolicyName": "PrefixWildcardSecret",
                            "PolicyDocument": {
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Action": ["secretsmanager:GetSecretValue"],
                                        "Resource": [
                                            "arn:aws:secretsmanager:me-central-1:123456789012:secret:commerce-ai/*"
                                        ],
                                    }
                                ]
                            },
                        }
                    ]
                },
            },
            "wildcard",
        ),
        (
            {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "Policies": [
                        {
                            "PolicyName": "IntrinsicWildcardSecret",
                            "PolicyDocument": {
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Action": ["secretsmanager:GetSecretValue"],
                                        "Resource": [{"Fn::Sub": "*"}],
                                    }
                                ]
                            },
                        }
                    ]
                },
            },
            "wildcard",
        ),
        (
            {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "Policies": [
                        {
                            "PolicyName": "WildcardSecretsAction",
                            "PolicyDocument": {
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Action": ["secretsmanager:*"],
                                        "Resource": [
                                            "arn:aws:secretsmanager:me-central-1:123456789012:secret:commerce-ai/app-abc123"
                                        ],
                                    }
                                ]
                            },
                        }
                    ]
                },
            },
            "wildcard",
        ),
        (
            {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "ManagedPolicyArns": ["arn:aws:iam::aws:policy/AdministratorAccess"],
                },
            },
            "AdministratorAccess",
        ),
        (
            {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "ManagedPolicyArns": ["arn:aws:iam::aws:policy/SecretsManagerReadWrite"],
                },
            },
            "SecretsManagerReadWrite",
        ),
    ],
)
def test_t3_3_negative_overbroad_iam_policies_fail(
    mutated_role: dict[str, Any],
    match_pattern: str,
) -> None:
    """Negative test (#16): wildcard Secrets Manager ARNs/actions & broad managed policies fail."""
    fake_template = {"Resources": {"BadRole": mutated_role}}
    with pytest.raises(AssertionError, match=match_pattern):
        _assert_iam_least_privilege(fake_template, "mutated-iam.yaml")


@pytest.mark.parametrize(
    "relative_path",
    [
        "infra/docker/backend.Dockerfile",
        "infra/docker/frontend.Dockerfile",
        ".dockerignore",
        "docker-compose.yml",
        ".github/workflows/ci.yml",
        "infra/aws/app-runner/cloudformation-apprunner.yaml",
        "infra/aws/app-runner/apprunner-backend.yaml",
        "infra/aws/app-runner/apprunner-frontend.yaml",
        "infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml",
        "infra/aws/ecs-fargate/task-definition-backend.json",
        "infra/aws/ecs-fargate/task-definition-frontend.json",
        "infra/aws/RUNBOOK.md",
    ],
)
def test_t3_3_all_feature_402_infra_artifacts_exist(relative_path: str) -> None:
    assert (REPO_ROOT / relative_path).is_file(), f"Missing required artifact: {relative_path}"


# ---------------------------------------------------------------------------
# Feature 6.3 — Autoscaling parameters, SaleMode, Sale-Day Playbook & negative tests
# ---------------------------------------------------------------------------


def test_t1_11_and_t1_13_app_runner_autoscaling_profiles_and_sale_mode() -> None:
    """T1.11 & T1.13 — App Runner params, closed-beta/GA profiles, and SALE_MODE."""
    template = _load_cfn_yaml(APP_RUNNER_DIR / "cloudformation-apprunner.yaml")
    _assert_apprunner_autoscaling_bounds(template)

    be_cfg = _load_plain_yaml(APP_RUNNER_DIR / "apprunner-backend.yaml")
    fe_cfg = _load_plain_yaml(APP_RUNNER_DIR / "apprunner-frontend.yaml")

    for label, cfg in (("backend", be_cfg), ("frontend", fe_cfg)):
        asg = cfg["service"]["autoScaling"]
        assert asg["minSize"] == 1
        assert asg["maxSize"] == 5
        assert asg["maxConcurrency"] == 100
        profiles = asg["profiles"]
        assert profiles["closedBeta"]["minSize"] == 1
        assert profiles["closedBeta"]["maxSize"] == 5
        assert profiles["closedBeta"]["maxConcurrency"] == 100
        assert "99.5" in str(profiles["closedBeta"]["availabilitySlo"])
        assert profiles["ga"]["minSize"] == 2
        assert profiles["ga"]["maxSize"] == 10
        assert profiles["ga"]["maxConcurrency"] == 80
        assert "99.9" in str(profiles["ga"]["availabilitySlo"])
        assert "multiAz" in profiles["ga"], f"{label} GA profile must note Multi-AZ"

    be_env = be_cfg["service"]["runtimeEnvironmentVariables"]
    assert be_env.get("SALE_MODE") == "false"


def test_t1_12_and_t1_13_ecs_autoscaling_policies_and_sale_mode() -> None:
    """T1.12 & T1.13 — ECS ScalableTarget, CPU/ALB policies, zero extra IAM, and SALE_MODE."""
    template = _load_cfn_yaml(ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml")
    _assert_ecs_autoscaling_and_sale_mode(template)

    iam_roles = [
        lid
        for lid, res in template["Resources"].items()
        if isinstance(res, dict) and res.get("Type") == "AWS::IAM::Role"
    ]
    assert set(iam_roles) == {
        "EcsTaskExecutionRole",
        "FrontendTaskExecutionRole",
        "BackendTaskRole",
        "FrontendTaskRole",
    }

    be_td = _load_json(ECS_FARGATE_DIR / "task-definition-backend.json")
    be_env = {
        str(item["name"]): str(item["value"])
        for item in be_td["containerDefinitions"][0]["environment"]
    }
    assert be_env.get("SALE_MODE") == "false"


def test_t1_14_runbook_sale_day_playbook_and_capacity_wording() -> None:
    """T1.14 — RUNBOOK.md includes Sale-Day Playbook and updated §4/§7 capacity details."""
    text = RUNBOOK_PATH.read_text(encoding="utf-8")
    lower = text.lower()
    for required_fragment in (
        "sale-day playbook",
        "t-7 days",
        "t-1 day",
        "t-30 minutes",
        "t-15 minutes",
        "salemode=true",
        "salemode=false",
        "sale_mode=true",
        "autoscalingminsize=2",
        "autoscalingmaxsize=10",
        "autoscalingmaxconcurrency=80",
        "servicemincapacity=2",
        "servicemaxcapacity=10",
        "cputargetutilization=60",
        "albrequestspertarget=1200",
        "commerce_ai.ops.warm_cache",
        "--execute",
        "aws ecs run-task",
        "groq",
        "daily_spend_cap_usd",
        "locustfile.py",
        "distributed_lock_initialized",
    ):
        assert required_fragment in lower, f"RUNBOOK.md missing sale-day item: {required_fragment}"


def test_t3_6_negative_autoscaling_bounds_and_sale_mode_checks_fail() -> None:
    """T3.6 — Removing bounds > 10 or SaleMode wiring fails manifest verification."""
    ar_base = _load_cfn_yaml(APP_RUNNER_DIR / "cloudformation-apprunner.yaml")
    ar_over_cap = copy.deepcopy(ar_base)
    ar_over_cap["Parameters"]["AutoScalingMaxSize"]["MaxValue"] = 11
    with pytest.raises(AssertionError):
        _assert_apprunner_autoscaling_bounds(ar_over_cap)

    ar_no_sale = copy.deepcopy(ar_base)
    ar_no_sale["Resources"]["BackendAppRunnerService"]["Properties"]["SourceConfiguration"][
        "ImageRepository"
    ]["ImageConfiguration"]["RuntimeEnvironmentVariables"] = []
    with pytest.raises(AssertionError, match="SALE_MODE"):
        _assert_apprunner_autoscaling_bounds(ar_no_sale)

    ecs_base = _load_cfn_yaml(ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml")
    ecs_over_cap = copy.deepcopy(ecs_base)
    ecs_over_cap["Parameters"]["ServiceMaxCapacity"]["MaxValue"] = 12
    with pytest.raises(AssertionError):
        _assert_ecs_autoscaling_and_sale_mode(ecs_over_cap)

    ecs_with_role_arn = copy.deepcopy(ecs_base)
    ecs_with_role_arn["Resources"]["BackendScalableTarget"]["Properties"]["RoleARN"] = (
        "arn:aws:iam::123456789012:role/bad"
    )
    with pytest.raises(AssertionError, match="RoleARN"):
        _assert_ecs_autoscaling_and_sale_mode(ecs_with_role_arn)

    ecs_no_sale = copy.deepcopy(ecs_base)
    ecs_no_sale["Resources"]["BackendTaskDefinition"]["Properties"]["ContainerDefinitions"][0][
        "Environment"
    ] = []
    with pytest.raises(AssertionError, match="SALE_MODE"):
        _assert_ecs_autoscaling_and_sale_mode(ecs_no_sale)


# ---------------------------------------------------------------------------
# F-57 — AWS CFN SerperCostPerCallUsd parameterization, EXPLAIN_MODE & .env.example
# ---------------------------------------------------------------------------


def _assert_serper_pricing_and_explain_mode(
    template: dict[str, Any],
    *,
    template_name: str,
    is_ecs: bool,
) -> None:
    params = template.get("Parameters", {})
    assert isinstance(params, dict)
    assert "SerperCostPerCallUsd" in params, (
        f"{template_name}: missing SerperCostPerCallUsd parameter"
    )
    serper_param = params["SerperCostPerCallUsd"]
    assert serper_param.get("Type") == "Number", (
        f"{template_name}: SerperCostPerCallUsd Type must be Number"
    )
    assert Decimal(str(serper_param.get("Default"))) == Decimal("0.0010"), (
        f"{template_name}: SerperCostPerCallUsd Default must be 0.0010 (Starter rate)"
    )
    assert serper_param.get("MinValue") == 0, (
        f"{template_name}: SerperCostPerCallUsd MinValue must be 0"
    )

    resources = template.get("Resources", {})
    if is_ecs:
        env_vars = (
            resources.get("BackendTaskDefinition", {})
            .get("Properties", {})
            .get("ContainerDefinitions", [{}])[0]
            .get("Environment", [])
        )
    else:
        env_vars = (
            resources.get("BackendAppRunnerService", {})
            .get("Properties", {})
            .get("SourceConfiguration", {})
            .get("ImageRepository", {})
            .get("ImageConfiguration", {})
            .get("RuntimeEnvironmentVariables", [])
        )

    assert any(
        isinstance(item, dict)
        and item.get("Name") == "SERPER_COST_PER_CALL_USD"
        and item.get("Value") == {"Fn::Sub": "${SerperCostPerCallUsd}"}
        for item in env_vars
    ), (
        f"{template_name}: backend container must wire SERPER_COST_PER_CALL_USD "
        'via !Sub "${SerperCostPerCallUsd}"'
    )
    assert any(
        isinstance(item, dict)
        and item.get("Name") == "EXPLAIN_MODE"
        and item.get("Value") == "template"
        for item in env_vars
    ), f"{template_name}: backend container must pin EXPLAIN_MODE=template"


def test_f57_cfn_serper_cost_parameter_explain_mode_and_env_example() -> None:
    """F-57: Both AWS CFN templates parameterize SerperCostPerCallUsd & pin EXPLAIN_MODE."""
    ar_template = _load_cfn_yaml(APP_RUNNER_DIR / "cloudformation-apprunner.yaml")
    ecs_template = _load_cfn_yaml(ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml")

    _assert_serper_pricing_and_explain_mode(
        ar_template, template_name="cloudformation-apprunner.yaml", is_ecs=False
    )
    _assert_serper_pricing_and_explain_mode(
        ecs_template, template_name="cloudformation-ecs-waf.yaml", is_ecs=True
    )

    # Negative checks proving drift or missing wiring fails validation
    ar_stale = copy.deepcopy(ar_template)
    ar_stale["Parameters"]["SerperCostPerCallUsd"]["Default"] = 0.0005
    with pytest.raises(AssertionError, match="0.0010"):
        _assert_serper_pricing_and_explain_mode(ar_stale, template_name="ar-stale", is_ecs=False)

    ecs_bad_explain = copy.deepcopy(ecs_template)
    ecs_env = ecs_bad_explain["Resources"]["BackendTaskDefinition"]["Properties"][
        "ContainerDefinitions"
    ][0]["Environment"]
    for item in ecs_env:
        if item.get("Name") == "EXPLAIN_MODE":
            item["Value"] = "auto"
    with pytest.raises(AssertionError, match="EXPLAIN_MODE"):
        _assert_serper_pricing_and_explain_mode(
            ecs_bad_explain, template_name="ecs-bad-explain", is_ecs=True
        )

    # Verify backend/.env.example updates (F-11 telemetry key, F-57 Starter cost & num_results)
    env_example = BACKEND_ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    lines = [line.strip() for line in env_example.splitlines()]
    assert "SERPER_COST_PER_CALL_USD=0.0010" in lines
    assert "SERPER_COST_PER_CALL_USD=0.0005" not in lines
    assert "SERPER_NUM_RESULTS=20" in lines
    hmac_lines = [line for line in lines if line.startswith("TELEMETRY_HMAC_KEY=")]
    assert hmac_lines == ["TELEMETRY_HMAC_KEY="]
