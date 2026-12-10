"""Typed FastAPI dependency accessors reading pre-wired application and request state."""

import uuid
from typing import cast

from fastapi import Request

from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.api.session_tokens import SessionTokenSigner
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import (
    CatalogProvider,
    DailyQuotaStore,
    SpendLedger,
    TelemetryTracer,
)


def get_settings(request: Request) -> AppSettings:
    """Return the AppSettings instance attached to app.state."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise RuntimeError("Application settings are not initialized on app.state")
    return cast(AppSettings, settings)


def get_workflow(request: Request) -> ShoppingAssistantWorkflow:
    """Return the ShoppingAssistantWorkflow attached to app.state."""
    workflow = getattr(request.app.state, "workflow", None)
    if workflow is None:
        raise RuntimeError("ShoppingAssistantWorkflow is not initialized on app.state")
    return cast(ShoppingAssistantWorkflow, workflow)


def get_catalog_provider(request: Request) -> CatalogProvider:
    """Return the CatalogProvider attached to app.state."""
    provider = getattr(request.app.state, "catalog_provider", None)
    if provider is None:
        raise RuntimeError("CatalogProvider is not initialized on app.state")
    return cast(CatalogProvider, provider)


def get_telemetry_tracer(request: Request) -> TelemetryTracer:
    """Return the TelemetryTracer attached to app.state."""
    tracer = getattr(request.app.state, "telemetry_tracer", None)
    if tracer is None:
        raise RuntimeError("TelemetryTracer is not initialized on app.state")
    return cast(TelemetryTracer, tracer)


def get_session_signer(request: Request) -> SessionTokenSigner:
    """Return the SessionTokenSigner attached to app.state."""
    signer = getattr(request.app.state, "session_signer", None)
    if signer is None:
        raise RuntimeError("SessionTokenSigner is not initialized on app.state")
    return cast(SessionTokenSigner, signer)


def get_daily_quota_store(request: Request) -> DailyQuotaStore:
    """Return the DailyQuotaStore attached to app.state."""
    quota_store = getattr(request.app.state, "daily_quota_store", None)
    if quota_store is None:
        raise RuntimeError("DailyQuotaStore is not initialized on app.state")
    return cast(DailyQuotaStore, quota_store)


def get_spend_ledger(request: Request) -> SpendLedger:
    """Return the SpendLedger attached to app.state."""
    spend_ledger = getattr(request.app.state, "spend_ledger", None)
    if spend_ledger is None:
        raise RuntimeError("SpendLedger is not initialized on app.state")
    return cast(SpendLedger, spend_ledger)


def get_request_id(request: Request) -> str:
    """Return the validated request ID bound on request.state or generate a fallback UUID4."""
    request_id = getattr(request.state, "request_id", None)
    if isinstance(request_id, str) and request_id:
        return request_id
    generated = str(uuid.uuid4())
    request.state.request_id = generated
    return generated
