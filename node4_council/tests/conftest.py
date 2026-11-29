"""Shared test setup. Environment values here override any local ``.env``."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "scripts"))

os.environ.update(
    {
        "USE_MOCK_GRAPH_RAG": "true",
        "LLM_PROVIDER": "mock",
        "DUPLICATE_WINDOW_SEC": "60",
        "AUDIT_LOG_ENABLED": "true",
        "ALLOW_DEMO_EVIDENCE": "false",
        "AUDIT_LOG_PATH": str(Path(tempfile.mkdtemp()) / "audit.jsonl"),
    }
)

import pytest  # noqa: E402

from app.config import Settings  # noqa: E402
from app.schemas import DriftAlert, GraphRagContext  # noqa: E402
from run_scenarios import scenario_settings  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_orchestrator():
    """The app's orchestrator is shared, so clear what earlier tests left behind."""
    from app.main import orchestrator

    orchestrator.reset()
    yield


@pytest.fixture
def settings() -> Settings:
    return scenario_settings()


@pytest.fixture
def alert() -> DriftAlert:
    return DriftAlert.model_validate_json(
        (BASE_DIR / "mocks" / "sample_drift_alert.json").read_text()
    )


@pytest.fixture
def context() -> GraphRagContext:
    return GraphRagContext.model_validate_json(
        (BASE_DIR / "mocks" / "sample_graph_rag.json").read_text()
    )
