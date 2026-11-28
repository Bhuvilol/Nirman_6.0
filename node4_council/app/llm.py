"""Optional local-LLM narratives with strict timeouts and output validation."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama

from app.config import Settings
from app.schemas import NodeMode

logger = logging.getLogger(__name__)

MAX_NARRATIVE_CHARS = 700
MIN_NARRATIVE_CHARS = 20
_KEEP_ALIVE = "30m"
_WARMUP_TIMEOUT_SEC = 90
# Digits glued to letters or underscores ("N2", "Chamber_04") are identifiers.
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?")


@dataclass(frozen=True, slots=True)
class Narrative:
    text: str | None  # None means: use deterministic reasoning.
    mode: NodeMode
    detail: str


def _build_model(settings: Settings, timeout_sec: float, num_predict: int) -> ChatOllama:
    return ChatOllama(
        model=settings.ollama_model,
        base_url=settings.ollama_base_url,
        temperature=0.1,
        num_predict=num_predict,
        reasoning=False,
        keep_alive=_KEEP_ALIVE,
        client_kwargs={"timeout": timeout_sec},
    )


async def invoke_ollama(system_prompt: str, user_prompt: str, settings: Settings) -> str:
    timeout_sec = settings.ollama_timeout_ms / 1000
    model = _build_model(settings, timeout_sec, num_predict=256)
    message = await asyncio.wait_for(
        model.ainvoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        ),
        timeout=timeout_sec,
    )
    text = re.sub(r"<think>.*?</think>", " ", str(message.text), flags=re.DOTALL)
    return " ".join(text.split())


def rejection_reason(text: str, facts: str) -> str | None:
    """Explain why model output is unusable, or return ``None`` if it is fine."""
    if len(text) < MIN_NARRATIVE_CHARS:
        return "empty or too short"
    if text.startswith(("{", "[")) or "```" in text or "<think>" in text:
        return "not plain text"
    allowed = {float(number) for number in _NUMBER.findall(facts)}
    unsupported = sorted(
        {number for number in _NUMBER.findall(text) if float(number) not in allowed}
    )
    if unsupported:
        return f"numbers not found in the input: {', '.join(unsupported)}"
    return None


def _system_prompt(role: str, focus: str) -> str:
    return (
        f"You are the {role} on a semiconductor etch contamination-prevention "
        f"council. {focus} Answer in at most three sentences of plain text. Use only "
        "facts and numbers given to you, written exactly as given. Do not calculate "
        "new numbers, do not invent setpoints and do not claim that any action has "
        "been executed."
    )


async def narrate(
    *,
    agent: str,
    role: str,
    focus: str,
    facts: str,
    settings: Settings,
    skip_reason: str | None = None,
) -> Narrative:
    """Return a validated narrative. Never raises for model failures."""
    if settings.llm_provider != "ollama":
        return Narrative(None, "deterministic", "LLM_PROVIDER=mock")
    if skip_reason:
        return Narrative(None, "deterministic", skip_reason)
    try:
        text = await invoke_ollama(_system_prompt(role, focus), facts, settings)
    except Exception as exc:  # Any LLM failure falls back to deterministic text.
        detail = f"{type(exc).__name__}: {exc}".rstrip(": ")[:200]
        logger.warning("Ollama failed for %s agent (%s); using fallback", agent, detail)
        return Narrative(None, "fallback", detail)
    reason = rejection_reason(text, facts)
    if reason:
        logger.warning("Rejected %s agent narrative (%s); using fallback", agent, reason)
        return Narrative(None, "fallback", reason)
    if len(text) > MAX_NARRATIVE_CHARS:
        text = text[:MAX_NARRATIVE_CHARS].rsplit(" ", 1)[0] + "..."
    return Narrative(text, "llm", settings.ollama_model)


async def warm_up(settings: Settings) -> None:
    """Load the model ahead of the first alert. Failures are only logged."""
    try:
        model = _build_model(settings, _WARMUP_TIMEOUT_SEC, num_predict=1)
        await asyncio.wait_for(
            model.ainvoke([HumanMessage(content="ready")]), timeout=_WARMUP_TIMEOUT_SEC
        )
    except Exception as exc:
        logger.warning("Ollama warm-up failed (%s: %s)", type(exc).__name__, exc)
    else:
        logger.info("Ollama model %s is loaded", settings.ollama_model)
