"""LangGraph multi-agent council.

Workflow::

    fetch_rag -> orchestrator -> (yield || throughput) -> safety -> synthesizer

The LLM (when enabled) only writes narrative assessments for the Yield and
Throughput agents. Routing, actuator parameters, safety clamping and the final
mitigation are deterministic, so model output can never change a setpoint.
"""

from __future__ import annotations

import functools
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any, Required, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.progress import record
from app.config import Settings, get_settings
from app.graph_rag import SAFE_FALLBACK_MARKER, retrieve_graph_rag
from app.guardrails import (
    NO_ACTUATION,
    EffectiveBounds,
    Proposal,
    clamp_to_bounds,
    propose_parameters,
    resolve_effective_bounds,
)
from app.llm import narrate
from app.schemas import (
    AgentConsensus,
    ClampedField,
    CopilotRecommendation,
    DriftAlert,
    EvidenceLink,
    ExecutionParameters,
    GraphRagContext,
    NodeTrace,
    OperationalAssessment,
    ProposedParameters,
    RagSource,
    RecommendedAction,
    TraceMetadata,
    TradeOffOption,
    Urgency,
)
from app.triage import Triage, assess_alert

_SCRAP_RISK: dict[Urgency, str] = {
    "URGENT_IMMINENT": "CRITICAL",
    "ELEVATED_DRIFT": "HIGH",
    "STABLE_WATCH": "MODERATE",
}
_VERDICTS: dict[RecommendedAction, str] = {
    "MITIGATE": "PROCEED to operator review",
    "INVESTIGATE": "INVESTIGATE, no actuator change",
    "PREPARE_ABORT": "PREPARE ABORT, no in-situ actuator change",
}


def _merge_traces(
    left: dict[str, NodeTrace], right: dict[str, NodeTrace]
) -> dict[str, NodeTrace]:
    """Reducer that lets parallel nodes record their traces independently."""
    return {**left, **right}


class CouncilState(TypedDict, total=False):
    """Shared state passed between council nodes."""

    alert: Required[DriftAlert]
    settings: Required[Settings]
    evidence: EvidenceLink
    rag_context: GraphRagContext
    rag_source: RagSource
    bounds: EffectiveBounds
    triage: Triage
    yield_assessment: str
    throughput_assessment: str
    safety_assessment: str
    proposal: Proposal
    proposed_params: ProposedParameters
    approved_params: ExecutionParameters
    clamped_fields: list[ClampedField]
    final_action: RecommendedAction
    action_reason: str
    recommendation: CopilotRecommendation
    node_trace: Annotated[dict[str, NodeTrace], _merge_traces]


@dataclass(frozen=True, slots=True)
class CouncilRun:
    recommendation: CopilotRecommendation
    state: CouncilState


Node = Callable[[CouncilState], Awaitable[dict[str, Any]]]




ASSESSMENT_FIELDS = {
    "yield_agent_node": "yield_assessment",
    "throughput_agent_node": "throughput_assessment",
    "safety_agent_node": "safety_assessment",
}


def traced(node: Node) -> Node:
    """Time a node and record whether LLM, fallback or fixed logic produced it."""

    @functools.wraps(node)
    async def wrapper(state: CouncilState) -> dict[str, Any]:
        started = time.perf_counter()
        evidence = state.get("evidence")
        if evidence:
            record(evidence.event_id, node.__name__, "started")
        try:
            update = await node(state)
        except Exception:
            if evidence:
                record(evidence.event_id, node.__name__, "failed")
            raise
        mode, detail = update.pop("trace", ("deterministic", None))
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        if evidence:
            field = ASSESSMENT_FIELDS.get(node.__name__)
            recommendation = update.get("recommendation")
            conclusion = (update.get(field) if field else
                          recommendation.recommended_mitigation if recommendation else detail)
            record(evidence.event_id, node.__name__, "completed",
                   duration_ms=elapsed_ms, mode=mode, conclusion=conclusion)
        update["node_trace"] = {
            node.__name__: NodeTrace(mode=mode, duration_ms=elapsed_ms, detail=detail)
        }
        return update

    return wrapper


def _describe(params: ProposedParameters) -> str:
    return (
        f"valve trim {params.target_valve_adjustment_pct:g}%, N2 purge "
        f"{params.purge_flow_sccm:g} sccm for {params.purge_duration_sec} s"
    )


def _llm_skip_reason(triage: Triage) -> str | None:
    if triage.urgency == "URGENT_IMMINENT":
        return "orchestrator skipped the LLM to save time on an urgent alert"
    return None


# --- Graph nodes --------------------------------------------------------------


