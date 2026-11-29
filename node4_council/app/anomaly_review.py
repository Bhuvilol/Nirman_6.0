"""Advisory intake for anomaly observations without equipment attribution.

The advice is derived from the supplied telemetry and peer comparison by fixed
rules. The response never contains actuator parameters.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import Field, field_validator

from app.schemas import NonEmptyStr, WireModel

router = APIRouter()

# Relative change from the preceding window that is worth reporting.
_NOTABLE_CHANGE = 0.20
# A reading this small relative to its counterpart counts as "near zero".
_NEAR_ZERO_RATIO = 0.01
# First matching fragment of a signal name selects the diagnostic check.
_CHECKS = (
    ("ForeLinePressure", "the foreline gauge and pumping path"),
    ("Pressure", "the chamber pressure gauge and pressure-control log"),
    ("RFReflected", "the matching network and reflected-power log"),
    ("RFLoad", "the RF generator output log"),
    ("Flow", "the mass flow controller setpoints against their readings"),
)


class SignalSummary(WireModel):
    before_mean: float
    event_mean: float


class PeerReference(WireModel):
    observed_regime: NonEmptyStr
    reference: NonEmptyStr
    peer_count: int = Field(gt=0)
    at_alert: dict[str, float]
    peer_ranges: dict[str, tuple[float, float]]

    @field_validator("peer_ranges")
    @classmethod
    def _ordered_ranges(
        cls, value: dict[str, tuple[float, float]]
    ) -> dict[str, tuple[float, float]]:
        if any(low > high for low, high in value.values()):
            raise ValueError("each peer range must be [minimum, maximum]")
        return value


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
    findings: list[NonEmptyStr] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _PeerReading:
    value: float
    low: float
    high: float

    @property
    def outside(self) -> bool:
        return not self.low <= self.value <= self.high

    @property
    def identical(self) -> bool:
        return self.low == self.value == self.high


def _number(value: float) -> str:
    return f"{value:.4g}"


def _describe_change(name: str, signal: SignalSummary) -> str | None:
    """Describe a notable change from the preceding window, if there is one."""
    before, event = signal.before_mean, signal.event_mean
    scale = max(abs(before), abs(event))
    if scale == 0:
        return None
    span = f"({_number(before)} to {_number(event)})"
    if abs(before) <= _NEAR_ZERO_RATIO * scale:
        return f"{name} rose from near zero {span}"
    if abs(event) <= _NEAR_ZERO_RATIO * scale:
        return f"{name} dropped to near zero {span}"
    change = (event - before) / abs(before)
    if abs(change) < _NOTABLE_CHANGE:
        return None
    return f"{name} {'rose' if change > 0 else 'fell'} {abs(change):.0%} {span}"


def _peer_readings(peer: PeerReference | None) -> dict[str, _PeerReading]:
    if peer is None:
        return {}
    return {
        name: _PeerReading(peer.at_alert[name], low, high)
        for name, (low, high) in peer.peer_ranges.items()
        if name in peer.at_alert
    }


def _checks_for(names: list[str]) -> str:
    checks: list[str] = []
    for name in names:
        check = next(
            (text for fragment, text in _CHECKS if fragment in name),
            f"the {name} sensor and its log",
        )
        if check not in checks:
            checks.append(check)
    return "; ".join(checks)


def build_review(event: AnomalyReviewRequest) -> AnomalyReviewResponse:
    peer = event.peer_reference
    readings = _peer_readings(peer)
    changes = {
        name: text
        for name, signal in event.signals.items()
        if (text := _describe_change(name, signal))
    }
    outside = [name for name, reading in readings.items() if reading.outside]
    unmatched = [name for name in changes if name not in readings]
    matching = [name for name in changes if name in readings and name not in outside]
    identical = [name for name in matching if readings[name].identical]

    findings: list[str] = []
    for name in outside:
        reading = readings[name]
        side = "below" if reading.value < reading.low else "above"
        findings.append(
            f"{name} read {_number(reading.value)} at the alert, {side} the peer range "
            f"{_number(reading.low)} to {_number(reading.high)}."
        )
    for name, text in changes.items():
        if name in outside:
            note = "also outside the peer range at the alert"
        elif name in readings:
            note = "peers read similarly at the alert, so this may be a recipe transition"
        else:
            note = "no peer reading to compare"
        findings.append(f"{text}; {note}.")

    steps: list[str] = []
    if peer is None:
        steps.append("No peer comparison is available.")
    if outside:
        steps.append(
            f"Start with {', '.join(outside)}, outside the peer range at the alert: "
            f"check {_checks_for(outside)}."
        )
    elif changes:
        steps.append(
            f"First confirm the recipe phase at the alert, because {', '.join(changes)} "
            "changed from the preceding window."
        )
    else:
        steps.append(
            "No signal changed notably or left the peer range: verify the sensor data "
            "and the anomaly threshold."
        )
    if unmatched:
        steps.append(
            f"{'Then check' if outside else 'Check'} {', '.join(unmatched)} (changed, "
            f"no peer reading): {_checks_for(unmatched)}."
        )
    if identical:
        values = ", ".join(f"{n} = {_number(readings[n].value)}" for n in identical)
        steps.append(
            f"Every peer reports the same value ({values}); check whether that is a "
            "sensor limit or default value."
        )
    steps.append(
        "Compare with the same recipe phase on a known-good wafer, verify subsystem "
        "attribution with tool diagnostics, and consult the applicable OEM limits "
        "before considering any adjustment."
    )

    summary = None
    if peer:
        outside_text = (
            "Outside the peer range: " + ", ".join(outside) + "."
            if outside
            else "All compared signals are within the observed peer ranges."
        )
        summary = (
            f"{peer.observed_regime}. Compared with {peer.peer_count} peers. "
            f"{outside_text} {peer.reference}."
        )

    return AnomalyReviewResponse(
        event_id=event.event_id,
        evidence_ref=event.evidence_ref,
        peer_summary=summary,
        graph_trace=event.graph_trace,
        findings=findings,
        diagnostic_next_step=" ".join(steps),
    )


@router.post("/api/v1/review-anomaly", response_model=AnomalyReviewResponse)
async def review_anomaly(
    event: AnomalyReviewRequest, request: Request, response: Response, force: bool = False
) -> AnomalyReviewResponse:
    """Return a diagnostic advisory. Repeats within the window reuse the result."""
    result, status = await request.app.state.orchestrator.handle_review(
        event, build_review, force=force
    )
    response.headers["X-Council-Status"] = status
    return result
