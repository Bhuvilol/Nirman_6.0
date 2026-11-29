"""Node 3 handoff for attributed events: a drift alert paired with its evidence.

The supplied context replaces Graph-RAG retrieval. Everything else is the normal
council: orchestrator guard, audit log, safety gate, WebSocket broadcast and
mandatory human approval.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ConfigDict, model_validator

from app.progress import for_alert
from app.config import get_settings
from app.graph_rag import SAFE_FALLBACK_MARKER
from app.schemas import (
    CopilotRecommendation,
    DriftAlert,
    EvidenceLink,
    EvidenceSource,
    GraphRagContext,
    NonEmptyStr,
    WireModel,
)

router = APIRouter()


class Attribution(WireModel):
    """Node 3's statement that the equipment attribution was verified."""

    model_config = ConfigDict(extra="forbid")

    verified: Literal[True]
    method: NonEmptyStr
    verified_by: NonEmptyStr


class AttributedHandoff(WireModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    event_id: NonEmptyStr
    status: Literal["attributed"]
    evidence_ref: NonEmptyStr
    evidence_source: EvidenceSource
    attribution: Attribution
    drift_alert: DriftAlert
    graph_rag_context: GraphRagContext

    @model_validator(mode="after")
    def _evidence_belongs_to_the_alert(self) -> AttributedHandoff:
        alert, context = self.drift_alert, self.graph_rag_context
        mismatched = [
            name
            for name in ("chamber_id", "suspected_subsystem", "anomaly_signature")
            if getattr(alert, name) != getattr(context, name)
        ]
        if mismatched:
            raise ValueError(
                f"graph_rag_context does not match drift_alert on {', '.join(mismatched)}"
            )
        if SAFE_FALLBACK_MARKER in context.graph_trace:
            raise ValueError("fallback context is not verified evidence")
        absent = [
            value
            for value in (alert.chamber_id, alert.suspected_subsystem)
            if value not in context.graph_trace
        ]
        if absent:
            raise ValueError(f"graph_trace must include {', '.join(absent)}")
        return self


class AttributedCouncilResponse(WireModel):
    schema_version: Literal[1] = 1
    event_id: NonEmptyStr
    disposition: Literal["council_review"] = "council_review"
    evidence_ref: NonEmptyStr
    evidence_source: EvidenceSource
    graph_trace: list[NonEmptyStr]
    requires_human_approval: Literal[True] = True
    recommendation: CopilotRecommendation


@router.post("/api/v1/attributed-alert", response_model=AttributedCouncilResponse)
async def attributed_alert(
    handoff: AttributedHandoff, request: Request, response: Response, force: bool = False
) -> AttributedCouncilResponse:
    """Run the council on evidence supplied by Node 3."""
    if handoff.evidence_source == "demo_fixture" and not get_settings().allow_demo_evidence:
        raise HTTPException(
            status_code=422,
            detail="demo_fixture evidence is disabled; set ALLOW_DEMO_EVIDENCE=true "
            "for demonstrations only",
        )
    outcome = await request.app.state.orchestrator.handle(
        handoff.drift_alert,
        force=force,
        rag_context=handoff.graph_rag_context,
        evidence=EvidenceLink(
            event_id=handoff.event_id,
            evidence_ref=handoff.evidence_ref,
            evidence_source=handoff.evidence_source,
            verified_by=handoff.attribution.verified_by,
        ),
    )
    response.headers["X-Council-Status"] = outcome.status
    response.headers["X-Council-Active-Alert-Id"] = quote(outcome.active_alert_id, safe=":")
    return AttributedCouncilResponse(
        event_id=handoff.event_id,
        evidence_ref=handoff.evidence_ref,
        evidence_source=handoff.evidence_source,
        graph_trace=handoff.graph_rag_context.graph_trace,
        recommendation=outcome.recommendation,
    )


@router.get("/api/v1/attributed-alert/{event_id}/progress")
def attributed_progress(event_id: str) -> dict:
    return {"event_id": event_id, "events": for_alert(event_id)}
