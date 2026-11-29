"""Write the JSON Schemas that Node 3 and the dashboard consume.

    python scripts/export_contracts.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.anomaly_review import AnomalyReviewRequest, AnomalyReviewResponse  # noqa: E402
from app.node3_handoff import AttributedCouncilResponse, AttributedHandoff  # noqa: E402

CONTRACTS_DIR = BASE_DIR / "contracts"


def build_schemas() -> dict[str, dict[str, Any]]:
    models = {
        "unattributed_request": (AnomalyReviewRequest, "validation"),
        "unattributed_response": (AnomalyReviewResponse, "serialization"),
        "attributed_request": (AttributedHandoff, "validation"),
        "attributed_response": (AttributedCouncilResponse, "serialization"),
    }
    return {
        f"{name}.schema.json": model.model_json_schema(mode=mode)
        for name, (model, mode) in models.items()
    }


def main() -> None:
    CONTRACTS_DIR.mkdir(exist_ok=True)
    for filename, schema in build_schemas().items():
        (CONTRACTS_DIR / filename).write_text(
            json.dumps(schema, indent=2) + "\n", encoding="utf-8"
        )
        print(f"wrote contracts/{filename}")


if __name__ == "__main__":
    main()
