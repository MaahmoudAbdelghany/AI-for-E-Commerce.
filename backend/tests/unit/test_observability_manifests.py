"""Offline static validation for Feature 6.2 observability CloudFormation, Runbook & CI."""

from __future__ import annotations

import io
import json
import re
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
OBS_CFN_PATH = REPO_ROOT / "infra" / "aws" / "observability" / "cloudformation-observability.yaml"
ECS_CFN_PATH = REPO_ROOT / "infra" / "aws" / "ecs-fargate" / "cloudformation-ecs-waf.yaml"
APPRUNNER_CFN_PATH = REPO_ROOT / "infra" / "aws" / "app-runner" / "cloudformation-apprunner.yaml"
RUNBOOK_PATH = REPO_ROOT / "infra" / "aws" / "RUNBOOK.md"
LIVE_EVAL_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "live-evals.yml"
BACKEND_SRC_DIR = REPO_ROOT / "backend" / "src"

_SHA_PIN_RE = re.compile(r"^[A-Za-z0-9._/-]+@[0-9a-f]{40}$")


def _cfn_yaml_loader() -> type[yaml.SafeLoader]:
    loader = type("ObservabilityCfnLoader", (yaml.SafeLoader,), {})
    tags = (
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

    def _construct_tag(
        loader_instance: yaml.SafeLoader,
        tag_suffix: str,
        node: yaml.Node,
    ) -> Any:
        if isinstance(node, yaml.ScalarNode):
            value: Any = loader_instance.construct_scalar(node)
        elif isinstance(node, yaml.SequenceNode):
            value = loader_instance.construct_sequence(node, deep=True)
        else:
            value = loader_instance.construct_mapping(node, deep=True)
        return {f"Fn::{tag_suffix}": value}

    for tag in tags:
        short = tag[1:]
        loader.add_constructor(tag, lambda ldr, nd, s=short: _construct_tag(ldr, s, nd))
    return loader


def _load_cfn(path: Path = OBS_CFN_PATH) -> dict[str, Any]:
    parsed = yaml.load(path.read_text(encoding="utf-8"), Loader=_cfn_yaml_loader())
    assert isinstance(parsed, dict)
    return parsed


def _expected_dynamic_log_group() -> dict[str, Any]:
    return {
        "Fn::If": [
            "HasCustomBackendLogGroupName",
            {"Fn::Ref": "BackendLogGroupName"},
            {"Fn::Sub": "/ecs/${ProjectName}-${Environment}-backend"},
        ]
    }


def _expected_dynamic_metric_namespace() -> dict[str, Any]:
    return {
        "Fn::If": [
            "HasCustomMetricNamespace",
            {"Fn::Ref": "MetricNamespace"},
            {"Fn::Sub": "CommerceAI/${Environment}"},
        ]
    }


def _unwrap_sub(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Fn::Sub" in value:
        sub_val = value["Fn::Sub"]
        if isinstance(sub_val, str):
            return sub_val
        if isinstance(sub_val, list) and sub_val:
            return str(sub_val[0])
    return str(value)


def _extract_alarm_metric_info(props: dict[str, Any]) -> tuple[str | None, list[str]]:
    if "MetricName" in props:
        return str(props["MetricName"]), []
    metric_names: list[str] = []
    expressions: list[str] = []
    for entry in props.get("Metrics", []):
        if "Expression" in entry:
            expressions.append(_unwrap_sub(entry["Expression"]))
        metric_stat = entry.get("MetricStat", {})
        metric = metric_stat.get("Metric", {})
        if "MetricName" in metric:
            metric_names.append(str(metric["MetricName"]))
    return (metric_names[0] if metric_names else None), expressions


def test_t1_12_observability_cfn_no_iam_secrets_and_valid_metric_filters() -> None:
    """Verify MetricFilters match structured backend events, dynamic env wiring & zero IAM."""
    raw_text = OBS_CFN_PATH.read_text(encoding="utf-8")
    template = _load_cfn()

    params = template["Parameters"]
    for required_param in (
        "ProjectName",
        "Environment",
        "BackendLogGroupName",
        "MetricNamespace",
        "DailySpendCapUsd",
        "MinTurnsForRatioAlarms",
        "AlarmEmail",
        "AlertTopicKmsKeyId",
        "EnableMonthlyAwsBudget",
        "MonthlyBudgetLimitUsd",
    ):
        assert required_param in params, f"Missing observability param: {required_param}"

    # F-66 + F-67 + F-73: staging/production alignment, beta ratio guard = 5, dynamic namespace
    assert params["Environment"]["Default"] == "production"
    assert params["Environment"]["AllowedValues"] == ["staging", "production"]
    assert params["MinTurnsForRatioAlarms"]["Default"] == 5
    assert params["MetricNamespace"]["Default"] == ""
    assert "CommerceAI/Production" not in raw_text, (
        "MetricNamespace must derive dynamically as CommerceAI/${Environment} (F-73)"
    )

    conditions = template["Conditions"]
    for cond_name in (
        "HasAlarmEmail",
        "HasKmsKey",
        "HasCustomBackendLogGroupName",
        "HasCustomMetricNamespace",
        "CreateMonthlyAwsBudget",
    ):
        assert cond_name in conditions, f"Missing observability Condition: {cond_name}"

    resources = template["Resources"]
    assert not any(
        isinstance(res, dict) and str(res.get("Type", "")).startswith("AWS::IAM::")
        for res in resources.values()
    ), "Observability stack must contain ZERO AWS::IAM resources"

    # F-81: Optional KMS encryption on AlertTopic gated by HasKmsKey
    alert_topic_props = resources["AlertTopic"]["Properties"]
    assert alert_topic_props["KmsMasterKeyId"] == {
        "Fn::If": ["HasKmsKey", {"Fn::Ref": "AlertTopicKmsKeyId"}, {"Fn::Ref": "AWS::NoValue"}]
    }

    for secret_pattern in (
        r"AIza[0-9A-Za-z_-]{20,}",
        r"gsk_[0-9A-Za-z]{20,}",
        r"sk-[0-9A-Za-z]{20,}",
    ):
        assert not re.search(secret_pattern, raw_text)

    metric_filters = {
        name: res["Properties"]
        for name, res in resources.items()
        if isinstance(res, dict) and res.get("Type") == "AWS::Logs::MetricFilter"
    }
    assert len(metric_filters) >= 27

    # F-77: Dead Tier2CountFilter must be removed and replaced with rule_fallback + guardrail
    assert "Tier2CountFilter" not in metric_filters
    assert '$.tier = "tier2"' not in raw_text
    assert (
        metric_filters["RuleFallbackCountFilter"]["FilterPattern"]
        == '{ $.event = "chat_turn_completed" && $.tier = "rule_fallback" }'
    )
    assert (
        metric_filters["GuardrailRefusalCountFilter"]["FilterPattern"]
        == '{ $.event = "chat_turn_completed" && $.tier = "guardrail" }'
    )

    # F-78: Circuit breaker transition filter catches /api/v1/search trips too
    assert (
        metric_filters["CircuitBreakerTransitionFilter"]["FilterPattern"]
        == '{ $.event = "circuit_breaker_transition" && $.to_state = "open" }'
    )

    # F-67: Unhandled 500 & SSE stream error filters
    assert (
        metric_filters["Http500UnhandledFilter"]["FilterPattern"]
        == '{ $.event = "http_500_unhandled" }'
    )
    assert (
        metric_filters["SseStreamErrorFilter"]["FilterPattern"]
        == '{ $.event = "sse_stream_error" }'
    )

    # F-80: Cache hit/miss latency split, L1/L2 cache hits, reasoning & cached input tokens
    assert "$.cache_hit" in metric_filters["CacheHitLatencyMsFilter"]["FilterPattern"]
    assert "$.cache_hit" in metric_filters["CacheMissLatencyMsFilter"]["FilterPattern"]
    assert "$.cache_hit_type" in metric_filters["L1CacheHitFilter"]["FilterPattern"]
    assert "$.cache_hit_type" in metric_filters["L2CacheHitFilter"]["FilterPattern"]
    assert "$.reasoning_tokens" in metric_filters["ReasoningTokensFilter"]["FilterPattern"]
    assert "$.cached_input_tokens" in metric_filters["CachedInputTokensFilter"]["FilterPattern"]

    metric_names: set[str] = set()
    patterns_joined = " ".join(mf["FilterPattern"] for mf in metric_filters.values())
    for expected_event in (
        "chat_turn_completed",
        "spend_recorded",
        "feedback_recorded",
        "spend_ledger_unavailable",
        "spend_record_failed",
        "pricing_fallback_used",
        "http_500_unhandled",
        "sse_stream_error",
        "circuit_breaker_transition",
    ):
        assert f'$.event = "{expected_event}"' in patterns_joined

    expected_f09_filters = {
        "SpendLedgerUnavailableFilter": (
            '{ $.event = "spend_ledger_unavailable" }',
            "SpendLedgerUnavailableCount",
        ),
        "SpendRecordFailedFilter": (
            '{ $.event = "spend_record_failed" }',
            "SpendRecordFailedCount",
        ),
        "PricingFallbackUsedFilter": (
            '{ $.event = "pricing_fallback_used" }',
            "PricingFallbackUsedCount",
        ),
    }
    for filter_name, (expected_pattern, expected_metric_name) in expected_f09_filters.items():
        assert filter_name in metric_filters, f"Missing F-09 MetricFilter: {filter_name}"
        mf_props = metric_filters[filter_name]
        assert mf_props["FilterPattern"] == expected_pattern
        transforms = mf_props["MetricTransformations"]
        assert len(transforms) == 1
        assert transforms[0]["MetricName"] == expected_metric_name
        assert transforms[0]["MetricValue"] == "1"
        assert transforms[0]["DefaultValue"] == 0
        assert transforms[0]["Unit"] == "Count"

    expected_lg = _expected_dynamic_log_group()
    expected_ns = _expected_dynamic_metric_namespace()
    for mf_name, mf_props in metric_filters.items():
        assert mf_props["LogGroupName"] == expected_lg, mf_name
        for transform in mf_props["MetricTransformations"]:
            assert transform["MetricNamespace"] == expected_ns, mf_name
            metric_names.add(str(transform["MetricName"]))
            # Dynamic field extractions ($.*) must omit DefaultValue per CloudWatch Logs API
            if str(transform["MetricValue"]).startswith("$."):
                assert "DefaultValue" not in transform, mf_name

    assert {
        "ChatTurnCount",
        "ChatTurnLatencyMs",
        "CacheHitLatencyMs",
        "CacheMissLatencyMs",
        "DegradedTurnCount",
        "CacheHitCount",
        "L1CacheHitCount",
        "L2CacheHitCount",
        "CacheLookupCount",
        "Tier0TurnCount",
        "Tier1TurnCount",
        "RuleFallbackTurnCount",
        "GuardrailRefusalTurnCount",
        "LlmTurnCount",
        "LlmFallbackUsedCount",
        "TokensIn",
        "TokensOut",
        "ReasoningTokens",
        "CachedInputTokens",
        "CircuitBreakerOpenCount",
        "CircuitBreakerTransitionOpenCount",
        "OffTopicOrRefusedCount",
        "Http500UnhandledCount",
        "SseStreamErrorCount",
        "SpendUsd",
        "FeedbackUpCount",
        "FeedbackDownCount",
        "SpendLedgerUnavailableCount",
        "SpendRecordFailedCount",
        "PricingFallbackUsedCount",
    } <= metric_names


def test_t1_13_dashboard_json_parses_and_contains_all_10_widgets() -> None:
    """Verify DashboardBody is valid JSON, fixes Widget 6 math/axes, and covers all 13 widgets."""
    template = _load_cfn()
    dashboard = template["Resources"]["OperationsDashboard"]
    assert dashboard["Type"] == "AWS::CloudWatch::Dashboard"

    sub_expr = dashboard["Properties"]["DashboardBody"]["Fn::Sub"]
    assert isinstance(sub_expr, list) and len(sub_expr) == 2
    assert sub_expr[1]["ResolvedMetricNamespace"] == _expected_dynamic_metric_namespace()

    body_text = _unwrap_sub(dashboard["Properties"]["DashboardBody"])
    parsed_body = json.loads(body_text)
    widgets = parsed_body["widgets"]
    assert len(widgets) == 13

    serialized = json.dumps(widgets)
    assert "Tier2TurnCount" not in serialized, "Dead Tier2TurnCount must not appear on dashboard"
    for expected_metric in (
        "ChatTurnCount",
        "ChatTurnLatencyMs",
        "CacheHitLatencyMs",
        "CacheMissLatencyMs",
        "CacheHitCount",
        "L1CacheHitCount",
        "L2CacheHitCount",
        "CacheLookupCount",
        "Tier0TurnCount",
        "Tier1TurnCount",
        "RuleFallbackTurnCount",
        "GuardrailRefusalTurnCount",
        "LlmTurnCount",
        "LlmFallbackUsedCount",
        "TokensIn",
        "TokensOut",
        "ReasoningTokens",
        "CachedInputTokens",
        "SpendUsd",
        "DegradedTurnCount",
        "OffTopicOrRefusedCount",
        "CircuitBreakerTransitionOpenCount",
        "CircuitBreakerOpenCount",
        "Http500UnhandledCount",
        "SseStreamErrorCount",
        "FeedbackUpCount",
        "FeedbackDownCount",
        "SpendLedgerUnavailableCount",
        "SpendRecordFailedCount",
        "PricingFallbackUsedCount",
    ):
        assert expected_metric in serialized, f"Missing dashboard metric: {expected_metric}"

    # F-80: Widget 5 uses LlmTurnCount as fallback rate denominator
    w5 = next(w for w in widgets if "5." in w["properties"]["title"])
    assert "LlmTurnCount" in json.dumps(w5)
    assert "ChatTurnCount" not in json.dumps(w5)

    # F-62 + F-81: Widget 6 uses 24h period (86400) and dual left/right Y-axes
    w6 = next(w for w in widgets if "6." in w["properties"]["title"])
    w6_props = w6["properties"]
    assert w6_props["period"] == 86400, (
        "Widget 6 must use period=86400 (24h spend vs DailySpendCapUsd, not hourly 3600)"
    )
    assert "left" in w6_props.get("yAxis", {}) and "right" in w6_props.get("yAxis", {})
    w6_metrics = w6_props["metrics"]
    assert w6_metrics[0][-1]["yAxis"] == "left"
    assert w6_metrics[1][0]["yAxis"] == "right"

    # F-81: Widget 10 separates vote counts (left) and positive % (right)
    w10 = next(w for w in widgets if "10." in w["properties"]["title"])
    w10_props = w10["properties"]
    assert "left" in w10_props.get("yAxis", {}) and "right" in w10_props.get("yAxis", {})
    assert w10_props["metrics"][0][-1]["yAxis"] == "left"
    assert w10_props["metrics"][1][-1]["yAxis"] == "left"
    assert w10_props["metrics"][2][0]["yAxis"] == "right"

    health_widgets = [
        w
        for w in widgets
        if all(
            metric_name in json.dumps(w)
            for metric_name in (
                "SpendLedgerUnavailableCount",
                "SpendRecordFailedCount",
                "PricingFallbackUsedCount",
            )
        )
    ]
    assert len(health_widgets) == 1, "Expected dedicated Spend-Ledger & Pricing Health widget"
    health_props = health_widgets[0]["properties"]
    assert health_props["stat"] == "Sum"
    assert health_props["period"] == 300


def test_t1_14_all_7_alarms_thresholds_volume_guards_and_sns_wiring() -> None:
    """Verify all 10 operational + 3 rollback alarms and F-63 monthly AWS budget target SNS."""
    template = _load_cfn()
    resources = template["Resources"]
    assert resources["AlertTopic"]["Type"] == "AWS::SNS::Topic"
    assert resources["AlertEmailSubscription"]["Type"] == "AWS::SNS::Subscription"

    # F-63: Monthly AWS cost budget guardrail
    budget_res = resources["MonthlyAwsCostBudget"]
    assert budget_res["Type"] == "AWS::Budgets::Budget"
    assert budget_res["Condition"] == "CreateMonthlyAwsBudget"
    budget_props = budget_res["Properties"]
    assert budget_props["Budget"]["BudgetType"] == "COST"
    assert budget_props["Budget"]["TimeUnit"] == "MONTHLY"
    assert budget_props["Budget"]["BudgetLimit"]["Amount"] == {"Fn::Ref": "MonthlyBudgetLimitUsd"}
    notif_types = {
        n["Notification"]["NotificationType"] for n in budget_props["NotificationsWithSubscribers"]
    }
    assert notif_types == {"ACTUAL", "FORECASTED"}
    assert resources["AlertTopicBudgetsPolicy"]["Type"] == "AWS::SNS::TopicPolicy"

    alarms = {
        name: res["Properties"]
        for name, res in resources.items()
        if isinstance(res, dict) and res.get("Type") == "AWS::CloudWatch::Alarm"
    }
    assert set(alarms.keys()) == {
        "LatencyP95HighAlarm",
        "DegradedRateHighAlarm",
        "CacheHitRatioLowAlarm",
        "DailySpendHighAlarm",
        "CircuitBreakerOpenAlarm",
        "Http500UnhandledAlarm",
        "SseStreamErrorAlarm",
        "SpendLedgerUnavailableAlarm",
        "SpendRecordFailedAlarm",
        "PricingFallbackUsedAlarm",
        "RollbackTriggerLatencyAlarm",
        "RollbackTriggerDegradedAlarm",
        "RollbackTriggerErrorsAlarm",
    }

    expected_ns = _expected_dynamic_metric_namespace()
    for name, props in alarms.items():
        assert props["TreatMissingData"] == "notBreaching", name
        assert {"Fn::Ref": "AlertTopic"} in props["AlarmActions"], name
        assert {"Fn::Ref": "AlertTopic"} in props["OKActions"], name

    # 1. P95 latency > 3000ms for 2 consecutive 5-minute windows
    lat = alarms["LatencyP95HighAlarm"]
    assert lat["Namespace"] == expected_ns
    assert lat["ExtendedStatistic"] == "p95"
    assert lat["Threshold"] == 3000
    assert lat["Period"] == 300
    assert lat["EvaluationPeriods"] == 2
    assert lat["ComparisonOperator"] == "GreaterThanThreshold"

    # 2. Degraded rate > 5% over 15m with MinTurnsForRatioAlarms guard
    deg = alarms["DegradedRateHighAlarm"]
    assert deg["Threshold"] == 0.05
    assert deg["ComparisonOperator"] == "GreaterThanThreshold"
    _, deg_exprs = _extract_alarm_metric_info(deg)
    assert any("MinTurnsForRatioAlarms" in expr for expr in deg_exprs)

    # 3. Cache hit ratio < 40% over 1h returning 1 below sample floor so cold hours don't alarm
    cache = alarms["CacheHitRatioLowAlarm"]
    assert cache["Threshold"] == 0.40
    assert cache["ComparisonOperator"] == "LessThanThreshold"
    _, cache_exprs = _extract_alarm_metric_info(cache)
    assert any("MinTurnsForRatioAlarms" in expr and ", 1)" in expr for expr in cache_exprs)

    # 4. Daily spend > 80% of DailySpendCapUsd
    spend = alarms["DailySpendHighAlarm"]
    assert spend["Threshold"] == 0.8
    _, spend_exprs = _extract_alarm_metric_info(spend)
    assert any("DailySpendCapUsd" in expr for expr in spend_exprs)

    # 5. Circuit breaker transition to OPEN >= 1 in 60s (F-78)
    breaker = alarms["CircuitBreakerOpenAlarm"]
    assert breaker["Namespace"] == expected_ns
    assert breaker["MetricName"] == "CircuitBreakerTransitionOpenCount"
    assert breaker["Threshold"] == 1
    assert breaker["Period"] == 60
    assert breaker["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"

    # 6-10. Unhandled 500, SSE error, and F-09 spend-ledger/pricing alarms (>= 1 in 300s)
    event_alarm_metrics = {
        "Http500UnhandledAlarm": "Http500UnhandledCount",
        "SseStreamErrorAlarm": "SseStreamErrorCount",
        "SpendLedgerUnavailableAlarm": "SpendLedgerUnavailableCount",
        "SpendRecordFailedAlarm": "SpendRecordFailedCount",
        "PricingFallbackUsedAlarm": "PricingFallbackUsedCount",
    }
    for alarm_name, metric_name in event_alarm_metrics.items():
        alarm_props = alarms[alarm_name]
        assert alarm_props["Namespace"] == expected_ns, alarm_name
        assert alarm_props["MetricName"] == metric_name, alarm_name
        assert alarm_props["Statistic"] == "Sum", alarm_name
        assert alarm_props["Period"] == 300, alarm_name
        assert alarm_props["EvaluationPeriods"] == 1, alarm_name
        assert alarm_props["ComparisonOperator"] == "GreaterThanOrEqualToThreshold", alarm_name
        assert alarm_props["Threshold"] == 1, alarm_name
        assert alarm_props["TreatMissingData"] == "notBreaching", alarm_name

    # 11-13. Rollback triggers (> 4000ms P95, > 10% degraded, >= 3 500/SSE errors)
    rb_lat = alarms["RollbackTriggerLatencyAlarm"]
    assert rb_lat["ExtendedStatistic"] == "p95"
    assert rb_lat["Threshold"] == 4000
    rb_deg = alarms["RollbackTriggerDegradedAlarm"]
    assert rb_deg["Threshold"] == 0.10
    rb_err = alarms["RollbackTriggerErrorsAlarm"]
    assert rb_err["Threshold"] == 3
    assert rb_err["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
    _, rb_err_exprs = _extract_alarm_metric_info(rb_err)
    assert any("http500" in expr and "sse_err" in expr for expr in rb_err_exprs)


def test_f66_cross_stack_environment_and_log_group_alignment() -> None:
    """F-66: Observability Environment & default BackendLogGroupName align verbatim with ECS/AR."""
    obs = _load_cfn(OBS_CFN_PATH)
    ecs = _load_cfn(ECS_CFN_PATH)
    ar = _load_cfn(APPRUNNER_CFN_PATH)

    for label, tmpl in (("ecs", ecs), ("apprunner", ar)):
        assert (
            obs["Parameters"]["Environment"]["AllowedValues"]
            == (tmpl["Parameters"]["Environment"]["AllowedValues"])
        ), f"Environment AllowedValues mismatch vs {label}"
        assert (
            obs["Parameters"]["Environment"]["Default"]
            == (tmpl["Parameters"]["Environment"]["Default"])
        ), f"Environment Default mismatch vs {label}"

    ecs_log_group = ecs["Resources"]["BackendLogGroup"]["Properties"]["LogGroupName"]
    obs_default_lg = obs["Outputs"]["BackendLogGroupNameOutput"]["Value"]["Fn::If"][2]
    assert (
        obs_default_lg == ecs_log_group == {"Fn::Sub": "/ecs/${ProjectName}-${Environment}-backend"}
    )
    assert "BackendLogGroupName" in ecs["Outputs"]
    assert "BackendLogGroupName" in ar["Outputs"]


def test_t1_15_and_t1_16_runbook_and_zero_boto3_in_backend() -> None:
    """Verify RUNBOOK.md observability/rollback/feedback sections and zero boto3 in src."""
    runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
    lower = runbook.lower()
    for required_section in (
        "cloudformation-observability.yaml",
        "alerttopic",
        "rollback",
        "p95 > 4s",
        "degraded rate > 10%",
        "30 minutes",
        "live-evals.yml",
        "user_feedback",
        "feedback_recorded",
        "golden_dataset.json",
    ):
        assert required_section in lower, f"Missing RUNBOOK coverage: {required_section}"

    # INV-02: zero AWS SDK imports anywhere under backend/src
    for py_file in BACKEND_SRC_DIR.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert "import boto3" not in content and "from boto3" not in content, str(py_file)
        assert "import botocore" not in content and "from botocore" not in content, str(py_file)


def test_t1_17_and_t3_11_live_eval_workflow_triggers_pins_and_secrets_safety() -> None:
    """Verify F-39 live-eval triggers, SHA pins, persist-credentials, parity, and fail-loud."""
    raw_text = LIVE_EVAL_WORKFLOW_PATH.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)
    assert isinstance(parsed, dict)

    on_cfg = parsed.get("on", parsed.get(True))
    assert isinstance(on_cfg, dict)
    assert set(on_cfg.keys()) == {"schedule", "workflow_dispatch"}
    assert "push" not in on_cfg
    assert "pull_request" not in on_cfg

    cron_entries = on_cfg["schedule"]
    assert isinstance(cron_entries, list) and cron_entries
    assert any(
        isinstance(entry, dict) and str(entry.get("cron", "")).strip().endswith(" 1")
        for entry in cron_entries
    )

    dispatch_inputs = on_cfg["workflow_dispatch"]["inputs"]
    assert dispatch_inputs["max_cases"]["default"] == "18"
    assert dispatch_inputs["max_cost_usd"]["default"] == "0.50"
    assert dispatch_inputs["allow_missing_fallback"]["type"] == "boolean"
    assert dispatch_inputs["allow_missing_fallback"]["default"] is False
    assert dispatch_inputs["allow_subset"]["type"] == "boolean"
    assert dispatch_inputs["allow_subset"]["default"] is False

    assert parsed["permissions"] == {"contents": "read"}
    assert "concurrency" in parsed

    jobs = parsed["jobs"]
    job = jobs["weekly-live-evals"]
    assert isinstance(job.get("timeout-minutes"), int) and 1 <= job["timeout-minutes"] <= 30

    steps = job["steps"]
    uses_refs = [step["uses"] for step in steps if "uses" in step]
    assert len(uses_refs) >= 3
    for ref in uses_refs:
        assert _SHA_PIN_RE.match(ref), f"GitHub Action must be pinned to a 40-char SHA: {ref}"

    checkout_steps = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert len(checkout_steps) == 1
    assert checkout_steps[0].get("with", {}).get("persist-credentials") is False

    secrets_step = next(step for step in steps if step.get("id") == "secrets_check")
    assert secrets_step.get("working-directory") == "."
    secrets_run = str(secrets_step.get("run", ""))
    assert "::error::" in secrets_run
    assert "exit 1" in secrets_run
    assert "configured=false" not in secrets_run
    assert 'EVENT_NAME}" = "workflow_dispatch"' in secrets_run
    for secret_name in ("SERPER_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"):
        assert secret_name in secrets_run
        assert f"${{{{ secrets.{secret_name} }}}}" in raw_text

    run_eval_step = next(
        step
        for step in steps
        if "pytest tests/evals/test_live_evals.py" in str(step.get("run", ""))
    )
    run_env = run_eval_step.get("env", {})
    assert run_env.get("LIVE_EVAL_OPT_IN") == "1"
    assert run_env.get("EXPLAIN_MODE") == "template"
    assert run_env.get("SERPER_COST_PER_CALL_USD") == "0.0010"
    assert "LIVE_EVAL_ALLOW_MISSING_FALLBACK" in run_env
    assert "LIVE_EVAL_ALLOW_SUBSET" in run_env

    # Prevent secret echo / shell interpolation of secrets
    for line in raw_text.splitlines():
        if "echo" in line and "secrets." in line:
            raise AssertionError(f"Secret reference must never be echoed: {line}")


def _extract_workflow_python_heredocs() -> list[str]:
    parsed = yaml.safe_load(LIVE_EVAL_WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps = parsed["jobs"]["weekly-live-evals"]["steps"]
    run_eval_step = next(
        step
        for step in steps
        if "pytest tests/evals/test_live_evals.py" in str(step.get("run", ""))
    )
    script = str(run_eval_step["run"])
    return re.findall(r"<<'PY'\n(.*?)\nPY\b", script, flags=re.DOTALL)


def _run_embedded_snippet(
    code: str, monkeypatch: pytest.MonkeyPatch, env: dict[str, str | None]
) -> tuple[str, str]:
    for key, val in env.items():
        if val is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, val)
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    compiled = compile(code, "<live-evals.yml>", "exec")
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        exec(compiled, {"__name__": "__main__"})
    return stdout_buf.getvalue().strip(), stderr_buf.getvalue().strip()


def test_f39_live_eval_workflow_clamping_scripts_enforce_cost_and_case_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Execute the exact Python clamping blocks in live-evals.yml across boundary inputs."""
    snippets = _extract_workflow_python_heredocs()
    assert len(snippets) == 2, "Expected max_cases and max_cost_usd Python clamping blocks"
    cases_code, cost_code = snippets

    # max_cases clamping: default 18, floor 18 without opt-in, floor 4 with opt-in, cap 20
    case_expectations: list[tuple[str | None, str, str]] = [
        (None, "0", "18"),
        ("", "0", "18"),
        ("0", "0", "18"),
        ("-5", "0", "18"),
        ("abc", "0", "18"),
        ("1", "0", "18"),
        ("17", "0", "18"),
        ("18", "0", "18"),
        ("20", "0", "20"),
        ("99", "0", "20"),
        ("0", "1", "18"),
        ("1", "1", "4"),
        ("3", "1", "4"),
        ("4", "1", "4"),
        ("10", "1", "10"),
        ("25", "1", "20"),
    ]
    for raw_cases, allow_subset, expected_cases in case_expectations:
        out, _ = _run_embedded_snippet(
            cases_code,
            monkeypatch,
            {"RAW_MAX_CASES": raw_cases, "LIVE_EVAL_ALLOW_SUBSET": allow_subset},
        )
        assert out == expected_cases, (
            f"RAW_MAX_CASES={raw_cases!r}, allow_subset={allow_subset!r} -> {out!r}"
        )

    # max_cost_usd clamping: default 0.50, reject <=0 / non-finite / invalid -> 0.50, cap <= 2.00
    cost_expectations: list[tuple[str | None, Decimal]] = [
        (None, Decimal("0.50")),
        ("", Decimal("0.50")),
        ("0", Decimal("0.50")),
        ("0.00", Decimal("0.50")),
        ("-2.50", Decimal("0.50")),
        ("invalid", Decimal("0.50")),
        ("NaN", Decimal("0.50")),
        ("Infinity", Decimal("0.50")),
        ("0.50", Decimal("0.50")),
        ("1.25", Decimal("1.25")),
        ("2.00", Decimal("2.00")),
        ("2.01", Decimal("2.00")),
        ("500.00", Decimal("2.00")),
        ("1e9", Decimal("2.00")),
    ]
    for raw_cost, expected_cost in cost_expectations:
        out, _ = _run_embedded_snippet(cost_code, monkeypatch, {"RAW_MAX_COST_USD": raw_cost})
        parsed_out = Decimal(out)
        assert parsed_out == expected_cost, f"RAW_MAX_COST_USD={raw_cost!r} -> {out!r}"
        assert Decimal("0") < parsed_out <= Decimal("2.00")