async def fetch_rag_node(state: CouncilState) -> dict[str, Any]:
    provided = state.get("rag_context")
    if provided is not None:
        return {"rag_source": "provided", "trace": ("deterministic", "context supplied")}
    result = await retrieve_graph_rag(state["alert"], state["settings"])
    mode = "fallback" if result.source == "safe_fallback" else "deterministic"
    return {
        "rag_context": result.context,
        "rag_source": result.source,
        "trace": (mode, result.fallback_reason or result.source),
    }


async def orchestrator_node(state: CouncilState) -> dict[str, Any]:
    context, settings = state["rag_context"], state["settings"]
    used_fallback = SAFE_FALLBACK_MARKER in context.graph_trace
    bounds = resolve_effective_bounds(
        context.oem_safety_bounds, settings, "SAFE_FALLBACK" if used_fallback else "OEM"
    )
    triage = assess_alert(
        state["alert"], used_fallback=used_fallback, bounds=bounds, settings=settings
    )
    return {
        "bounds": bounds,
        "triage": triage,
        "trace": ("deterministic", f"{triage.posture} / {triage.action}"),
    }


async def yield_agent_node(state: CouncilState) -> dict[str, Any]:
    alert, context, triage = state["alert"], state["rag_context"], state["triage"]
    window = alert.window_summary
    headroom = window.critical_threshold_mtorr - window.latest_backing_pressure_mtorr
    position = (
        f"{headroom:.1f} mTorr below the {window.critical_threshold_mtorr:g} mTorr limit"
        if headroom > 0
        else f"at or above the {window.critical_threshold_mtorr:g} mTorr limit"
    )
    facts = (
        f"Backing pressure is {window.latest_backing_pressure_mtorr:g} mTorr, {position}, "
        f"drifting at {alert.drift_velocity_per_min:g} mTorr/min with "
        f"{alert.time_to_threshold_sec} s to threshold (detection confidence "
        f"{alert.confidence:.0%}). Crossing it puts in-process wafers at risk of "
        f"contamination and batch scrap. Root cause: {context.historical_root_cause}"
    )
    if triage.data_confidence == "LOW":
        facts += " Data confidence is LOW, so treat this assessment as advisory."
    narrative = await narrate(
        agent="yield",
        role="Yield Agent",
        focus="Assess wafer quality, contamination and batch-scrap risk.",
        facts=facts,
        settings=state["settings"],
        skip_reason=_llm_skip_reason(triage),
    )
    return {
        "yield_assessment": (
            f"{_SCRAP_RISK[triage.urgency]} scrap risk. {narrative.text or facts}"
        ),
        "trace": (narrative.mode, narrative.detail),
    }


async def throughput_agent_node(state: CouncilState) -> dict[str, Any]:
    alert, context, triage = state["alert"], state["rag_context"], state["triage"]
    proposal = propose_parameters(context)
    params = proposal.parameters
    timing = (
        "fits inside"
        if params.purge_duration_sec < alert.time_to_threshold_sec
        else "does not fit inside"
    )
    reasoning = (
        "Prefer an in-situ correction over a full chamber abort to protect uptime. "
        f"Prior resolution: {context.prior_resolution_summary} The "
        f"{params.purge_duration_sec} s purge {timing} the "
        f"{alert.time_to_threshold_sec} s time-to-threshold window."
    )
    narrative = await narrate(
        agent="throughput",
        role="Throughput Agent",
        focus="Argue how to protect tool uptime and avoid a full chamber abort.",
        facts=f"{reasoning} Proposed: {_describe(params)}.",
        settings=state["settings"],
        skip_reason=_llm_skip_reason(triage),
    )
    assessment = (
        f"{narrative.text or reasoning} Proposed for safety review: {_describe(params)}."
    )
    if proposal.ambiguity:
        assessment += f" Caution: {proposal.ambiguity}."
    if proposal.defaulted:
        assessment += f" Conservative defaults used for: {', '.join(proposal.defaulted)}."
    return {
        "throughput_assessment": assessment,
        "proposal": proposal,
        "proposed_params": params,
        "trace": (narrative.mode, narrative.detail),
    }


