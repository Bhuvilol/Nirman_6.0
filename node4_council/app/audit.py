"""Append-only local JSONL audit log used for inspection and replay."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _append(self, line: str) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    async def write(self, event: str, payload: dict[str, Any]) -> None:
        """Append one record. A logging failure never fails the council."""
        record = {"timestamp": datetime.now(UTC).isoformat(), "event": event, **payload}
        try:
            await asyncio.to_thread(self._append, json.dumps(record, ensure_ascii=False))
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("Audit log write failed (%s: %s)", type(exc).__name__, exc)


def read_audit_log(path: Path) -> list[dict[str, Any]]:
    """Read every well-formed record, skipping damaged lines."""
    records: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            logger.warning("Skipping damaged audit line %d", number)
    return records
