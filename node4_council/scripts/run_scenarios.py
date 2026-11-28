"""Run every local scenario against the council, without a server.

Usage, from the ``node4_council`` directory::

    python scripts/run_scenarios.py            # offline and deterministic
    python scripts/run_scenarios.py --llm      # narratives from local Ollama
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.config import Settings, load_settings  # noqa: E402
from app.council_graph import CouncilRun, execute_council  # noqa: E402
from app.graph_rag import build_safe_fallback_context  # noqa: E402
from app.schemas import DriftAlert, GraphRagContext  # noqa: E402

SCENARIO_DIR = BASE_DIR / "scenarios"
# Blank values make expectations use the built-in defaults, whatever .env says.
_PINNED = (
    "URGENT_TIME_TO_THRESHOLD_SEC",
    "ELEVATED_TIME_TO_THRESHOLD_SEC",
    "URGENT_DRIFT_PER_MIN",
    "ELEVATED_DRIFT_PER_MIN",
    "MIN_ALERT_CONFIDENCE",
    "HARD_MAX_VALVE_ADJUSTMENT_PCT",
    "HARD_PURGE_FLOW_MIN_SCCM",
    "HARD_PURGE_FLOW_MAX_SCCM",
    "HARD_MAX_PURGE_DURATION_SEC",
)


def scenario_settings(use_llm: bool = False) -> Settings:
    saved = {name: os.environ.get(name) for name in (*_PINNED, "LLM_PROVIDER")}
    os.environ.update(dict.fromkeys(_PINNED, ""))
    os.environ["LLM_PROVIDER"] = "ollama" if use_llm else "mock"
    try:
        return load_settings()
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def scenario_paths() -> list[Path]:
    return sorted(SCENARIO_DIR.glob("*.json"))


async def run_scenario(path: Path, settings: Settings) -> tuple[list[str], CouncilRun]:
    """Run one scenario and return the list of unmet expectations."""
    scenario: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    alert = DriftAlert.model_validate(scenario["alert"])
    raw_context = scenario["rag_context"]
    context = (
        build_safe_fallback_context(alert)
        if raw_context is None
        else GraphRagContext.model_validate(raw_context)
    )
    run = await execute_council(alert, rag_context=context, settings=settings)
    result, expected = run.recommendation, scenario["expect"]
    assessment = result.operational_assessment
    assert assessment is not None

    failures: list[str] = []

    def compare(label: str, actual: object, wanted: object) -> None:
        if actual != wanted:
            failures.append(f"{label}: expected {wanted}, got {actual}")

    compare("posture", assessment.operational_posture, expected["operational_posture"])
    compare("action", assessment.recommended_action, expected["recommended_action"])
    params = result.execution_parameters.model_dump()
    for name, wanted in expected["execution_parameters"].items():
        compare(name, params[name], wanted)
    compare("approval", params["requires_human_approval"], True)
    compare(
        "clamped_fields",
        [item.field for item in result.clamped_fields],
        expected["clamped_fields"],
    )
    missing = set(expected["data_quality_flags"]) - set(assessment.data_quality_flags)
    compare("missing flags", sorted(missing), [])
    return failures, run


async def main_async(use_llm: bool) -> int:
    settings = scenario_settings(use_llm)
    failed = 0
    paths = scenario_paths()
    for path in paths:
        failures, run = await run_scenario(path, settings)
        result = run.recommendation
        assert result.operational_assessment and result.trace_metadata
        modes = ",".join(
            result.trace_metadata.nodes[name].mode
            for name in ("yield_agent_node", "throughput_agent_node")
        )
        print(
            f"{'FAIL' if failures else 'PASS'}  {path.stem:<31}"
            f"{result.operational_assessment.recommended_action:<15}"
            f"{result.trace_metadata.total_ms:>9.1f} ms  agents={modes}"
        )
        for failure in failures:
            print(f"        {failure}")
        failed += bool(failures)
    print(f"\n{len(paths) - failed}/{len(paths)} scenarios passed")
    return 1 if failed or not paths else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--llm", action="store_true", help="use local Ollama")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    return asyncio.run(main_async(arguments.llm))


if __name__ == "__main__":
    sys.exit(main())
