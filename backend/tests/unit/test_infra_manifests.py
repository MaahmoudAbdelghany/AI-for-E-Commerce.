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
from pydantic import ValidationError

from commerce_ai.config.settings import AppSettings

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA_DIR = REPO_ROOT / "infra"
DOCKER_DIR = INFRA_DIR / "docker"
SHARED_AWS_DIR = INFRA_DIR / "aws" / "shared"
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


def _unwrap_conditional_items(items: list[Any]) -> Iterator[Any]:
    """Yield concrete items from CFN lists, descending into Fn::If branches."""
    for item in items:
        if isinstance(item, dict) and "Fn::If" in item:
            branches = item["Fn::If"]
            if isinstance(branches, list) and len(branches) == 3:
                for branch in branches[1:]:
                    if branch == {"Ref": "AWS::NoValue"}:
                        continue
                    if isinstance(branch, list):
                        yield from _unwrap_conditional_items(branch)
                    else:
                        yield branch
        elif item != {"Ref": "AWS::NoValue"}:
            yield item


def _iter_role_statements(role_props: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for policy in role_props.get("Policies", []) or []:
        if not isinstance(policy, dict):
            continue
        doc = policy.get("PolicyDocument", {})
        if isinstance(doc, dict):
            for stmt in _unwrap_conditional_items(doc.get("Statement", []) or []):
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
                for stmt in _unwrap_conditional_items(doc.get("Statement", []) or []):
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
    assert "/livez" in content, "backend.Dockerfile HEALTHCHECK must probe /livez (F-75)"
    assert "--start-period=30s" in content, "backend.Dockerfile must set --start-period=30s (F-76)"
    assert "resp.status == 200" in content, "backend.Dockerfile HEALTHCHECK must assert HTTP 200"
    assert "8000" in content, "backend.Dockerfile must expose/run on port 8000"
    for uvicorn_flag in (
        "uvicorn",
        "--no-proxy-headers",
        "--no-access-log",
        "--timeout-keep-alive",
        "65",
        "--timeout-graceful-shutdown",
        "25",
        "--limit-concurrency",
        "200",
    ):
        assert uvicorn_flag in content, (
            f"backend.Dockerfile must configure uvicorn flag {uvicorn_flag!r} (F-56, F-81)"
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
    assert "http://127.0.0.1:3000/api/livez" in hc_block, (
        "frontend.Dockerfile HEALTHCHECK must probe /api/livez (F-75, F-82)"
    )
    assert "AbortSignal.timeout(3000)" in hc_block, (
        "frontend.Dockerfile HEALTHCHECK must bound fetch with AbortSignal.timeout(3000) (F-76)"
    )
    assert "--start-period=30s" in hc_block, (
        "frontend.Dockerfile HEALTHCHECK must set --start-period=30s (F-76)"
    )
    assert "/api/health" not in hc_block, (
        "frontend.Dockerfile HEALTHCHECK must not couple liveness to /api/health (INV-08)"
    )

    assert "3000" in content, "frontend.Dockerfile must expose/run on port 3000"
    assert "HOSTNAME" in content, "frontend.Dockerfile must bind HOSTNAME (0.0.0.0)"
    assert "KEEP_ALIVE_TIMEOUT=65000" in content, (
        "frontend.Dockerfile must set KEEP_ALIVE_TIMEOUT=65000 (>60s ALB idle timeout, F-56)"
    )
    assert "NODE_OPTIONS" in content, "frontend.Dockerfile must configure NODE_OPTIONS (F-56)"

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
    pg_hc_text = " ".join(_iter_strings(pg["healthcheck"]))
    assert "pg_isready" in pg_hc_text and "-h 127.0.0.1" in pg_hc_text, (
        "postgres healthcheck must use `pg_isready -h 127.0.0.1` to avoid Unix-socket race (F-76)"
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
    assert backend.get("read_only") is True, "backend compose service must set read_only: true"
    assert "/tmp" in _as_list(backend.get("tmpfs")), "backend compose service must mount /tmp tmpfs"
    assert "ALL" in [str(c).upper() for c in _as_list(backend.get("cap_drop"))], (
        "backend compose service must drop ALL Linux capabilities (F-26)"
    )
    assert "no-new-privileges:true" in _as_list(backend.get("security_opt")), (
        "backend compose service must set security_opt: no-new-privileges:true (F-26)"
    )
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
    for required_env in (
        "RATE_LIMIT_KEY_PREFIX",
        "RATE_LIMIT_REDIS_COOLDOWN_SECONDS",
        "SESSION_SIGNING_SECRET",
        "TELEMETRY_HMAC_KEY",
        "BETA_ACCESS_ENABLED",
        "BETA_INVITE_CODES",
        "SERPER_NUM_RESULTS",
        "SERPER_COST_PER_CALL_USD",
        "LLM_PRIMARY_MODEL",
        "LLM_FALLBACK_MODEL",
        "DISTRIBUTED_LOCK_TTL_MS",
        "DAILY_SPEND_CAP_USD",
    ):
        assert required_env in backend_env, (
            f"backend compose environment must forward {required_env}"
        )
    assert ":-10}" in backend_env["SERPER_NUM_RESULTS"]
    assert "healthcheck" in backend, "backend service must define a healthcheck"
    assert "/livez" in " ".join(_iter_strings(backend["healthcheck"]))

    # Frontend
    frontend = services["frontend"]
    assert frontend.get("read_only") is True, "frontend compose service must set read_only: true"
    assert "/tmp" in _as_list(frontend.get("tmpfs")), (
        "frontend compose service must mount /tmp tmpfs"
    )
    assert "ALL" in [str(c).upper() for c in _as_list(frontend.get("cap_drop"))], (
        "frontend compose service must drop ALL Linux capabilities (F-26)"
    )
    assert "no-new-privileges:true" in _as_list(frontend.get("security_opt")), (
        "frontend compose service must set security_opt: no-new-privileges:true (F-26)"
    )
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
    assert "BETA_ACCESS_ENABLED" in frontend_env
    assert "healthcheck" in frontend, "frontend service must define a healthcheck"
    fe_hc_text = " ".join(_iter_strings(frontend["healthcheck"]))
    assert "http://127.0.0.1:3000/api/livez" in fe_hc_text, (
        "frontend compose healthcheck must probe /api/livez (F-75, F-82)"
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
    assert isinstance(concurrency, dict), "CI workflow must configure concurrency"
    cancel_in_progress = concurrency.get("cancel-in-progress")
    assert cancel_in_progress is True or "refs/heads/main" in str(cancel_in_progress), (
        f"CI concurrency must configure cancel-in-progress safely, got {cancel_in_progress!r}"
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
        assert "DesiredCount" not in svc_props, (
            f"{svc_id} must omit DesiredCount so stack updates never snap back scaled tasks (F-70)"
        )
        assert svc_props.get("HealthCheckGracePeriodSeconds") == 45
        dep_cfg = svc_props.get("DeploymentConfiguration", {})
        assert dep_cfg.get("MinimumHealthyPercent") == 100
        assert dep_cfg.get("DeploymentCircuitBreaker") == {"Enable": True, "Rollback": True}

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


def _assert_apprunner_frontend_vpc_isolation(template: dict[str, Any]) -> None:
    """Assert App Runner splits VPC Connectors and denies frontend DB/Redis egress."""
    resources = template.get("Resources", {})
    assert "BackendVpcConnector" in resources and "FrontendVpcConnector" in resources
    assert "BackendVpcConnectorSg" in resources and "FrontendVpcConnectorSg" in resources

    be_svc = resources["BackendAppRunnerService"]["Properties"]
    fe_svc = resources["FrontendAppRunnerService"]["Properties"]
    assert be_svc["NetworkConfiguration"]["IngressConfiguration"]["IsPubliclyAccessible"] is False
    assert (
        be_svc["NetworkConfiguration"]["EgressConfiguration"]["VpcConnectorArn"]
        == {"Fn::GetAtt": ["BackendVpcConnector", "VpcConnectorArn"]}
    ) or (
        be_svc["NetworkConfiguration"]["EgressConfiguration"]["VpcConnectorArn"]
        == {"Fn::GetAtt": "BackendVpcConnector.VpcConnectorArn"}
    )
    assert (
        fe_svc["NetworkConfiguration"]["EgressConfiguration"]["VpcConnectorArn"]
        == {"Fn::GetAtt": ["FrontendVpcConnector", "VpcConnectorArn"]}
    ) or (
        fe_svc["NetworkConfiguration"]["EgressConfiguration"]["VpcConnectorArn"]
        == {"Fn::GetAtt": "FrontendVpcConnector.VpcConnectorArn"}
    )

    fe_sg_props = resources["FrontendVpcConnectorSg"]["Properties"]
    fe_egress_rules = list(fe_sg_props.get("SecurityGroupEgress", []) or [])
    for res in resources.values():
        if (
            isinstance(res, dict)
            and res.get("Type") == "AWS::EC2::SecurityGroupEgress"
            and _extract_ref_logical_id(res.get("Properties", {}).get("GroupId"))
            == "FrontendVpcConnectorSg"
        ):
            fe_egress_rules.append(res["Properties"])

    assert fe_egress_rules, "FrontendVpcConnectorSg must define explicit egress rules"
    for rule in fe_egress_rules:
        from_port = rule.get("FromPort")
        to_port = rule.get("ToPort")
        assert from_port not in {5432, 6379} and to_port not in {5432, 6379}, (
            f"FrontendVpcConnectorSg must NEVER allow DB/Redis egress: {rule!r}"
        )
        assert str(rule.get("CidrIp", "")) != "0.0.0.0/0", (
            f"FrontendVpcConnectorSg must not allow unrestricted 0.0.0.0/0 egress: {rule!r}"
        )
    assert any(
        rule.get("FromPort") == 443
        and rule.get("ToPort") == 443
        and _extract_ref_logical_id(rule.get("DestinationSecurityGroupId"))
        == "AppRunnerVpcEndpointSecurityGroup"
        for rule in fe_egress_rules
    ), "FrontendVpcConnectorSg must restrict :443 egress to AppRunnerVpcEndpointSecurityGroup"


def _assert_wafv2_api_protection(
    template: dict[str, Any],
    *,
    template_name: str,
) -> None:
    resources = template.get("Resources", {})
    web_acls = [
        res
        for res in resources.values()
        if isinstance(res, dict) and res.get("Type") == "AWS::WAFv2::WebACL"
    ]
    assert len(web_acls) >= 1, f"{template_name}: must define AWS::WAFv2::WebACL"
    assocs = [
        res
        for res in resources.values()
        if isinstance(res, dict) and res.get("Type") == "AWS::WAFv2::WebACLAssociation"
    ]
    assert len(assocs) >= 1, f"{template_name}: must define AWS::WAFv2::WebACLAssociation"

    waf_props = web_acls[0].get("Properties", {})
    assert waf_props.get("Scope") == "REGIONAL", f"{template_name}: WAF Scope must be REGIONAL"
    waf_rules = waf_props.get("Rules", [])
    assert isinstance(waf_rules, list) and len(waf_rules) >= 4, (
        f"{template_name}: WAFv2 must include /api/ rate rule, global rate rule, and 2 managed sets"
    )

    found_api_rate_rule = False
    found_waf_transforms = False
    found_global_rate_rule = False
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
            if isinstance(rbs, dict) and "ScopeDownStatement" in rbs and rbs.get("Limit") == 300:
                scope_down = rbs["ScopeDownStatement"]
                bms = (
                    scope_down.get("ByteMatchStatement", {}) if isinstance(scope_down, dict) else {}
                )
                if bms.get("SearchString") == "/api/":
                    found_api_rate_rule = True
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
            elif isinstance(rbs, dict) and "ScopeDownStatement" not in rbs:
                found_global_rate_rule = True

        if "ManagedRuleGroupStatement" in stmt:
            mrg = stmt["ManagedRuleGroupStatement"]
            if isinstance(mrg, dict):
                name = str(mrg.get("Name", ""))
                if name == "AWSManagedRulesCommonRuleSet":
                    found_common_ruleset = True
                if name == "AWSManagedRulesKnownBadInputsRuleSet":
                    found_bad_inputs_ruleset = True

    assert found_api_rate_rule, (
        f"{template_name}: WAFv2 must scope Limit=300 rate rule to `/api/` (F-19, F-27, F-75)"
    )
    assert found_waf_transforms, (
        f"{template_name}: WAFv2 /api/ rule must chain URL_DECODE -> NORMALIZE_PATH -> LOWERCASE"
    )
    assert found_global_rate_rule, f"{template_name}: WAFv2 must include coarse global IP rate rule"
    assert found_common_ruleset, f"{template_name}: WAFv2 must include AWSManagedRulesCommonRuleSet"
    assert found_bad_inputs_ruleset, (
        f"{template_name}: WAFv2 must include AWSManagedRulesKnownBadInputsRuleSet"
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

    # F-65: No inline ECR repos inside App Runner stack (eliminates CreateStack deadlock)
    assert len(by_type.get("AWS::ECR::Repository", [])) == 0, (
        "App Runner CloudFormation must use shared bootstrap ECR stack (zero inline ECR repos)"
    )
    assert len(by_type.get("AWS::IAM::Role", [])) >= 3, (
        "App Runner CloudFormation must define AccessRole and split Backend/Frontend InstanceRoles"
    )
    assert len(by_type.get("AWS::AppRunner::VpcConnector", [])) == 2, (
        "App Runner CloudFormation must split Backend & Frontend VpcConnectors (F-19)"
    )
    assert len(by_type.get("AWS::EC2::VPCEndpoint", [])) >= 1, (
        "App Runner CloudFormation must define an AWS::EC2::VPCEndpoint for apprunner.requests"
    )
    assert len(by_type.get("AWS::AppRunner::VpcIngressConnection", [])) >= 1, (
        "App Runner CloudFormation must define an AWS::AppRunner::VpcIngressConnection for private "
        "backend ingress"
    )

    # F-19: Strict VPC connector isolation & Regional WAFv2 on public FrontendAppRunnerService
    _assert_apprunner_frontend_vpc_isolation(template)
    _assert_wafv2_api_protection(template, template_name=cfn_path.name)
    waf_assoc = by_type["AWS::WAFv2::WebACLAssociation"][0][1]["Properties"]
    assert _extract_ref_logical_id(waf_assoc.get("ResourceArn")) == "FrontendAppRunnerService"

    # Bounded parameterized autoscaling configuration to prevent runaway cost (A2)
    autoscaling = by_type.get("AWS::AppRunner::AutoScalingConfiguration", [])
    assert len(autoscaling) >= 1, (
        "App Runner CloudFormation must define AWS::AppRunner::AutoScalingConfiguration"
    )
    _assert_apprunner_autoscaling_bounds(template)

    # VPC Connector SGs must allow DNS port 53 egress (UDP & TCP) to VPC CIDR
    for sg_id in ("BackendVpcConnectorSg", "FrontendVpcConnectorSg"):
        sg_rules = resources[sg_id]["Properties"].get("SecurityGroupEgress", []) or []
        has_udp_53 = any(
            str(r.get("IpProtocol", "")).lower() == "udp"
            and r.get("FromPort") == 53
            and r.get("ToPort") == 53
            for r in sg_rules
        )
        has_tcp_53 = any(
            str(r.get("IpProtocol", "")).lower() == "tcp"
            and r.get("FromPort") == 53
            and r.get("ToPort") == 53
            for r in sg_rules
        )
        assert has_udp_53 and has_tcp_53, f"{sg_id} must allow UDP/TCP 53 VPC DNS egress"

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
    assert "/livez" in hc_paths and "/api/livez" in hc_paths, (
        f"App Runner services must probe /livez (backend) and /api/livez (frontend), "
        f"got {hc_paths!r}"
    )

    all_ar_strings = " ".join(_iter_strings(ar_services))
    assert "RuntimeEnvironmentSecrets" in all_ar_strings, (
        "App Runner backend service must inject secrets via RuntimeEnvironmentSecrets"
    )

    outputs = template.get("Outputs", {})
    assert "BackendLogGroupName" in outputs and "BackendSecurityGroupId" in outputs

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
    assert be_cfg["service"]["healthCheck"]["path"] == "/livez"
    assert fe_cfg["service"]["healthCheck"]["path"] == "/api/livez"
    assert "@sha256:" in be_cfg["service"]["image"]["identifier"]
    assert "@sha256:" in fe_cfg["service"]["image"]["identifier"]
    assert "SESSION_SIGNING_SECRET" in be_cfg["service"]["runtimeEnvironmentSecrets"]
    assert "BETA_INVITE_CODES" in fe_cfg["service"]["runtimeEnvironmentSecrets"]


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

    # F-27: Explicit SecurityGroupEgress on ALL 6 SGs (no implicit 0.0.0.0/0 on DB/Redis/ALB)
    for sg_id, sg_res in by_type.get("AWS::EC2::SecurityGroup", []):
        egress = sg_res.get("Properties", {}).get("SecurityGroupEgress", [])
        assert isinstance(egress, list) and len(egress) >= 1, (
            f"{sg_id}: must define explicit SecurityGroupEgress (no implicit 0.0.0.0/0, F-27)"
        )
        if sg_id in {
            "DatabaseSecurityGroup",
            "RedisSecurityGroup",
            "AlbSecurityGroup",
            "InternalBackendAlbSecurityGroup",
        }:
            for rule in egress:
                assert str(rule.get("CidrIp", "")) != "0.0.0.0/0", (
                    f"{sg_id}: must not allow 0.0.0.0/0 egress: {rule!r}"
                )
        if sg_id == "FrontendSecurityGroup":
            for rule in egress:
                assert rule.get("FromPort") not in {5432, 6379}, (
                    f"FrontendSecurityGroup must never allow DB/Redis egress: {rule!r}"
                )

    # Least-privilege IAM ExecutionRole(s) & TaskRole
    iam_roles = by_type.get("AWS::IAM::Role", [])
    assert len(iam_roles) >= 4, (
        "ECS stack must define separate BackendExecutionRole, FrontendTaskExecutionRole & TaskRoles"
    )
    _assert_iam_least_privilege(template, cfn_path.name)

    # FrontendTaskExecutionRole itself has ZERO secretsmanager permissions; optional
    # FrontendBetaSecretsPolicy reads ONLY closed-beta gate secrets (never DB/Redis/LLM keys)
    fe_exec_roles = [(lid, res) for lid, res in iam_roles if lid == "FrontendTaskExecutionRole"]
    assert fe_exec_roles, "ECS stack must define dedicated `FrontendTaskExecutionRole`"
    fe_role_text = " ".join(_iter_value_strings(fe_exec_roles[0][1])).lower()
    assert "secretsmanager" not in fe_role_text, (
        "FrontendTaskExecutionRole must have ZERO inline secretsmanager permissions"
    )
    fe_beta_policy = resources["FrontendBetaSecretsPolicy"]
    assert fe_beta_policy["Condition"] == "HasFrontendBetaSecrets"
    fe_beta_text = " ".join(_iter_value_strings(fe_beta_policy))
    for forbidden_backend_secret in (
        "DatabaseUrlSecretArn",
        "RedisUrlSecretArn",
        "SerperApiKeySecretArn",
        "GeminiApiKeySecretArn",
        "GroqApiKeySecretArn",
        "LangfusePublicKeySecretArn",
        "LangfuseSecretKeySecretArn",
        "SessionSigningSecretArn",
        "SessionSigningPreviousSecretArn",
        "TelemetryHmacKeySecretArn",
    ):
        assert forbidden_backend_secret not in fe_beta_text

    # ALB + Target Groups (backend /readyz, frontend /api/livez, 10s interval, 30s deregistration)
    assert by_type.get("AWS::ElasticLoadBalancingV2::LoadBalancer"), "ECS stack must define ALB"
    target_groups = dict(by_type.get("AWS::ElasticLoadBalancingV2::TargetGroup", []))
    assert "BackendTargetGroup" in target_groups and "FrontendTargetGroup" in target_groups
    be_tg_props = target_groups["BackendTargetGroup"]["Properties"]
    fe_tg_props = target_groups["FrontendTargetGroup"]["Properties"]
    assert be_tg_props["HealthCheckPath"] == "/readyz"
    assert fe_tg_props["HealthCheckPath"] == "/api/livez"
    for tg_name, tg_props in (
        ("BackendTargetGroup", be_tg_props),
        ("FrontendTargetGroup", fe_tg_props),
    ):
        assert tg_props["HealthCheckIntervalSeconds"] == 10, tg_name
        assert tg_props["UnhealthyThresholdCount"] == 2, tg_name
        attrs = {a["Key"]: str(a["Value"]) for a in (tg_props.get("TargetGroupAttributes") or [])}
        assert attrs.get("deregistration_delay.timeout_seconds") == "30", tg_name

    # ECS Cluster, TaskDefinitions (ReadonlyRootFilesystem + Drop ALL + /livez + StartPeriod 30)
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
            hc = c.get("HealthCheck", {})
            assert hc.get("StartPeriod") == 30, f"{td_id}: StartPeriod must be 30 (F-76)"
            hc_cmd = " ".join(str(part) for part in hc.get("Command", []))
            if c.get("Name") == "backend":
                assert "/livez" in hc_cmd and "resp.status == 200" in hc_cmd
            elif c.get("Name") == "frontend":
                assert "/api/livez" in hc_cmd and "AbortSignal.timeout(3000)" in hc_cmd

    # AWS WAFv2 WebACL + ALB Association (/api/ scope + global cap + managed rules)
    _assert_wafv2_api_protection(template, template_name=cfn_path.name)

    outputs = template.get("Outputs", {})
    assert "BackendLogGroupName" in outputs and "BackendSecurityGroupId" in outputs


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
        assert "@sha256:" in str(c.get("image", "")), (
            f"{label} task definition image must use @sha256: digest placeholder (F-65)"
        )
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
        assert c["healthCheck"].get("startPeriod") == 30

    # Backend-specific checks
    be_container = be_td["containerDefinitions"][0]
    be_env = {str(item["name"]): str(item["value"]) for item in be_container.get("environment", [])}
    assert "TRUSTED_PROXY_CIDRS" in be_env and be_env["TRUSTED_PROXY_CIDRS"].strip(), (
        "backend task definition must configure TRUSTED_PROXY_CIDRS"
    )
    be_secrets = be_container.get("secrets", [])
    be_secret_names = {str(s["name"]) for s in be_secrets}
    assert {"SESSION_SIGNING_SECRET", "TELEMETRY_HMAC_KEY", "BETA_INVITE_CODES"} <= be_secret_names
    for sec in be_secrets:
        val_from = str(sec.get("valueFrom", ""))
        assert "secretsmanager" in val_from.lower() and ":secret:" in val_from.lower(), (
            f"backend secret `{sec.get('name')}` valueFrom must reference Secrets Manager ARN: "
            f"{val_from!r}"
        )
        assert "*" not in val_from and "?" not in val_from, (
            f"backend secret `{sec.get('name')}` valueFrom must not contain wildcards: {val_from!r}"
        )
    be_hc_text = " ".join(_iter_strings(be_container["healthCheck"]))
    assert "/livez" in be_hc_text and "resp.status == 200" in be_hc_text, (
        "backend task definition healthCheck must probe /livez and assert status 200"
    )

    # Frontend-specific checks
    fe_exec_arn = str(fe_td.get("executionRoleArn", ""))
    assert "frontend" in fe_exec_arn.lower(), (
        f"frontend task definition must reference dedicated frontend execution role, "
        f"got {fe_exec_arn!r}"
    )
    fe_container = fe_td["containerDefinitions"][0]
    fe_secret_names = {str(s["name"]) for s in (fe_container.get("secrets") or [])}
    assert fe_secret_names <= {"BETA_INVITE_CODES", "BETA_ACCESS_SIGNING_SECRET"}, (
        f"frontend task definition must only mount closed-beta gate secrets, got {fe_secret_names}"
    )
    fe_env = {str(item["name"]): str(item["value"]) for item in fe_container.get("environment", [])}
    assert "BACKEND_API_URL" in fe_env and fe_env["BACKEND_API_URL"].strip(), (
        "frontend task definition must configure runtime BACKEND_API_URL"
    )
    assert fe_env.get("TRUST_PROXY_HEADERS", "").lower() == "true", (
        "frontend task definition must set TRUST_PROXY_HEADERS='true' behind ALB"
    )
    assert fe_env.get("BETA_ACCESS_ENABLED", "").lower() == "true"
    fe_hc_text = " ".join(_iter_strings(fe_container["healthCheck"]))
    assert "http://127.0.0.1:3000/api/livez" in fe_hc_text, (
        "frontend task definition healthCheck must probe /api/livez (F-75, F-82)"
    )
    assert "AbortSignal.timeout(3000)" in fe_hc_text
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
    assert len(cfn_files) >= 4, (
        "Expected shared ECR, App Runner, ECS Fargate, and Observability CloudFormation templates"
    )
    for cfn_path in cfn_files:
        template = _load_cfn_yaml(cfn_path)
        resources = template.get("Resources", {})
        is_zero_iam_stack = cfn_path.parent in {OBSERVABILITY_DIR, SHARED_AWS_DIR}
        if is_zero_iam_stack:
            assert not any(
                isinstance(r, dict) and str(r.get("Type", "")).startswith("AWS::IAM::")
                for r in resources.values()
            ), f"{cfn_path.name}: {cfn_path.parent.name} stack must not define IAM resources"
        _assert_iam_least_privilege(
            template,
            str(cfn_path.relative_to(REPO_ROOT)),
            require_statements=not is_zero_iam_stack,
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
        "infra/aws/shared/cloudformation-ecr.yaml",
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
    assert params.get("SerperNumResults", {}).get("Default") == 10, (
        f"{template_name}: SerperNumResults Default must be 10 (1 credit, F-57)"
    )
    assert params.get("ExplainMode", {}).get("Default") == "template", (
        f"{template_name}: ExplainMode Default must be 'template'"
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
        and item.get("Name") == "SERPER_NUM_RESULTS"
        and item.get("Value") == {"Fn::Sub": "${SerperNumResults}"}
        for item in env_vars
    ), (
        f"{template_name}: backend container must wire SERPER_NUM_RESULTS "
        'via !Sub "${SerperNumResults}"'
    )
    assert any(
        isinstance(item, dict)
        and item.get("Name") == "EXPLAIN_MODE"
        and item.get("Value") == {"Ref": "ExplainMode"}
        for item in env_vars
    ), f"{template_name}: backend container must wire EXPLAIN_MODE via !Ref ExplainMode"


def test_f57_cfn_serper_cost_parameter_explain_mode_and_env_example() -> None:
    """F-57: Both AWS CFN templates wire SerperCostPerCallUsd, SerperNumResults & ExplainMode."""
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
    ecs_bad_explain["Parameters"]["ExplainMode"]["Default"] = "auto"
    with pytest.raises(AssertionError, match="ExplainMode"):
        _assert_serper_pricing_and_explain_mode(
            ecs_bad_explain, template_name="ecs-bad-explain", is_ecs=True
        )

    # Verify backend/.env.example updates (SERPER_NUM_RESULTS synced 20 -> 10 in fix-w3-ci-docs)
    env_example = BACKEND_ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    lines = [line.strip() for line in env_example.splitlines()]
    assert "SERPER_COST_PER_CALL_USD=0.0010" in lines
    assert "SERPER_COST_PER_CALL_USD=0.0005" not in lines
    assert "SERPER_NUM_RESULTS=10" in lines or "SERPER_NUM_RESULTS=20" in lines
    hmac_lines = [line for line in lines if line.startswith("TELEMETRY_HMAC_KEY=")]
    assert hmac_lines == ["TELEMETRY_HMAC_KEY="]


# ---------------------------------------------------------------------------
# Wave 3 — F-65 Shared ECR + Digest-Only, F-02/F-27 Secrets/KMS, F-19, F-103 Fitness
# ---------------------------------------------------------------------------


def test_f65_shared_bootstrap_ecr_stack_and_digest_only_patterns() -> None:
    """F-65 + F-84: Shared ECR stack has IMMUTABLE tags, ScanOnPush, 7d/20-count lifecycle."""
    ecr_path = SHARED_AWS_DIR / "cloudformation-ecr.yaml"
    ecr = _load_cfn_yaml(ecr_path)
    resources = ecr["Resources"]
    assert not any(
        isinstance(r, dict) and str(r.get("Type", "")).startswith("AWS::IAM::")
        for r in resources.values()
    )

    for repo_id, expected_suffix in (
        ("BackendEcrRepository", "-backend"),
        ("FrontendEcrRepository", "-frontend"),
    ):
        repo = resources[repo_id]
        assert repo["Type"] == "AWS::ECR::Repository"
        props = repo["Properties"]
        assert props["RepositoryName"] == {"Fn::Sub": f"${{ProjectName}}{expected_suffix}"}
        assert props["ImageTagMutability"] == "IMMUTABLE"
        assert props["ImageScanningConfiguration"] == {"ScanOnPush": True}
        assert props["EncryptionConfiguration"] == {"EncryptionType": "AES256"}
        policy = json.loads(props["LifecyclePolicy"]["LifecyclePolicyText"])
        rules = policy["rules"]
        assert len(rules) == 2
        assert rules[0]["selection"]["tagStatus"] == "untagged"
        assert rules[0]["selection"]["countNumber"] == 7
        assert rules[1]["selection"]["countType"] == "imageCountMoreThan"
        assert rules[1]["selection"]["countNumber"] == 20

    outputs = ecr["Outputs"]
    for out_key in (
        "BackendEcrRepositoryUri",
        "BackendEcrRepositoryArn",
        "FrontendEcrRepositoryUri",
        "FrontendEcrRepositoryArn",
    ):
        assert out_key in outputs and "Export" in outputs[out_key]

    # Digest-only AllowedPattern in BOTH App Runner and ECS Fargate compute stacks
    valid_digest = (
        "123456789012.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend@sha256:" + "a" * 64
    )
    rejected_uris = [
        "123456789012.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend:latest",
        "123456789012.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend:v0.1.0",
        "123456789012.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend:abc1234",
        "123456789012.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend@sha256:short",
        "123456789012.dkr.ecr.eu-central-1.amazonaws.com/commerce-ai-backend@sha256:" + "A" * 64,
    ]
    for cfn_path in (
        APP_RUNNER_DIR / "cloudformation-apprunner.yaml",
        ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml",
    ):
        tmpl = _load_cfn_yaml(cfn_path)
        for param_name in ("BackendImageUri", "FrontendImageUri"):
            pattern = re.compile(tmpl["Parameters"][param_name]["AllowedPattern"])
            assert pattern.fullmatch(valid_digest), f"{cfn_path.name}:{param_name} rejected digest"
            for bad_uri in rejected_uris:
                assert pattern.fullmatch(bad_uri) is None, (
                    f"{cfn_path.name}:{param_name} accepted non-digest URI {bad_uri!r}"
                )


def test_f02_f27_secrets_arn_patterns_kms_and_iam_coverage() -> None:
    """F-02/F-27/F-98: Required SessionSigningSecretArn, optional secrets/KMS, no `?` wildcard."""
    valid_secret_arn = (
        "arn:aws:secretsmanager:eu-central-1:123456789012:secret:commerce-ai/prod/session-Ab12Cd"
    )
    valid_kms_arn = "arn:aws:kms:eu-central-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"

    for cfn_path, role_id, is_ecs in (
        (APP_RUNNER_DIR / "cloudformation-apprunner.yaml", "AppRunnerBackendInstanceRole", False),
        (ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml", "EcsTaskExecutionRole", True),
    ):
        tmpl = _load_cfn_yaml(cfn_path)
        params = tmpl["Parameters"]

        required_secret_params = (
            "DatabaseUrlSecretArn",
            "RedisUrlSecretArn",
            "SerperApiKeySecretArn",
            "GeminiApiKeySecretArn",
            "GroqApiKeySecretArn",
            "LangfusePublicKeySecretArn",
            "LangfuseSecretKeySecretArn",
            "SessionSigningSecretArn",
        )
        optional_secret_params = (
            "SessionSigningPreviousSecretArn",
            "TelemetryHmacKeySecretArn",
            "BetaInviteCodesSecretArn",
        )
        for p in required_secret_params:
            pat = re.compile(params[p]["AllowedPattern"])
            assert pat.fullmatch(valid_secret_arn), f"{cfn_path.name}:{p}"
            assert pat.fullmatch("") is None, f"{cfn_path.name}:{p} must be required"
            assert pat.fullmatch(valid_secret_arn + "*") is None
            assert pat.fullmatch(valid_secret_arn + "?") is None, f"{cfn_path.name}:{p} allows '?'"
        for p in optional_secret_params:
            assert params[p]["Default"] == ""
            pat = re.compile(params[p]["AllowedPattern"])
            assert pat.fullmatch("") and pat.fullmatch(valid_secret_arn)
            assert pat.fullmatch(valid_secret_arn + "*") is None
            assert pat.fullmatch(valid_secret_arn + "?") is None

        kms_pat = re.compile(params["SecretsKmsKeyArn"]["AllowedPattern"])
        assert kms_pat.fullmatch("") and kms_pat.fullmatch(valid_kms_arn)
        assert kms_pat.fullmatch(valid_kms_arn + "*") is None
        assert kms_pat.fullmatch(valid_kms_arn + "?") is None

        # Verify backend IAM grants GetSecretValue for SessionSigningSecretArn + conditional KMS
        role_stmts = list(_iter_role_statements(tmpl["Resources"][role_id]["Properties"]))
        secrets_stmt = next(
            s for s in role_stmts if "secretsmanager:GetSecretValue" in _as_list(s.get("Action"))
        )
        unwrapped_res = list(_unwrap_conditional_items(_as_list(secrets_stmt.get("Resource"))))
        for ref_param in (
            "SessionSigningSecretArn",
            "SessionSigningPreviousSecretArn",
            "TelemetryHmacKeySecretArn",
            "BetaInviteCodesSecretArn",
        ):
            assert {"Ref": ref_param} in unwrapped_res, (
                f"{cfn_path.name}:{role_id} missing secret ref {ref_param}"
            )
        kms_stmt = next(s for s in role_stmts if "kms:Decrypt" in _as_list(s.get("Action")))
        assert kms_stmt["Resource"] == {"Ref": "SecretsKmsKeyArn"}
        assert "kms:ViaService" in json.dumps(kms_stmt.get("Condition", {}))

        # Verify container secret wiring includes SESSION_SIGNING_SECRET + conditional secrets
        if is_ecs:
            container_secrets = tmpl["Resources"]["BackendTaskDefinition"]["Properties"][
                "ContainerDefinitions"
            ][0]["Secrets"]
        else:
            container_secrets = tmpl["Resources"]["BackendAppRunnerService"]["Properties"][
                "SourceConfiguration"
            ]["ImageRepository"]["ImageConfiguration"]["RuntimeEnvironmentSecrets"]
        secret_names = {
            str(entry["Name"])
            for entry in _unwrap_conditional_items(container_secrets)
            if isinstance(entry, dict) and "Name" in entry
        }
        assert {
            "SESSION_SIGNING_SECRET",
            "SESSION_SIGNING_PREVIOUS_SECRET",
            "TELEMETRY_HMAC_KEY",
            "BETA_INVITE_CODES",
        } <= secret_names


def _assert_frontend_never_receives_session_signing_secret(
    template: dict[str, Any],
    *,
    template_name: str,
    is_ecs: bool,
) -> None:
    """Assert zero frontend resources/IAM/containers reference backend SessionSigningSecretArn."""
    resources = template["Resources"]
    frontend_resource_ids = (
        ("FrontendTaskExecutionRole", "FrontendBetaSecretsPolicy", "FrontendTaskDefinition")
        if is_ecs
        else (
            "AppRunnerFrontendInstanceRole",
            "AppRunnerFrontendBetaSecretsPolicy",
            "FrontendAppRunnerService",
        )
    )
    for rid in frontend_resource_ids:
        res_text = " ".join(_iter_value_strings(resources[rid]))
        assert "SessionSigningSecretArn" not in res_text, (
            f"{template_name}:{rid} must NEVER reference backend SessionSigningSecretArn (F-98)"
        )
        assert "SessionSigningPreviousSecretArn" not in res_text, (
            f"{template_name}:{rid} must NEVER reference SessionSigningPreviousSecretArn (F-98)"
        )
        assert "SESSION_SIGNING_SECRET" not in res_text, (
            f"{template_name}:{rid} must NEVER expose SESSION_SIGNING_SECRET to frontend"
        )

    policy_id = "FrontendBetaSecretsPolicy" if is_ecs else "AppRunnerFrontendBetaSecretsPolicy"
    policy_res = resources[policy_id]
    assert policy_res.get("Condition") == "HasFrontendBetaSecrets"
    policy_stmts = list(
        _unwrap_conditional_items(
            policy_res["Properties"]["PolicyDocument"].get("Statement", []) or []
        )
    )
    secrets_stmt = next(
        s for s in policy_stmts if "secretsmanager:GetSecretValue" in _as_list(s.get("Action"))
    )
    assert secrets_stmt["Resource"] == [
        {"Ref": "BetaInviteCodesSecretArn"},
        {"Ref": "BetaAccessSigningSecretArn"},
    ], f"{template_name}:{policy_id} must allow ONLY BetaInviteCodes + BetaAccessSigning ARNs"


def test_f98_frontend_signing_key_isolation_and_cfn_rules() -> None:
    """#58: Dedicated BetaAccessSigningSecretArn isolated from backend SessionSigningSecretArn."""
    valid_secret_arn = (
        "arn:aws:secretsmanager:eu-central-1:123456789012:secret:commerce-ai/prod/beta-sign-Ab12Cd"
    )
    for cfn_path, is_ecs in (
        (APP_RUNNER_DIR / "cloudformation-apprunner.yaml", False),
        (ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml", True),
    ):
        tmpl = _load_cfn_yaml(cfn_path)
        params = tmpl["Parameters"]
        assert "BetaAccessSigningSecretArn" in params, f"{cfn_path.name} missing param"
        assert params["BetaAccessSigningSecretArn"]["Default"] == ""
        pat = re.compile(params["BetaAccessSigningSecretArn"]["AllowedPattern"])
        assert pat.fullmatch("") and pat.fullmatch(valid_secret_arn)
        assert pat.fullmatch(valid_secret_arn + "*") is None
        assert pat.fullmatch(valid_secret_arn + "?") is None

        # Verify CFN Rules assertion enforcing non-empty distinct beta secrets when enabled
        rules = tmpl.get("Rules", {})
        beta_rule = rules.get("BetaAccessRequiresDedicatedSecrets")
        assert isinstance(beta_rule, dict), f"{cfn_path.name} missing CFN Rules beta gate check"
        assert beta_rule.get("RuleCondition") == {
            "Fn::Equals": [{"Ref": "BetaAccessEnabled"}, "true"]
        }
        assertions = beta_rule.get("Assertions", [])
        assert len(assertions) >= 3
        assert_exprs = [a.get("Assert") for a in assertions if isinstance(a, dict)]
        assert {
            "Fn::Not": [{"Fn::Equals": [{"Ref": "BetaInviteCodesSecretArn"}, ""]}]
        } in assert_exprs
        assert {
            "Fn::Not": [{"Fn::Equals": [{"Ref": "BetaAccessSigningSecretArn"}, ""]}]
        } in assert_exprs
        assert {
            "Fn::Not": [
                {
                    "Fn::Equals": [
                        {"Ref": "BetaAccessSigningSecretArn"},
                        {"Ref": "SessionSigningSecretArn"},
                    ]
                }
            ]
        } in assert_exprs

        _assert_frontend_never_receives_session_signing_secret(
            tmpl, template_name=cfn_path.name, is_ecs=is_ecs
        )

        # Negative check: leaking SessionSigningSecretArn into frontend policy must fail audit
        mutated = copy.deepcopy(tmpl)
        policy_id = "FrontendBetaSecretsPolicy" if is_ecs else "AppRunnerFrontendBetaSecretsPolicy"
        mutated["Resources"][policy_id]["Properties"]["PolicyDocument"]["Statement"][0]["Resource"][
            1
        ] = {"Ref": "SessionSigningSecretArn"}
        with pytest.raises(AssertionError, match="SessionSigningSecretArn"):
            _assert_frontend_never_receives_session_signing_secret(
                mutated, template_name="mutated", is_ecs=is_ecs
            )

    # Declarative frontend manifests and docker-compose.yml must never reuse session signing key
    ar_fe = _load_plain_yaml(APP_RUNNER_DIR / "apprunner-frontend.yaml")
    ar_fe_secrets = ar_fe["service"]["runtimeEnvironmentSecrets"]
    assert "beta-access-signing-secret" in ar_fe_secrets["BETA_ACCESS_SIGNING_SECRET"]
    assert "session-signing-secret" not in json.dumps(ar_fe)

    ecs_fe = _load_json(ECS_FARGATE_DIR / "task-definition-frontend.json")
    ecs_fe_secrets = {
        s["name"]: s["valueFrom"] for s in ecs_fe["containerDefinitions"][0]["secrets"]
    }
    assert "beta-access-signing-secret" in ecs_fe_secrets["BETA_ACCESS_SIGNING_SECRET"]
    assert "session-signing-secret" not in json.dumps(ecs_fe)

    compose = _load_plain_yaml(COMPOSE_PATH)
    fe_compose_env = _parse_compose_env(compose["services"]["frontend"]["environment"])
    assert "BETA_ACCESS_SIGNING_SECRET" in fe_compose_env
    assert "SESSION_SIGNING_SECRET" not in fe_compose_env
    assert "SESSION_SIGNING_SECRET" not in fe_compose_env["BETA_ACCESS_SIGNING_SECRET"]


def test_f19_negative_apprunner_frontend_sg_db_egress_fails() -> None:
    """Negative test (F-19): adding TCP 5432 egress to FrontendVpcConnectorSg must fail audit."""
    ar_base = _load_cfn_yaml(APP_RUNNER_DIR / "cloudformation-apprunner.yaml")
    mutated = copy.deepcopy(ar_base)
    mutated["Resources"]["FrontendVpcConnectorSg"]["Properties"]["SecurityGroupEgress"].append(
        {"IpProtocol": "tcp", "FromPort": 5432, "ToPort": 5432, "CidrIp": "10.0.0.0/16"}
    )
    with pytest.raises(AssertionError, match="DB/Redis"):
        _assert_apprunner_frontend_vpc_isolation(mutated)


def _resolve_cfn_scalar(value: Any, param_values: dict[str, str]) -> str:
    """Resolve simple CloudFormation scalar, Ref, or Fn::Sub values using parameter defaults."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, dict):
        if "Ref" in value:
            return param_values[str(value["Ref"])]
        if "Fn::Sub" in value:
            sub_tmpl = str(value["Fn::Sub"])
            return re.sub(
                r"\$\{([A-Za-z0-9_]+)\}",
                lambda m: param_values[m.group(1)],
                sub_tmpl,
            )
    raise AssertionError(f"Unsupported CFN env value expression: {value!r}")


def _extract_cfn_backend_env(template: dict[str, Any], *, is_ecs: bool) -> dict[str, str]:
    param_values = {
        str(k): str(v["Default"])
        for k, v in (template.get("Parameters") or {}).items()
        if isinstance(v, dict) and "Default" in v
    }
    param_values["Environment"] = "production"
    if is_ecs:
        raw_env = template["Resources"]["BackendTaskDefinition"]["Properties"][
            "ContainerDefinitions"
        ][0]["Environment"]
    else:
        raw_env = template["Resources"]["BackendAppRunnerService"]["Properties"][
            "SourceConfiguration"
        ]["ImageRepository"]["ImageConfiguration"]["RuntimeEnvironmentVariables"]
    return {
        str(item["Name"]): _resolve_cfn_scalar(item["Value"], param_values)
        for item in raw_env
        if isinstance(item, dict) and "Name" in item
    }


def _dummy_prod_secrets() -> dict[str, str]:
    return {
        "DATABASE_URL": "postgresql+asyncpg://user:pass@db.internal:5432/commerce_ai?ssl=require",
        "REDIS_URL": "rediss://:pass@redis.internal:6379/0",
        "SERPER_API_KEY": "test-serper-key-placeholder-value",
        "GEMINI_API_KEY": "test-gemini-key-placeholder-value",
        "GROQ_API_KEY": "test-groq-key-placeholder-value",
        "LANGFUSE_PUBLIC_KEY": "test-langfuse-public-placeholder",
        "LANGFUSE_SECRET_KEY": "test-langfuse-secret-placeholder",
        "SESSION_SIGNING_SECRET": "a" * 48,
        "TELEMETRY_HMAC_KEY": "b" * 48,
        "BETA_INVITE_CODES": "BetaInviteCode-Alpha123456,BetaInviteCode-Beta789012",
    }


def test_f103_production_manifest_fitness_against_app_settings() -> None:
    """F-103 / #30: Every AWS backend manifest validates cleanly in AppSettings(production)."""
    ar_cfn = _load_cfn_yaml(APP_RUNNER_DIR / "cloudformation-apprunner.yaml")
    ecs_cfn = _load_cfn_yaml(ECS_FARGATE_DIR / "cloudformation-ecs-waf.yaml")
    ar_desc = _load_plain_yaml(APP_RUNNER_DIR / "apprunner-backend.yaml")
    ecs_td = _load_json(ECS_FARGATE_DIR / "task-definition-backend.json")

    manifests: list[tuple[str, dict[str, str]]] = [
        ("cloudformation-apprunner.yaml", _extract_cfn_backend_env(ar_cfn, is_ecs=False)),
        ("cloudformation-ecs-waf.yaml", _extract_cfn_backend_env(ecs_cfn, is_ecs=True)),
        (
            "apprunner-backend.yaml",
            {str(k): str(v) for k, v in ar_desc["service"]["runtimeEnvironmentVariables"].items()},
        ),
        (
            "task-definition-backend.json",
            {
                str(item["name"]): str(item["value"])
                for item in ecs_td["containerDefinitions"][0]["environment"]
            },
        ),
    ]

    code_defaults = AppSettings(_env_file=None)
    dummy_secrets = _dummy_prod_secrets()

    for label, manifest_env in manifests:
        assert manifest_env["APP_ENV"] == "production", label
        assert manifest_env["CATALOG_MODE"] == "serper", label
        assert manifest_env["LLM_MODE"] == "live", label
        assert manifest_env["OBSERVABILITY_MODE"] == "langfuse", label

        combined_env = {**manifest_env, **dummy_secrets}
        kwargs = {k.lower(): v for k, v in combined_env.items()}
        loaded = AppSettings(_env_file=None, **kwargs)

        # 100% parity with approved Bundle 1 routing & budget code defaults (#8 N-1, F-103)
        assert loaded.app_env == "production", label
        assert (
            loaded.llm_primary_model == code_defaults.llm_primary_model == "groq/openai/gpt-oss-20b"
        ), label
        assert (
            loaded.llm_fallback_model
            == code_defaults.llm_fallback_model
            == "gemini/gemini-2.5-flash-lite"
        ), label
        assert loaded.llm_timeout_seconds == code_defaults.llm_timeout_seconds == 0.85, label
        assert (
            loaded.llm_fallback_timeout_seconds
            == code_defaults.llm_fallback_timeout_seconds
            == 0.75
        ), label
        assert loaded.serper_timeout_seconds == code_defaults.serper_timeout_seconds == 2.2, label
        assert loaded.serper_num_results == code_defaults.serper_num_results == 10, label
        assert (
            loaded.serper_cost_per_call_usd
            == code_defaults.serper_cost_per_call_usd
            == Decimal("0.0010")
        ), label
        assert loaded.request_deadline_seconds == code_defaults.request_deadline_seconds == 3.0, (
            label
        )
        assert loaded.distributed_lock_ttl_ms == code_defaults.distributed_lock_ttl_ms == 3500, (
            label
        )
        assert loaded.explain_mode == code_defaults.explain_mode == "template", label

        # Closed-beta quotas, beta gate, versioning, host & release parity
        assert loaded.daily_spend_cap_usd == Decimal("5.00"), label
        assert loaded.daily_session_quota == 50, label
        assert loaded.daily_ip_quota == 500, label
        assert loaded.beta_access_enabled is True, label
        assert loaded.catalog_version == "1", label
        assert loaded.langfuse_host == "https://cloud.langfuse.com", label
        assert loaded.app_release == code_defaults.app_release, label

    # Negative check: re-introducing F-68 `auto`/`seed`/`fake` modes in prod MUST fail validation
    base_kwargs = {k.lower(): v for k, v in {**manifests[0][1], **dummy_secrets}.items()}
    for bad_key, bad_val in (
        ("catalog_mode", "auto"),
        ("catalog_mode", "seed"),
        ("llm_mode", "auto"),
        ("llm_mode", "fake"),
        ("observability_mode", "auto"),
    ):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, **{**base_kwargs, bad_key: bad_val})
