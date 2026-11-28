from __future__ import annotations

import asyncio
import dataclasses
import time

import pytest

import app.llm
from app.council_graph import execute_council
from app.graph_rag import retrieve_graph_rag

AGENTS = ("yield_agent_node", "throughput_agent_node")
GOOD = "Contamination risk is real, so a corrective purge should be reviewed."


def _ollama(settings, **changes):
    return dataclasses.replace(settings, llm_provider="ollama", **changes)


def test_agents_run_in_parallel(monkeypatch, settings, alert, context) -> None:
    async def slow(*_args) -> str:
        await asyncio.sleep(0.5)
        return GOOD

    monkeypatch.setattr(app.llm, "invoke_ollama", slow)
    started = time.perf_counter()
    run = asyncio.run(execute_council(alert, rag_context=context, settings=_ollama(settings)))
    assert time.perf_counter() - started < 0.9  # Sequential would need 1.0 s.
    trace = run.recommendation.trace_metadata
    assert [trace.nodes[name].mode for name in AGENTS] == ["llm", "llm"]
    assert trace.total_ms == pytest.approx(trace.rag_ms + trace.council_ms, abs=0.05)


@pytest.mark.parametrize("failure", ["raises", "empty", "invented_number"])
def test_bad_llm_output_falls_back(monkeypatch, settings, alert, context, failure) -> None:
    async def bad(*_args) -> str:
        if failure == "raises":
            raise TimeoutError
        return "" if failure == "empty" else "Open the valve by 42 percent immediately."

    monkeypatch.setattr(app.llm, "invoke_ollama", bad)
    run = asyncio.run(execute_council(alert, rag_context=context, settings=_ollama(settings)))
    nodes = run.recommendation.trace_metadata.nodes
    assert [nodes[name].mode for name in AGENTS] == ["fallback", "fallback"]
    assert run.recommendation.execution_parameters.purge_flow_sccm == 220


def test_urgent_alert_skips_the_llm(monkeypatch, settings, alert, context) -> None:
    async def forbidden(*_args) -> str:
        raise AssertionError("LLM must not be called")

    monkeypatch.setattr(app.llm, "invoke_ollama", forbidden)
    urgent = alert.model_copy(update={"time_to_threshold_sec": 100})
    run = asyncio.run(execute_council(urgent, rag_context=context, settings=_ollama(settings)))
    nodes = run.recommendation.trace_metadata.nodes
    assert [nodes[name].mode for name in AGENTS] == ["deterministic", "deterministic"]


def test_unreachable_neo4j_falls_back(settings, alert) -> None:
    offline = dataclasses.replace(
        settings, use_mock_graph_rag=False, neo4j_uri="bolt://127.0.0.1:1"
    )
    run = asyncio.run(execute_council(alert, settings=offline))
    assert run.recommendation.trace_metadata.rag_source == "safe_fallback"
    assert run.recommendation.operational_assessment.recommended_action == "INVESTIGATE"


@pytest.mark.parametrize("with_values", [True, False])
def test_neo4j_record_mapping(monkeypatch, settings, alert, with_values) -> None:
    row = {
        "historical_root_cause": "cause",
        "prior_resolution_summary": "summary",
        "max_valve_adjustment_pct": -5.0,
        "purge_flow_min_sccm": 180,
        "purge_flow_max_sccm": 250,
        "max_purge_duration_sec": 120,
        "graph_trace": ["a", "b"],
        "prior_valve_adjustment_pct": -2.0 if with_values else None,
        "prior_purge_flow_sccm": 200,
        "prior_purge_duration_sec": 60,
    }

    class Record:
        def data(self):
            return row

    class Driver:
        async def execute_query(self, *_args, **_kwargs):
            return type("Result", (), {"records": [Record()]})()

    monkeypatch.setattr("app.graph_rag._get_driver", lambda _settings: Driver())
    live = dataclasses.replace(settings, use_mock_graph_rag=False)
    result = asyncio.run(retrieve_graph_rag(alert, live))
    assert result.source == "neo4j"
    assert (result.context.prior_resolution_parameters is not None) is with_values
