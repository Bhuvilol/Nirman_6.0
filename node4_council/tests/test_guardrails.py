from __future__ import annotations

import random

import pytest

from app.guardrails import clamp_to_bounds, propose_parameters, resolve_effective_bounds
from app.llm import rejection_reason
from app.schemas import OemSafetyBounds, ProposedParameters

NAMES = ("target_valve_adjustment_pct", "purge_flow_sccm", "purge_duration_sec")


def _values(context, summary: str) -> tuple:
    proposal = propose_parameters(
        context.model_copy(update={"prior_resolution_summary": summary})
    )
    return tuple(getattr(proposal.parameters, name) for name in NAMES)


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (
            "Dynamic N2 purge at 220 sccm for 90s paired with a -3.5% throttle valve "
            "trim restored pressure without aborting batch.",
            (-3.5, 220, 90),
        ),
        ("Trimmed the throttle valve by −4% and purged at 200 sccm for 1 min.", (-4, 200, 60)),
        ("Applied a 3% valve trim; yield held at 99%.", (-3, 215, 80)),
        # Failed or negated attempts: every value falls back to a default.
        ("190 sccm for 30s failed; 220 sccm for 90s succeeded.", (-2.5, 215, 80)),
        ("A -4% valve trim did not restore pressure.", (-2.5, 215, 80)),
        # Conflicting values default only the conflicting field.
        ("Purged 190 sccm then 220 sccm for 90s.", (-2.5, 215, 90)),
        ("Purged at 180-250 sccm for 90s.", (-2.5, 215, 90)),
    ],
)
def test_prior_resolution_parsing(context, summary, expected) -> None:
    assert _values(context, summary) == expected


def test_structured_values_take_priority(context) -> None:
    structured = ProposedParameters(
        target_valve_adjustment_pct=-1, purge_flow_sccm=200, purge_duration_sec=45
    )
    proposal = propose_parameters(
        context.model_copy(update={"prior_resolution_parameters": structured})
    )
    assert proposal.parameters == structured and proposal.source == "structured"


def test_clamping_never_leaves_supplied_or_hard_limits(settings) -> None:
    random.seed(4)
    for _ in range(5000):
        low = random.uniform(0, 500)
        supplied = OemSafetyBounds(
            max_valve_adjustment_pct=random.uniform(-50, 50),
            purge_flow_range_sccm=(low, low + random.uniform(0, 300)),
            max_purge_duration_sec=random.randint(0, 900),
        )
        proposal = ProposedParameters(
            target_valve_adjustment_pct=random.uniform(-200, 200),
            purge_flow_sccm=random.uniform(-500, 2000),
            purge_duration_sec=random.randint(-100, 5000),
        )
        bounds = resolve_effective_bounds(supplied, settings, "OEM")
        approved, clamped = clamp_to_bounds(proposal, bounds)
        assert approved.requires_human_approval is True
        if not bounds.usable:
            assert approved.purge_flow_sccm == 0 and approved.purge_duration_sec == 0
            continue
        valve_low, valve_high = bounds.valve_range
        assert valve_low <= approved.target_valve_adjustment_pct <= valve_high
        assert abs(approved.target_valve_adjustment_pct) <= settings.hard_max_valve_adjustment_pct
        assert settings.hard_purge_flow_min_sccm <= approved.purge_flow_sccm
        assert approved.purge_flow_sccm <= settings.hard_purge_flow_max_sccm
        assert 0 <= approved.purge_duration_sec <= settings.hard_max_purge_duration_sec
        changed = {n for n in NAMES if getattr(approved, n) != getattr(proposal, n)}
        assert {item.field for item in clamped} == changed


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("Pressure is 42.8 mTorr with 222 s left, so the N2 purge matters.", True),
        ("", False),
        ('{"risk": "high", "reason": "pressure"}', False),
        ("Pressure will reach the limit in 3.7 minutes, so act now.", False),
    ],
)
def test_narrative_validation(text, ok) -> None:
    facts = "Backing pressure is 42.8 mTorr with 222 s to threshold."
    assert (rejection_reason(text, facts) is None) is ok
