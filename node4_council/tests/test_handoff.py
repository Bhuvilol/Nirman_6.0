"""Both Node 3 paths. The seeded incident and OEM limits are test fixtures only."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.council_graph
import app.node3_handoff
from app.audit import read_audit_log
from app.config import get_settings
from app.main import app as service
from app.main import orchestrator
from export_contracts import build_schemas

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"
REVIEW_URL = "/api/v1/review-anomaly"
COUNCIL_URL = "/api/v1/attributed-alert"
WAFER_REQUESTS = [
    json.loads(line)
    for line in (CONTRACTS / "examples" / "unattributed_requests.jsonl").read_text().splitlines()
    if line.strip()
]
ACTUATOR_KEYS = {
    "execution_parameters",
    "target_valve_adjustment_pct",
    "purge_flow_sccm",
    "purge_duration_sec",
}


@pytest.fixture
def handoff() -> dict:
    return json.loads((CONTRACTS / "examples" / "attributed_request.demo.json").read_text())


@pytest.fixture
def demo_allowed(monkeypatch):
    allowed = dataclasses.replace(get_settings(), allow_demo_evidence=True)
    monkeypatch.setattr(app.node3_handoff, "get_settings", lambda: allowed)

    async def no_retrieval(*_args, **_kwargs):
        raise AssertionError("supplied evidence must replace Graph-RAG retrieval")

    monkeypatch.setattr(app.council_graph, "retrieve_graph_rag", no_retrieval)


def _keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return set()


def _events(name: str) -> list[dict]:
    path = orchestrator._audit.path
    return [r for r in read_audit_log(path) if r["event"] == name] if path.exists() else []


# --- Path 1: unattributed ------------------------------------------------------


@pytest.mark.parametrize("payload", WAFER_REQUESTS, ids=["early", "late"])
def test_wafer_08_stays_manual_review(payload) -> None:
    with TestClient(service) as client:
        response = client.post(REVIEW_URL, json=payload)
    result = response.json()
    assert response.status_code == 200
    assert result["disposition"] == "manual_review"
    for key in ("event_id", "evidence_ref", "graph_trace"):
        assert result[key] == payload[key]
    assert result["requires_human_approval"] is True
    assert _keys(result) & ACTUATOR_KEYS == set()
    assert result["findings"]


def test_advice_follows_the_telemetry_and_peers() -> None:
    with TestClient(service) as client:
        early, late = (client.post(REVIEW_URL, json=p).json() for p in WAFER_REQUESTS)
    assert early["diagnostic_next_step"] != late["diagnostic_next_step"]
    assert early["diagnostic_next_step"].startswith("Start with ForeLinePressure")
    assert "SourceRFReflectedPower = 1000" in early["diagnostic_next_step"]
    assert any("SourceRFReflectedPower rose from near zero" in f for f in early["findings"])
    assert late["diagnostic_next_step"].startswith("First confirm the recipe phase")
    assert any("Gas5Flow dropped to near zero" in f for f in late["findings"])


def test_review_without_peers() -> None:
    payload = {**WAFER_REQUESTS[0], "peer_reference": None}
    with TestClient(service) as client:
        result = client.post(REVIEW_URL, json=payload).json()
    assert result["peer_summary"] is None
    assert result["diagnostic_next_step"].startswith("No peer comparison is available.")


def test_duplicate_review_is_reused_and_audited() -> None:
    before = len(_events("ANOMALY_REVIEW"))
    with TestClient(service) as client:
        first = client.post(REVIEW_URL, json=WAFER_REQUESTS[0])
        again = client.post(REVIEW_URL, json=WAFER_REQUESTS[0])
    assert first.headers["X-Council-Status"] == "new"
    assert again.headers["X-Council-Status"] == "duplicate"
    assert again.json() == first.json()
    assert len(_events("ANOMALY_REVIEW")) == before + 1


# --- Path 2: attributed --------------------------------------------------------


def test_council_runs_on_supplied_evidence(handoff, demo_allowed) -> None:
    before = len(_events("COUNCIL_RUN"))
    with TestClient(service) as client, client.websocket_connect("/ws/recommendations") as ws:
        first = client.post(COUNCIL_URL, json=handoff)
        assert first.status_code == 200, first.text
        broadcast = ws.receive_json()
        again = client.post(COUNCIL_URL, json=handoff)

    result, recommendation = first.json(), first.json()["recommendation"]
    assert first.headers["X-Council-Status"] == "new"
    for key in ("event_id", "evidence_ref"):
        assert result[key] == recommendation["evidence"][key] == handoff[key]
    context = handoff["graph_rag_context"]
    assert result["graph_trace"] == recommendation["graph_trace"] == context["graph_trace"]
    assert recommendation["root_cause"] == context["historical_root_cause"]
    assert recommendation["trace_metadata"]["rag_source"] == "provided"
    assert set(recommendation["agent_consensus"]) == {
        "yield_agent", "throughput_agent", "safety_agent"
    }
    assert recommendation["execution_parameters"] == {
        "target_valve_adjustment_pct": -3.5,
        "purge_flow_sccm": 220.0,
        "purge_duration_sec": 90,
        "requires_human_approval": True,
    }
    assert recommendation["recommended_mitigation"].startswith("DEMO FIXTURE")
    assert broadcast == recommendation

    assert again.headers["X-Council-Status"] == "duplicate"
    assert again.json() == result
    runs = _events("COUNCIL_RUN")
    assert len(runs) == before + 1
    assert runs[-1]["evidence"]["evidence_ref"] == handoff["evidence_ref"]


def test_safety_gate_applies_to_supplied_limits(handoff, demo_allowed) -> None:
    handoff["graph_rag_context"]["oem_safety_bounds"]["purge_flow_range_sccm"] = [180, 200]
    with TestClient(service) as client:
        recommendation = client.post(COUNCIL_URL, json=handoff).json()["recommendation"]
    assert recommendation["execution_parameters"]["purge_flow_sccm"] == 200
    assert recommendation["clamped_fields"][0]["field"] == "purge_flow_sccm"


def test_new_evidence_is_never_answered_from_cache(handoff, demo_allowed) -> None:
    updated = copy.deepcopy(handoff)
    updated["evidence_ref"] += "-v2"
    updated["graph_rag_context"]["oem_safety_bounds"]["max_valve_adjustment_pct"] = -2.0
    with TestClient(service) as client:
        client.post(COUNCIL_URL, json=handoff)
        response = client.post(COUNCIL_URL, json=updated)
    assert response.headers["X-Council-Status"] == "escalated"
    recommendation = response.json()["recommendation"]
    assert recommendation["evidence"]["evidence_ref"] == updated["evidence_ref"]
    assert recommendation["execution_parameters"]["target_valve_adjustment_pct"] == -2.0


def test_concurrent_handoffs_run_once(handoff, demo_allowed) -> None:
    from app.node3_handoff import AttributedHandoff
    from app.schemas import EvidenceLink

    model = AttributedHandoff.model_validate(handoff)
    link = EvidenceLink(
        event_id=model.event_id,
        evidence_ref=model.evidence_ref,
        evidence_source=model.evidence_source,
        verified_by=model.attribution.verified_by,
    )

    async def scenario():
        return await asyncio.gather(
            *(
                orchestrator.handle(
                    model.drift_alert, rag_context=model.graph_rag_context, evidence=link
                )
                for _ in range(4)
            )
        )

    statuses = [outcome.status for outcome in asyncio.run(scenario())]
    assert statuses == ["new", "duplicate", "duplicate", "duplicate"]


def test_demo_fixtures_are_rejected_by_default(handoff) -> None:
    with TestClient(service) as client:
        response = client.post(COUNCIL_URL, json=handoff)
    assert response.status_code == 422
    assert "ALLOW_DEMO_EVIDENCE" in response.json()["detail"]


def _wrong_chamber(body):
    body["graph_rag_context"]["chamber_id"] = "Etch_Chamber_09"


def _fallback(body):
    body["graph_rag_context"]["graph_trace"].append("SAFE_FALLBACK_POLICY")


def _unverified(body):
    body["attribution"]["verified"] = False


def _untraced(body):
    body["graph_rag_context"]["graph_trace"] = ["Incident_Log_2025_09"]


def _smuggled_setpoint(body):
    body["execution_parameters"] = {"purge_flow_sccm": 999}


@pytest.mark.parametrize(
    "corrupt", [_wrong_chamber, _fallback, _unverified, _untraced, _smuggled_setpoint]
)
def test_invalid_handoffs_are_rejected(handoff, demo_allowed, corrupt) -> None:
    corrupt(handoff)
    with TestClient(service) as client:
        assert client.post(COUNCIL_URL, json=handoff).status_code == 422


def test_unattributed_event_cannot_enter_the_council(demo_allowed) -> None:
    with TestClient(service) as client:
        assert client.post(COUNCIL_URL, json=WAFER_REQUESTS[0]).status_code == 422


def test_published_schemas_match_the_code() -> None:
    for filename, schema in build_schemas().items():
        assert json.loads((CONTRACTS / filename).read_text()) == schema, filename
