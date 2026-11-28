"""Deterministic safety gate: parameter proposal, effective limits and clamping."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Final

from app.config import Settings
from app.schemas import (
    ClampedField,
    ExecutionParameters,
    GraphRagContext,
    LimitSource,
    OemSafetyBounds,
    ParameterName,
    ProposedParameters,
)

_NUMBER = r"\d+(?:\.\d+)?"
_FLOW = re.compile(rf"({_NUMBER})\s*sccm\b", re.IGNORECASE)
_FLOW_RANGE = re.compile(rf"{_NUMBER}\s*(?:-|to)\s*{_NUMBER}\s*sccm\b", re.IGNORECASE)
_DURATION = re.compile(
    rf"\bfor\s+({_NUMBER})\s*(seconds?|secs?|s|minutes?|mins?)\b", re.IGNORECASE
)
_VALVE_PATTERNS = (
    # "-3.5% throttle valve trim"
    re.compile(
        rf"(?<![\w.])([+-]?{_NUMBER})\s*%\s+(?:throttle[\s-]+)?(?:valve[\s-]+)?"
        r"(?:trim|adjustment|offset)\b",
        re.IGNORECASE,
    ),
    # "trimmed the throttle valve by -3.5%", "trim of -3.5%"
    re.compile(
        r"\b(?:valve|trim(?:med)?)\b(?:\s+(?:the\s+)?(?:throttle\s+)?valve)?"
        r"(?:\s+(?:trim|adjustment|offset))?\s*(?:by|of|to|at|:)\s*"
        rf"([+-]?{_NUMBER})\s*%",
        re.IGNORECASE,
    ),
)
# Any of these means the summary may describe an attempt that did not work, so
# none of its numbers can be trusted.
_FAILURE_MARKERS = re.compile(
    r"\b(?:fail(?:ed|s|ure)?|unsuccessful(?:ly)?|ineffective|insufficient|aborted|"
    r"did\s+not|didn't|does\s+not|not\s+(?:restore|resolve|recommend|effective|use|work)\w*|"
    r"no\s+(?:effect|improvement)|worsen\w*|rejected|reverted|rolled\s+back|never|avoid)\b",
    re.IGNORECASE,
)

NO_ACTUATION: Final = ExecutionParameters(
    target_valve_adjustment_pct=0.0, purge_flow_sccm=0.0, purge_duration_sec=0
)


@dataclass(frozen=True, slots=True)
class Proposal:
    parameters: ProposedParameters
    source: str  # "structured", "summary" or "defaults"
    defaulted: tuple[str, ...] = ()
    ambiguity: str | None = None


@dataclass(frozen=True, slots=True)
class EffectiveBounds:
    """Intersection of the supplied limits and Node 4's own hard limits."""

    valve_limit_pct: float
    flow_low_sccm: float
    flow_high_sccm: float
    max_duration_sec: int
    valve_source: LimitSource
    flow_low_source: LimitSource
    flow_high_source: LimitSource
    duration_source: LimitSource
    exceeded: tuple[str, ...]
    usable: bool

    @property
    def valve_range(self) -> tuple[float, float]:
        low, high = sorted((0.0, self.valve_limit_pct))
        return low, high

    def describe(self) -> str:
        low, high = self.valve_range
        flow = (
            f"purge flow [{self.flow_low_sccm:g}, {self.flow_high_sccm:g}] sccm"
            if self.usable
            else "no permissible purge flow"
        )
        return (
            f"valve trim [{low:g}, {high:g}]%, {flow}, purge duration <= "
            f"{self.max_duration_sec} s"
        )


def resolve_effective_bounds(
    supplied: OemSafetyBounds, settings: Settings, supplied_source: LimitSource
) -> EffectiveBounds:
    """Never allow upstream data to widen Node 4's hard limits."""
    exceeded: list[str] = []

    valve = supplied.max_valve_adjustment_pct
    valve_source = supplied_source
    if abs(valve) > settings.hard_max_valve_adjustment_pct:
        exceeded.append(
            f"valve limit {valve:g}% exceeds {settings.hard_max_valve_adjustment_pct:g}%"
        )
        valve = math.copysign(settings.hard_max_valve_adjustment_pct, valve)
        valve_source = "NODE4_HARD_LIMIT"

    low, high = supplied.purge_flow_range_sccm
    low_source = high_source = supplied_source
    if low < settings.hard_purge_flow_min_sccm:
        exceeded.append(
            f"purge flow minimum {low:g} is below {settings.hard_purge_flow_min_sccm:g} sccm"
        )
        low, low_source = settings.hard_purge_flow_min_sccm, "NODE4_HARD_LIMIT"
    if high > settings.hard_purge_flow_max_sccm:
        exceeded.append(
            f"purge flow maximum {high:g} exceeds {settings.hard_purge_flow_max_sccm:g} sccm"
        )
        high, high_source = settings.hard_purge_flow_max_sccm, "NODE4_HARD_LIMIT"

    duration = supplied.max_purge_duration_sec
    duration_source = supplied_source
    if duration > settings.hard_max_purge_duration_sec:
        exceeded.append(
            f"purge duration limit {duration} exceeds "
            f"{settings.hard_max_purge_duration_sec} s"
        )
        duration, duration_source = settings.hard_max_purge_duration_sec, "NODE4_HARD_LIMIT"

    return EffectiveBounds(
        valve_limit_pct=valve,
        flow_low_sccm=low,
        flow_high_sccm=high,
        max_duration_sec=duration,
        valve_source=valve_source,
        flow_low_source=low_source,
        flow_high_source=high_source,
        duration_source=duration_source,
        exceeded=tuple(exceeded),
        usable=low <= high,
    )


