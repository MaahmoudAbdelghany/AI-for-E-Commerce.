"""Zero-overhead NoOpTracer implementing TelemetryTracer without network or log side effects."""

from commerce_ai.domain.models import FeedbackRecord, SearchTraceRecord, TurnTraceRecord


class NoOpTracer:
    """Default TelemetryTracer used offline or when Langfuse credentials are unconfigured."""

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        """Ignore chat turn trace without side effects."""
        return None

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        """Ignore direct search trace without side effects."""
        return None

    async def record_feedback(self, record: FeedbackRecord) -> None:
        """Ignore feedback score without side effects."""
        return None

    async def aclose(self) -> None:
        """No-op shutdown hook matching TelemetryTracer lifecycle."""
        return None