async def safety_agent_node(state: CouncilState) -> dict[str, Any]:
    alert, context = state["alert"], state["rag_context"]
    triage, bounds = state["triage"], state["bounds"]
    bounded, clamped = clamp_to_bounds(state["proposed_params"], bounds)

    action = triage.action
    purge_sec = (
        bounded.purge_duration_sec
        if bounds.usable
        else state["proposed_params"].purge_duration_sec
    )
    if action == "PREPARE_ABORT":
        reason = "the critical pressure threshold is reached or no time remains"
    elif purge_sec >= alert.time_to_threshold_sec:
        action = "PREPARE_ABORT"
        reason = (
            f"the {purge_sec} s purge cannot finish within the "
            f"{alert.time_to_threshold_sec} s window"
        )
    elif action == "MITIGATE" and purge_sec == 0:
        action = "INVESTIGATE"
        reason = "the limits permit no purge"
    elif action == "INVESTIGATE":
        reason = "; ".join(triage.reasons[1:])
    else:
        reason = (
            f"the {purge_sec} s purge fits the {alert.time_to_threshold_sec} s window "
            "and data confidence is HIGH"
        )

    approved = bounded if action == "MITIGATE" else NO_ACTUATION.model_copy()
    source = (
        "conservative fallback"
        if SAFE_FALLBACK_MARKER in context.graph_trace
        else "OEM"
    )
    if bounds.exceeded:
        source += " (tightened by Node 4 hard limits)"
    check = (
        f"Clamped: {'; '.join(item.reason for item in clamped)}."
        if clamped
        else (
            f"All proposed values are within the {source} limits."
            if bounds.usable
            else "No proposed value can be validated."
        )
    )
    outcome = (
        f"Approved for operator review: {_describe(approved)}."
        if action == "MITIGATE"
        else f"Withheld proposal: {_describe(state['proposed_params'])}."
    )
    assessment = (
        f"Verdict: {_VERDICTS[action]} because {reason}. {check} Envelope "
        f"({source}): {bounds.describe()}. {outcome} Human approval is mandatory "
        "before any execution."
    )
    return {
        "safety_assessment": assessment,
        "approved_params": approved,
        "clamped_fields": clamped,
        "final_action": action,
        "action_reason": reason,
    }


def _trade_off(state: CouncilState) -> list[TradeOffOption]:
    """Explain why each option was or was not chosen, using only known facts."""
    alert, triage = state["alert"], state["triage"]
    action, reason = state["final_action"], state["action_reason"]
    limit = f"{alert.window_summary.critical_threshold_mtorr:g} mTorr"
    ttt = alert.time_to_threshold_sec
    no_cost = "No downtime or scrap cost data is available to quantify the trade-off."

    if action == "MITIGATE":
        margin = ttt - state["approved_params"].purge_duration_sec
        mitigation = (
            f"Selected because {reason}, leaving {margin} s of margin while keeping "
            "the batch in the chamber."
        )
        abort = (
            f"Not selected now: an abort interrupts the in-process batch while {margin} s "
            f"of margin remains. Reconsider at once if pressure keeps rising toward "
            f"{limit}. {no_cost}"
        )
        investigate = "Not selected: waiting uses the window without correcting the drift."
    elif action == "PREPARE_ABORT":
        mitigation = f"Rejected because {reason}."
        abort = f"Selected because {reason}. The operator decides whether to abort. {no_cost}"
        if triage.data_confidence == "LOW":
            abort += " Data confidence is LOW, so verify the reading before aborting."
        investigate = "Not selected alone: there is no safe time margin to wait."
    else:
        mitigation = f"Withheld because {reason}."
        abort = (
            f"Not selected: {ttt} s remain and the data is not reliable enough to "
            f"justify interrupting the batch. {no_cost}"
        )
        investigate = (
            f"Selected because {reason}. Verify the readings and root cause, then "
            "re-run the council."
        )

    return [
        TradeOffOption(
            option="IN_SITU_MITIGATION", selected=action == "MITIGATE", rationale=mitigation
        ),
        TradeOffOption(
            option="IMMEDIATE_CHAMBER_ABORT",
            selected=action == "PREPARE_ABORT",
            rationale=abort,
        ),
        TradeOffOption(
            option="INVESTIGATE_ONLY",
            selected=action == "INVESTIGATE",
            rationale=investigate,
        ),
    ]


def _mitigation_text(state: CouncilState, params: ExecutionParameters) -> str:
    alert, triage = state["alert"], state["triage"]
    action, reason = state["final_action"], state["action_reason"]
    target = f"{alert.chamber_id} / {alert.suspected_subsystem}"
    limit = f"{alert.window_summary.critical_threshold_mtorr:g} mTorr"

    if action == "MITIGATE":
        text = (
            f"Pending human operator approval: on {target}, apply a "
            f"{params.target_valve_adjustment_pct:g}% throttle valve trim with a dynamic "
            f"N2 purge at {params.purge_flow_sccm:g} sccm for "
            f"{params.purge_duration_sec} s, and monitor backing pressure against the "
            f"{limit} limit. Escalate to a controlled chamber abort if pressure keeps "
            "rising."
        )
    elif action == "PREPARE_ABORT":
        text = (
            f"No in-situ actuator change recommended on {target} because {reason}. "
            "Operator: prepare a controlled chamber abort now."
        )
        if triage.data_confidence == "LOW":
            text += " Data confidence is LOW: verify the pressure reading first."
    else:
        text = (
            f"Advisory only, no actuator change recommended on {target} because "
            f"{reason}. Verify the sensor readings and root cause, monitor backing "
            f"pressure against the {limit} limit, and re-run the council."
        )
    if SAFE_FALLBACK_MARKER in state["rag_context"].graph_trace:
        text = (
            "CAUTION: Graph-RAG context unavailable, conservative fallback limits in "
            f"use; verify the root cause manually. {text}"
        )
    return text


