"""Orchestrator agent: admits alerts, guards duplicates, runs and records the council.

It is rule based. Urgency, confidence and routing live in ``app.triage``; this
module decides *whether* the council runs and whether its result is published.
State is held in memory, so it applies to a single server process and is cleared
on restart.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from app.audit import AuditLog
from app.config import Settings
from app.council_graph import CouncilRun, execute_council
from app.schemas import (
    CopilotRecommendation,
    DriftAlert,
    EvidenceLink,
    GraphRagContext,
    WireModel,
)
from app.triage import classify_urgency, sensor_quality_flags, threshold_breached

logger = logging.getLogger(__name__)

CouncilStatus = Literal[
    "new", "forced", "escalated", "duplicate", "suppressed", "superseded"
]
_URGENCY_RANK = {"STABLE_WATCH": 0, "ELEVATED_DRIFT": 1, "URGENT_IMMINENT": 2}
_WORSENING_RATIO = 0.25
# A result built on fallback data should not block a retry for long.
_FALLBACK_WINDOW_SEC = 10

ConditionKey = tuple[str, str, str]
Publisher = Callable[[CopilotRecommendation], Awaitable[None]]
Runner = Callable[..., Awaitable[CouncilRun]]
ReviewRequest = TypeVar("ReviewRequest", bound=WireModel)
ReviewResult = TypeVar("ReviewResult", bound=WireModel)


@dataclass(frozen=True, slots=True)
class CouncilOutcome:
    recommendation: CopilotRecommendation
    status: CouncilStatus
    active_alert_id: str


@dataclass(eq=False, slots=True)
class _Entry:
    alert: DriftAlert
    created: float
    expires: float = math.inf  # Never expires while the council is running.
    task: asyncio.Task[tuple[CopilotRecommendation, bool]] | None = None
    # Set when the caller supplied the evidence instead of asking for retrieval.
    context: GraphRagContext | None = None
    evidence: EvidenceLink | None = None

    def lacks(self, context: GraphRagContext | None, evidence: EvidenceLink | None) -> bool:
        """True when a request supplies evidence this result was not built from."""
        return context is not None and (context, evidence) != (self.context, self.evidence)


@dataclass(frozen=True, slots=True)
class _Review:
    request: WireModel
    result: Any
    expires: float


class CouncilOrchestrator:
    def __init__(
        self,
        settings: Settings,
        publish: Publisher,
        audit: AuditLog | None = None,
        *,
        runner: Runner = execute_council,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._publish = publish
        self._audit = audit
        self._runner = runner
        self._clock = clock
        self._active: dict[ConditionKey, _Entry] = {}
        self._by_alert_id: dict[str, _Entry] = {}
        self._reviews: dict[str, _Review] = {}

    def reset(self) -> None:
        """Forget all remembered alerts and reviews."""
        self._active.clear()
        self._by_alert_id.clear()
        self._reviews.clear()

    async def handle_review(
        self,
        request: ReviewRequest,
        build: Callable[[ReviewRequest], ReviewResult],
        *,
        force: bool = False,
    ) -> tuple[ReviewResult, CouncilStatus]:
        """Guard and record a diagnostic review that involves no council run."""
        now, window = self._clock(), self._settings.duplicate_window_sec
        for key in [k for k, review in self._reviews.items() if review.expires <= now]:
            del self._reviews[key]
        event_id: str = getattr(request, "event_id")
        cached = self._reviews.get(event_id)
        if not force and window > 0 and cached and cached.request == request:
            if self._audit:
                await self._audit.write("ANOMALY_REVIEW_DEDUPLICATED", {"event_id": event_id})
            return cached.result, "duplicate"

        status: CouncilStatus = "forced" if force else "new"
        result = build(request)
        # Stored before the next await, so concurrent repeats see it.
        self._reviews[event_id] = _Review(request, result, now + window)
        if self._audit:
            await self._audit.write(
                "ANOMALY_REVIEW",
                {
                    "status": status,
                    "request": request.model_dump(mode="json"),
                    "response": result.model_dump(mode="json"),
                },
            )
        return result, status

    def escalation_reason(self, active: _Entry, alert: DriftAlert) -> str | None:
        """Return why ``alert`` must be re-evaluated despite an active result."""
        previous, settings = active.alert, self._settings
        if threshold_breached(alert) and not threshold_breached(previous):
            return "critical threshold reached"
        new_rank = _URGENCY_RANK[classify_urgency(alert, settings)[0]]
        if new_rank > _URGENCY_RANK[classify_urgency(previous, settings)[0]]:
            return "urgency tier increased"
        floor = settings.min_alert_confidence
        if (alert.confidence < floor) != (previous.confidence < floor):
            return "confidence tier changed"
        if set(sensor_quality_flags(alert)) != set(sensor_quality_flags(previous)):
            return "sensor quality changed"
        velocity = previous.drift_velocity_per_min
        if velocity > 0 and alert.drift_velocity_per_min >= velocity * (1 + _WORSENING_RATIO):
            return "drift accelerated"
        remaining = max(previous.time_to_threshold_sec - (self._clock() - active.created), 0)
        if alert.time_to_threshold_sec < remaining * (1 - _WORSENING_RATIO):
            return "time to threshold shortened"
        return None

    def _prune(self) -> None:
        now = self._clock()
        for table in (self._active, self._by_alert_id):
            for key in [key for key, entry in table.items() if entry.expires <= now]:
                del table[key]

    async def handle(
        self,
        alert: DriftAlert,
        *,
        force: bool = False,
        rag_context: GraphRagContext | None = None,
        evidence: EvidenceLink | None = None,
    ) -> CouncilOutcome:
        """Process one alert. ``force`` bypasses the duplicate guard.

        ``rag_context`` replaces retrieval. New evidence is always re-evaluated, so
        a result is never reused for evidence it was not built from.
        """
        self._prune()
        key = (alert.chamber_id, alert.suspected_subsystem, alert.anomaly_signature)
        status: CouncilStatus = "forced" if force else "new"

        while not force and self._settings.duplicate_window_sec > 0:
            same = self._by_alert_id.get(alert.alert_id)
            if same and same.alert == alert and not same.lacks(rag_context, evidence):
                return await self._reuse(alert, same, "duplicate")
            active = self._active.get(key)
            if active is None:
                break
            reason = (
                "new evidence supplied"
                if active.lacks(rag_context, evidence)
                else self.escalation_reason(active, alert)
            )
            if reason is None:
                assert active.task is not None
                result, _ = await asyncio.shield(active.task)
                if self._active.get(key) not in (active, None):
                    continue  # A newer run took over while waiting: compare with it.
                purge = result.execution_parameters.purge_duration_sec
                if not alert.time_to_threshold_sec <= purge < active.alert.time_to_threshold_sec:
                    return await self._reuse(alert, active, "suppressed")
                reason = "the active purge no longer fits the window"
            logger.info("Re-evaluating %s: %s", alert.alert_id, reason)
            status = "escalated"
            break

        # No await between the checks above and registration, so rapid-fire
        # requests cannot both start a run.
        entry = _Entry(
            alert=alert, created=self._clock(), context=rag_context, evidence=evidence
        )
        self._active[key] = entry
        self._by_alert_id[alert.alert_id] = entry
        entry.task = asyncio.create_task(self._run(entry, key, status))
        # Shielded: one caller going away must not cancel a shared run.
        recommendation, published = await asyncio.shield(entry.task)
        return CouncilOutcome(
            recommendation, status if published else "superseded", alert.alert_id
        )

    async def _reuse(
        self, alert: DriftAlert, entry: _Entry, status: CouncilStatus
    ) -> CouncilOutcome:
        assert entry.task is not None  # Set before any other coroutine can run.
        logger.info("Alert %s %s; reusing %s", alert.alert_id, status, entry.alert.alert_id)
        recommendation, _ = await asyncio.shield(entry.task)
        if self._audit:
            await self._audit.write(
                "ALERT_DEDUPLICATED",
                {
                    "status": status,
                    "active_alert_id": entry.alert.alert_id,
                    "alert": alert.model_dump(mode="json"),
                },
            )
        return CouncilOutcome(recommendation, status, entry.alert.alert_id)

    async def _run(
        self, entry: _Entry, key: ConditionKey, status: CouncilStatus
    ) -> tuple[CopilotRecommendation, bool]:
        try:
            supplied: dict[str, Any] = {}
            if entry.context is not None:
                supplied["rag_context"] = entry.context
            if entry.evidence is not None:
                supplied["evidence"] = entry.evidence
            run = await self._runner(entry.alert, settings=self._settings, **supplied)
        except BaseException:
            # Forget failed runs so the alert can be retried immediately.
            if self._active.get(key) is entry:
                del self._active[key]
            if self._by_alert_id.get(entry.alert.alert_id) is entry:
                del self._by_alert_id[entry.alert.alert_id]
            raise

        recommendation = run.recommendation
        # A newer, escalated run owns this condition: do not publish stale advice.
        current = self._active.get(key) in (entry, None)
        window = self._settings.duplicate_window_sec
        if run.state["rag_source"] == "safe_fallback":
            window = min(window, _FALLBACK_WINDOW_SEC)
        entry.expires = self._clock() + window
        if current:
            await self._publish(recommendation)
        else:
            logger.info("Result for %s superseded; not published", entry.alert.alert_id)
        if self._audit:
            await self._audit.write("COUNCIL_RUN", self._audit_payload(run, status, current))
        return recommendation, current

    def _audit_payload(
        self, run: CouncilRun, status: CouncilStatus, published: bool
    ) -> dict[str, object]:
        state, recommendation = run.state, run.recommendation
        return {
            "status": status,
            "published": published,
            "llm_provider": self._settings.llm_provider,
            "llm_model": self._settings.ollama_model,
            "alert": state["alert"].model_dump(mode="json"),
            "rag_source": state["rag_source"],
            "evidence": (
                recommendation.evidence.model_dump(mode="json")
                if recommendation.evidence
                else None
            ),
            "rag_context": state["rag_context"].model_dump(mode="json"),
            "agent_consensus": recommendation.agent_consensus.model_dump(mode="json"),
            "parameter_diff": {
                "proposed": state["proposed_params"].model_dump(mode="json"),
                "proposal_source": state["proposal"].source,
                "clamped_fields": [
                    item.model_dump(mode="json") for item in state["clamped_fields"]
                ],
                "recommended": recommendation.execution_parameters.model_dump(mode="json"),
            },
            "recommendation": recommendation.model_dump(mode="json"),
        }

    async def close(self) -> None:
        """Wait for in-flight runs during shutdown."""
        tasks = [e.task for e in self._by_alert_id.values() if e.task and not e.task.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
