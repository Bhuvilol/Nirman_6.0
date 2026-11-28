"""Advisory intake for anomaly observations without equipment attribution."""
from typing import Literal

from fastapi import APIRouter
from pydantic import Field

from app.schemas import NonEmptyStr, WireModel

router = APIRouter()


class SignalSummary(WireModel):
    before_mean: float
    event_mean: float


class PeerReference(WireModel):
    observed_regime: NonEmptyStr
    reference: NonEmptyStr
    peer_count: int = Field(gt=0)
    at_alert: dict[str, float]
    peer_ranges: dict[str, tuple[float, float]]


class AnomalyReviewRequest(WireModel):
    event_id: NonEmptyStr
    wafer_id: NonEmptyStr
    status: Literal["manual_review"]
    evidence_ref: NonEmptyStr
    signals: dict[str, SignalSummary] = Field(min_length=1)
    peer_reference: PeerReference | None = None
    graph_trace: list[NonEmptyStr] = Field(default_factory=list)


class AnomalyReviewResponse(WireModel):
    event_id: NonEmptyStr
    disposition: Literal["manual_review"] = "manual_review"
    evidence_ref: NonEmptyStr
    diagnostic_next_step: NonEmptyStr
    requires_human_approval: Literal[True] = True
    peer_summary: NonEmptyStr | None = None
    graph_trace: list[NonEmptyStr] = Field(default_factory=list)


@router.post("/api/v1/review-anomaly", response_model=AnomalyReviewResponse)
def review_anomaly(event: AnomalyReviewRequest) -> AnomalyReviewResponse:
    peer = event.peer_reference
    summary = None
    if peer:
        outside = [
            name for name, (low, high) in peer.peer_ranges.items()
            if name in peer.at_alert and not low <= peer.at_alert[name] <= high
        ]
        comparison = (
            "Outside the peer range: " + ", ".join(outside) + "."
            if outside else "All compared signals are within the observed peer ranges."
        )
        summary = f"{peer.observed_regime}. Compared with {peer.peer_count} peers. {comparison} {peer.reference}."
    return AnomalyReviewResponse(
        event_id=event.event_id,
        evidence_ref=event.evidence_ref,
        peer_summary=summary,
        graph_trace=event.graph_trace,
        diagnostic_next_step=(
            "Confirm the recipe phase at the alert, then compare chamber and foreline "
            "pressure and RF feedback against the same phase on a known-good wafer. "
            "Use tool diagnostics to verify subsystem attribution and consult the "
            "applicable OEM limits before considering any adjustment."
        ),
    )
