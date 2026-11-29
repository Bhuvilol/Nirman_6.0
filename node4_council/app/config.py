"""Environment-driven configuration for Node 4."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
MOCKS_DIR = BASE_DIR / "mocks"

LLMProvider = Literal["mock", "ollama"]

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable runtime settings."""

    node4_host: str
    node4_port: int
    cors_allow_origins: tuple[str, ...]
    log_level: str
    use_mock_graph_rag: bool
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: str
    neo4j_database: str
    node3_query_timeout_ms: int
    llm_provider: LLMProvider
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_ms: int
    ollama_warmup: bool
    urgent_time_to_threshold_sec: int
    elevated_time_to_threshold_sec: int
    urgent_drift_per_min: float
    elevated_drift_per_min: float
    min_alert_confidence: float
    hard_max_valve_adjustment_pct: float
    hard_purge_flow_min_sccm: float
    hard_purge_flow_max_sccm: float
    hard_max_purge_duration_sec: int
    duplicate_window_sec: int
    audit_log_enabled: bool
    audit_log_path: Path
    allow_demo_evidence: bool


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name, "").strip()
    return value or default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE_VALUES:
        return True
    if raw in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


def _env_positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero, got {value}")
    return value


def _env_non_negative_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return float(default)
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite number >= 0, got {raw!r}")
    return value


def _env_non_negative_int(name: str, default: int) -> int:
    value = _env_non_negative_float(name, default)
    if not value.is_integer():
        raise ValueError(f"{name} must be a whole number, got {value}")
    return int(value)


def _env_llm_provider() -> LLMProvider:
    raw = _env_str("LLM_PROVIDER", "mock").lower()
    if raw == "mock":
        return "mock"
    if raw == "ollama":
        return "ollama"
    raise ValueError(f"LLM_PROVIDER must be 'mock' or 'ollama', got {raw!r}")


def load_settings() -> Settings:
    """Read settings from the process environment and ``.env``.

    Variables already set in the environment take precedence over ``.env``.
    Invalid values raise ``ValueError`` so misconfiguration fails at startup.
    """
    load_dotenv(BASE_DIR / ".env", override=False)

    origins = tuple(
        origin.strip().rstrip("/")
        for origin in _env_str("CORS_ALLOW_ORIGINS", "*").split(",")
        if origin.strip()
    )

    audit_path = Path(_env_str("AUDIT_LOG_PATH", "runs/council_audit.jsonl"))
    if not audit_path.is_absolute():
        audit_path = BASE_DIR / audit_path

    settings = Settings(
        node4_host=_env_str("NODE4_HOST", "0.0.0.0"),
        node4_port=_env_positive_int("NODE4_PORT", 8004),
        cors_allow_origins=origins or ("*",),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        use_mock_graph_rag=_env_bool("USE_MOCK_GRAPH_RAG", True),
        neo4j_uri=_env_str("NODE3_NEO4J_URI", "bolt://127.0.0.1:7687"),
        neo4j_user=_env_str("NEO4J_USER", "neo4j"),
        neo4j_password=os.getenv("NEO4J_PASSWORD", ""),
        neo4j_database=_env_str("NEO4J_DATABASE", "neo4j"),
        node3_query_timeout_ms=_env_positive_int("NODE3_QUERY_TIMEOUT_MS", 1500),
        llm_provider=_env_llm_provider(),
        ollama_base_url=_env_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
        ollama_model=_env_str("OLLAMA_MODEL", "qwen3:8b"),
        ollama_timeout_ms=_env_positive_int("OLLAMA_TIMEOUT_MS", 25000),
        ollama_warmup=_env_bool("OLLAMA_WARMUP", True),
        urgent_time_to_threshold_sec=_env_non_negative_int("URGENT_TIME_TO_THRESHOLD_SEC", 120),
        elevated_time_to_threshold_sec=_env_non_negative_int(
            "ELEVATED_TIME_TO_THRESHOLD_SEC", 900
        ),
        urgent_drift_per_min=_env_non_negative_float("URGENT_DRIFT_PER_MIN", 5.0),
        elevated_drift_per_min=_env_non_negative_float("ELEVATED_DRIFT_PER_MIN", 1.0),
        min_alert_confidence=_env_non_negative_float("MIN_ALERT_CONFIDENCE", 0.70),
        hard_max_valve_adjustment_pct=_env_non_negative_float(
            "HARD_MAX_VALVE_ADJUSTMENT_PCT", 6.0
        ),
        hard_purge_flow_min_sccm=_env_non_negative_float("HARD_PURGE_FLOW_MIN_SCCM", 150.0),
        hard_purge_flow_max_sccm=_env_non_negative_float("HARD_PURGE_FLOW_MAX_SCCM", 300.0),
        hard_max_purge_duration_sec=_env_non_negative_int("HARD_MAX_PURGE_DURATION_SEC", 180),
        duplicate_window_sec=_env_non_negative_int("DUPLICATE_WINDOW_SEC", 60),
        audit_log_enabled=_env_bool("AUDIT_LOG_ENABLED", True),
        audit_log_path=audit_path,
        allow_demo_evidence=_env_bool("ALLOW_DEMO_EVIDENCE", False),
    )
    if settings.hard_purge_flow_min_sccm > settings.hard_purge_flow_max_sccm:
        raise ValueError("HARD_PURGE_FLOW_MIN_SCCM must not exceed HARD_PURGE_FLOW_MAX_SCCM")
    if settings.urgent_time_to_threshold_sec > settings.elevated_time_to_threshold_sec:
        raise ValueError(
            "URGENT_TIME_TO_THRESHOLD_SEC must not exceed ELEVATED_TIME_TO_THRESHOLD_SEC"
        )
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide cached settings."""
    return load_settings()
