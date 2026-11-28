"""Orchestrator triage rules: urgency, data confidence, posture and route.

All rules are deterministic so identical alerts are always routed identically.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings
from app.guardrails import EffectiveBounds
from app.schemas import (
    DataConfidence,
    DriftAlert,
    OperationalPosture,
    RecommendedAction,
    Urgency,
)

# Reported and projected time-to-threshold may differ by this factor.
_TIME_CONSISTENCY_FACTOR = 3.0


@dataclass(frozen=True, slots=True)
class Triage:
    urgency: Urgency
    data_confidence: DataConfidence
    posture: OperationalPosture
    action: RecommendedAction
    reasons: tuple[str, ...]
    data_quality_flags: tuple[str, ...]


def threshold_breached(alert: DriftAlert) -> bool:
    window = alert.window_summary
    return window.latest_backing_pressure_mtorr >= window.critical_threshold_mtorr


def classify_urgency(alert: DriftAlert, settings: Settings) -> tuple[Urgency, str]:
    ttt = alert.time_to_threshold_sec
    velocity = alert.drift_velocity_per_min
    if threshold_breached(alert):
        return "URGENT_IMMINENT", "critical pressure threshold already reached"
    if ttt <= settings.urgent_time_to_threshold_sec:
        return "URGENT_IMMINENT", f"only {ttt} s to threshold"
    if velocity >= settings.urgent_drift_per_min:
        return "URGENT_IMMINENT", f"fast drift of {velocity:g} per minute"
    if ttt <= settings.elevated_time_to_threshold_sec:
        return "ELEVATED_DRIFT", f"{ttt} s to threshold"
    if velocity >= settings.elevated_drift_per_min:
        return "ELEVATED_DRIFT", f"drift of {velocity:g} per minute"
    return "STABLE_WATCH", f"slow drift with {ttt} s to threshold"


def sensor_quality_flags(alert: DriftAlert) -> list[str]:
    """Flag internally contradictory alert data that suggests a degraded sensor."""
    window = alert.window_summary
    velocity = alert.drift_velocity_per_min
    flags: list[str] = []
    if "POSITIVE_DRIFT" in alert.anomaly_signature and velocity <= 0:
        flags.append("NON_POSITIVE_DRIFT_VELOCITY")
    if window.sustained_drift_seconds > window.window_seconds:
        flags.append("DRIFT_DURATION_EXCEEDS_WINDOW")
    if window.latest_backing_pressure_mtorr <= 0:
        flags.append("ZERO_PRESSURE_READING")
    headroom = window.critical_threshold_mtorr - window.latest_backing_pressure_mtorr
    if headroom > 0 and velocity > 0:
        projected = headroom / velocity * 60
        reported = max(alert.time_to_threshold_sec, 1)
        ratio = projected / reported
        if not 1 / _TIME_CONSISTENCY_FACTOR <= ratio <= _TIME_CONSISTENCY_FACTOR:
            flags.append("TIME_TO_THRESHOLD_INCONSISTENT")
    return flags


def assess_alert(
    alert: DriftAlert,
    *,
    used_fallback: bool,
    bounds: EffectiveBounds,
    settings: Settings,
) -> Triage:
    urgency, urgency_reason = classify_urgency(alert, settings)
    flags = sensor_quality_flags(alert)
    low_reasons: list[str] = []

    if alert.confidence < settings.min_alert_confidence:
        low_reasons.append(
            f"alert confidence {alert.confidence:.0%} is below "
            f"{settings.min_alert_confidence:.0%}"
        )
    if used_fallback:
        flags.append("GRAPH_RAG_FALLBACK")
        low_reasons.append("no verified Graph-RAG context")
    if flags and any(flag != "GRAPH_RAG_FALLBACK" for flag in flags):
        low_reasons.append("alert readings are inconsistent")
    if bounds.exceeded:
        flags.append("SUPPLIED_BOUNDS_EXCEED_HARD_LIMITS")
        low_reasons.append(
            f"supplied safety bounds are implausible ({'; '.join(bounds.exceeded)})"
        )
    if not bounds.usable:
        flags.append("NO_PERMISSIBLE_PURGE_FLOW")
        low_reasons.append("supplied purge range does not overlap the hard limits")

    confidence: DataConfidence = "LOW" if low_reasons else "HIGH"
    action: RecommendedAction
    if threshold_breached(alert) or alert.time_to_threshold_sec == 0:
        action = "PREPARE_ABORT"
    elif confidence == "LOW":
        action = "INVESTIGATE"
    else:
        action = "MITIGATE"

    return Triage(
        urgency=urgency,
        data_confidence=confidence,
        posture="LOW_CONFIDENCE_ADVISORY" if confidence == "LOW" else urgency,
        action=action,
        reasons=(urgency_reason, *low_reasons),
        data_quality_flags=tuple(flags),
    )
