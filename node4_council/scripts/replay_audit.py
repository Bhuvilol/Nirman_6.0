"""Replay recorded alerts and show whether today's rules decide differently.

Each run reuses the stored alert and Graph-RAG context, so only code, settings or
model changes can alter the result.

    python scripts/replay_audit.py                  # replay everything
    python scripts/replay_audit.py --last 5
    python scripts/replay_audit.py --alert-id ALT-20261121-001 --llm --show-text
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.audit import read_audit_log  # noqa: E402
from app.config import Settings, get_settings  # noqa: E402
from app.council_graph import execute_council  # noqa: E402
from app.schemas import (  # noqa: E402
    CopilotRecommendation,
    DriftAlert,
    GraphRagContext,
)


def _decision(recommendation: CopilotRecommendation) -> dict[str, Any]:
    assessment = recommendation.operational_assessment
    return {
        "posture": assessment.operational_posture if assessment else None,
        "action": assessment.recommended_action if assessment else None,
        **recommendation.execution_parameters.model_dump(),
    }


async def replay(records: list[dict[str, Any]], settings: Settings, show_text: bool) -> int:
    changed = 0
    for record in records:
        alert = DriftAlert.model_validate(record["alert"])
        context = GraphRagContext.model_validate(record["rag_context"])
        before = _decision(CopilotRecommendation.model_validate(record["recommendation"]))
        run = await execute_council(alert, rag_context=context, settings=settings)
        after = _decision(run.recommendation)
        differences = {k: (before[k], after[k]) for k in after if before[k] != after[k]}
        changed += bool(differences)
        print(
            f"{'CHANGED' if differences else 'same   '}  {record['timestamp']}  "
            f"{alert.alert_id}  {after['action']}"
        )
        for name, (old, new) in differences.items():
            print(f"          {name}: {old} -> {new}")
        if show_text:
            new_text = run.recommendation.agent_consensus.model_dump()
            for agent, old_text in record["agent_consensus"].items():
                print(f"          {agent}\n            then: {old_text}")
                print(f"            now:  {new_text[agent]}")
    print(f"\n{len(records)} replayed, {changed} with a different decision")
    return 1 if changed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay the council audit log.")
    parser.add_argument("--log", type=Path, help="audit file (default: AUDIT_LOG_PATH)")
    parser.add_argument("--alert-id", help="replay only this alert")
    parser.add_argument("--last", type=int, help="replay only the newest N runs")
    parser.add_argument("--llm", action="store_true", help="use local Ollama")
    parser.add_argument("--show-text", action="store_true", help="compare agent text")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)

    settings = dataclasses.replace(
        get_settings(), llm_provider="ollama" if arguments.llm else "mock"
    )
    path = arguments.log or settings.audit_log_path
    if not path.exists():
        print(f"No audit log at {path}", file=sys.stderr)
        return 2
    records = [r for r in read_audit_log(path) if r.get("event") == "COUNCIL_RUN"]
    if arguments.alert_id:
        records = [r for r in records if r["alert"]["alert_id"] == arguments.alert_id]
    if arguments.last is not None:
        records = records[-arguments.last :] if arguments.last > 0 else []
    if not records:
        print("No matching council runs in the audit log", file=sys.stderr)
        return 2
    return asyncio.run(replay(records, settings, arguments.show_text))


if __name__ == "__main__":
    sys.exit(main())