async def synthesizer_node(state: CouncilState) -> dict[str, Any]:
    alert, context, triage = state["alert"], state["rag_context"], state["triage"]
    action = state["final_action"]
    # Final gate: re-derive the output so it is bounded however state was produced.
    if action == "MITIGATE":
        params, _ = clamp_to_bounds(state["approved_params"], state["bounds"])
    else:
        params = NO_ACTUATION.model_copy()

    evidence = state.get("evidence")
    mitigation = _mitigation_text(state, params)
    if evidence is not None and evidence.evidence_source == "demo_fixture":
        mitigation = (
            "DEMO FIXTURE: simulated incident and OEM limits, not for equipment use. "
            f"{mitigation}"
        )

    recommendation = CopilotRecommendation(
        evidence=evidence,
        alert_id=alert.alert_id,
        chamber_id=alert.chamber_id,
        fault_location=alert.suspected_subsystem,
        root_cause=context.historical_root_cause,
        time_to_threshold_sec=alert.time_to_threshold_sec,
        agent_consensus=AgentConsensus(
            yield_agent=state["yield_assessment"],
            throughput_agent=state["throughput_assessment"],
            safety_agent=state["safety_assessment"],
        ),
        graph_trace=list(context.graph_trace),
        recommended_mitigation=mitigation,
        execution_parameters=params,
        operational_assessment=OperationalAssessment(
            operational_posture=triage.posture,
            urgency=triage.urgency,
            data_confidence=triage.data_confidence,
            recommended_action=action,
            reasons=list(triage.reasons),
            data_quality_flags=[
                *triage.data_quality_flags,
                *(["AMBIGUOUS_PRIOR_RESOLUTION"] if state["proposal"].ambiguity else []),
            ],
        ),
        clamped_fields=state["clamped_fields"],
        trade_off=_trade_off(state),
    )
    return {"recommendation": recommendation}


# --- Workflow -----------------------------------------------------------------


def build_council_graph() -> CompiledStateGraph:
    """Compile the council workflow with parallel Yield and Throughput agents."""
    graph = StateGraph(CouncilState)
    for node in (
        fetch_rag_node,
        orchestrator_node,
        yield_agent_node,
        throughput_agent_node,
        safety_agent_node,
        synthesizer_node,
    ):
        graph.add_node(node.__name__, traced(node))

    parallel = ["yield_agent_node", "throughput_agent_node"]
    graph.add_edge(START, "fetch_rag_node")
    graph.add_edge("fetch_rag_node", "orchestrator_node")
    for name in parallel:
        graph.add_edge("orchestrator_node", name)
    graph.add_edge(parallel, "safety_agent_node")  # Waits for both agents.
    graph.add_edge("safety_agent_node", "synthesizer_node")
    graph.add_edge("synthesizer_node", END)
    return graph.compile()


@lru_cache(maxsize=1)
def get_council_graph() -> CompiledStateGraph:
    return build_council_graph()


async def execute_council(
    alert: DriftAlert,
    *,
    rag_context: GraphRagContext | None = None,
    settings: Settings | None = None,
    evidence: EvidenceLink | None = None,
) -> CouncilRun:
    """Run the council and attach timing and trace metadata.

    Pass ``rag_context`` to use supplied or stored context instead of retrieving it,
    and ``evidence`` to link the result to a Node 3 handoff.
    """
    initial: CouncilState = {"alert": alert, "settings": settings or get_settings()}
    if rag_context is not None:
        initial["rag_context"] = rag_context
    if evidence is not None:
        initial["evidence"] = evidence
    started = time.perf_counter()
    state: CouncilState = await get_council_graph().ainvoke(initial)
    total_ms = round((time.perf_counter() - started) * 1000, 2)
    nodes = state["node_trace"]
    rag_ms = min(nodes["fetch_rag_node"].duration_ms, total_ms)
    recommendation = state["recommendation"].model_copy(
        update={
            "trace_metadata": TraceMetadata(
                run_id=uuid.uuid4().hex,
                rag_source=state["rag_source"],
                rag_ms=rag_ms,
                council_ms=round(total_ms - rag_ms, 2),
                total_ms=total_ms,
                nodes=nodes,
            )
        }
    )
    return CouncilRun(recommendation, state)


async def run_council(alert: DriftAlert) -> CopilotRecommendation:
    """Run the full council for one drift alert."""
    return (await execute_council(alert)).recommendation