def _single(values: set[float]) -> float | None:
    """Return the value only when the summary states exactly one."""
    return next(iter(values)) if len(values) == 1 else None


def _parse_summary(
    summary: str, bounds: OemSafetyBounds
) -> tuple[dict[str, float | None], str | None]:
    text = summary.replace("−", "-").replace("–", "-").replace("’", "'")
    empty: dict[str, float | None] = {"valve": None, "flow": None, "duration": None}
    if _FAILURE_MARKERS.search(text):
        return empty, "the prior resolution mentions a failed or negated attempt"

    valves: set[float] = set()
    for pattern in _VALVE_PATTERNS:
        for match in pattern.finditer(text):
            raw = match.group(1)
            value = float(raw)
            # An unsigned magnitude takes the direction permitted by the OEM.
            if raw[0] not in "+-":
                value = math.copysign(value, bounds.max_valve_adjustment_pct)
            valves.add(value)
    flows = {float(match.group(1)) for match in _FLOW.finditer(text)}
    durations = {
        float(match.group(1)) * (60 if match.group(2).lower().startswith("m") else 1)
        for match in _DURATION.finditer(text)
    }
    flow_is_range = _FLOW_RANGE.search(text) is not None

    conflicting = [
        name
        for name, conflict in (
            ("valve trim", len(valves) > 1),
            ("purge flow", len(flows) > 1 or flow_is_range),
            ("purge duration", len(durations) > 1),
        )
        if conflict
    ]
    parsed = {
        "valve": _single(valves),
        "flow": None if flow_is_range else _single(flows),
        "duration": _single(durations),
    }
    ambiguity = (
        f"the prior resolution states conflicting values for {', '.join(conflicting)}"
        if conflicting
        else None
    )
    return parsed, ambiguity


def propose_parameters(context: GraphRagContext) -> Proposal:
    """Derive an initial proposal from the prior resolution.

    Values that are missing or ambiguous default to conservative points inside the
    supplied envelope.
    """
    if context.prior_resolution_parameters is not None:
        return Proposal(context.prior_resolution_parameters, source="structured")

    bounds = context.oem_safety_bounds
    parsed, ambiguity = _parse_summary(context.prior_resolution_summary, bounds)
    low, high = bounds.purge_flow_range_sccm
    defaulted: list[str] = []

    valve = parsed["valve"]
    if valve is None:
        valve = round(bounds.max_valve_adjustment_pct * 0.5, 2)
        defaulted.append("valve trim")
    flow = parsed["flow"]
    if flow is None:
        flow = round((low + high) / 2, 1)
        defaulted.append("purge flow")
    duration = parsed["duration"]
    if duration is None:
        duration = bounds.max_purge_duration_sec * 2 // 3
        defaulted.append("purge duration")

    return Proposal(
        ProposedParameters(
            target_valve_adjustment_pct=valve,
            purge_flow_sccm=flow,
            purge_duration_sec=round(duration),
        ),
        source="defaults" if len(defaulted) == 3 else "summary",
        defaulted=tuple(defaulted),
        ambiguity=ambiguity,
    )


def clamp_to_bounds(
    proposal: ProposedParameters, bounds: EffectiveBounds
) -> tuple[ExecutionParameters, list[ClampedField]]:
    """Force a proposal inside ``bounds`` and record every correction.

    When no purge flow is permissible the result is ``NO_ACTUATION``.
    """
    clamped: list[ClampedField] = []

    def clamp(
        name: ParameterName,
        value: float,
        low: float,
        high: float,
        low_source: LimitSource,
        high_source: LimitSource,
    ) -> float:
        result = min(max(value, low), high)
        if result != value:
            below = value < low
            source = low_source if below else high_source
            clamped.append(
                ClampedField(
                    field=name,
                    proposed=value,
                    clamped_to=result,
                    limit_source=source,
                    reason=(
                        f"{name} {value:g} is {'below' if below else 'above'} the "
                        f"{source} limit {result:g}"
                    ),
                )
            )
        return result

    if not bounds.usable:
        return NO_ACTUATION.model_copy(), clamped

    valve_low, valve_high = bounds.valve_range
    valve = clamp(
        "target_valve_adjustment_pct",
        proposal.target_valve_adjustment_pct,
        valve_low,
        valve_high,
        bounds.valve_source,
        bounds.valve_source,
    )
    flow = clamp(
        "purge_flow_sccm",
        proposal.purge_flow_sccm,
        bounds.flow_low_sccm,
        bounds.flow_high_sccm,
        bounds.flow_low_source,
        bounds.flow_high_source,
    )
    duration = clamp(
        "purge_duration_sec",
        proposal.purge_duration_sec,
        0,
        bounds.max_duration_sec,
        bounds.duration_source,
        bounds.duration_source,
    )
    approved = ExecutionParameters(
        target_valve_adjustment_pct=valve,
        purge_flow_sccm=flow,
        purge_duration_sec=int(duration),
    )
    return approved, clamped
