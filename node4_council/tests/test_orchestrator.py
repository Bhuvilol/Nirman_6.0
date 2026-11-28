from __future__ import annotations

import asyncio

import pytest

from app.audit import AuditLog, read_audit_log
from app.council_graph import execute_council
from app.orchestrator import CouncilOrchestrator


class Harness:
    def __init__(self, settings, context, audit=None, delays=None) -> None:
        self.now = 1000.0
        self.runs: list[str] = []
        self.published: list[str] = []
        self.delays = delays or {}
        self.context = context

        async def runner(alert, *, settings):
            self.runs.append(alert.alert_id)
            await asyncio.sleep(self.delays.get(alert.alert_id, 0.01))
            return await execute_council(alert, rag_context=self.context, settings=settings)

        async def publish(recommendation):
            self.published.append(recommendation.alert_id)

        self.orchestrator = CouncilOrchestrator(
            settings, publish, audit, runner=runner, clock=lambda: self.now
        )

    async def send(self, alert, **changes):
        force = changes.pop("force", False)
        return await self.orchestrator.handle(alert.model_copy(update=changes), force=force)


def test_rapid_fire_runs_once(settings, alert, context) -> None:
    async def scenario():
        harness = Harness(settings, context)
        outcomes = await asyncio.gather(*(harness.send(alert) for _ in range(5)))
        assert harness.runs == harness.published == [alert.alert_id]
        assert [o.status for o in outcomes] == ["new", *["duplicate"] * 4]

    asyncio.run(scenario())


def test_same_condition_is_suppressed_until_it_expires(settings, alert, context) -> None:
    async def scenario():
        harness = Harness(settings, context)
        await harness.send(alert)
        repeat = await harness.send(alert, alert_id="B", time_to_threshold_sec=220)
        assert (repeat.status, repeat.active_alert_id) == ("suppressed", alert.alert_id)
        harness.now += settings.duplicate_window_sec + 1
        assert (await harness.send(alert, alert_id="C")).status == "new"
        assert harness.published == [alert.alert_id, "C"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "changes",
    [
        {"time_to_threshold_sec": 100},
        {"drift_velocity_per_min": 3.5},
        {"confidence": 0.3},
    ],
)
def test_material_change_is_reevaluated(settings, alert, context, changes) -> None:
    async def scenario():
        harness = Harness(settings, context)
        await harness.send(alert)
        assert (await harness.send(alert, alert_id="B", **changes)).status == "escalated"

    asyncio.run(scenario())


def test_reevaluated_when_active_purge_no_longer_fits(settings, alert, context) -> None:
    async def scenario():
        harness = Harness(settings, context)
        await harness.send(alert, time_to_threshold_sec=110)
        # Under a 25% drop, but the 90 s purge cannot finish in 85 s.
        later = await harness.send(alert, alert_id="B", time_to_threshold_sec=85)
        assert later.status == "escalated"
        assert later.recommendation.operational_assessment.recommended_action == "PREPARE_ABORT"

    asyncio.run(scenario())


def test_other_chamber_and_force_are_not_blocked(settings, alert, context) -> None:
    async def scenario():
        harness = Harness(settings, context)
        await harness.send(alert)
        assert (await harness.send(alert, force=True)).status == "forced"
        other = await harness.send(alert, alert_id="B", chamber_id="Etch_Chamber_09")
        assert other.status == "new"

    asyncio.run(scenario())


def test_stale_result_is_not_published(settings, alert, context) -> None:
    async def scenario():
        harness = Harness(settings, context, delays={alert.alert_id: 0.2})
        slow = asyncio.create_task(harness.send(alert))
        await asyncio.sleep(0.02)
        urgent = await harness.send(alert, alert_id="URGENT", time_to_threshold_sec=100)
        assert urgent.status == "escalated"
        assert (await slow).status == "superseded"
        assert harness.published == ["URGENT"]

    asyncio.run(scenario())


def test_failed_run_can_be_retried(settings, alert, context) -> None:
    async def scenario():
        attempts = []

        async def runner(received, *, settings):
            attempts.append(received.alert_id)
            if len(attempts) == 1:
                raise RuntimeError("boom")
            return await execute_council(received, rag_context=context, settings=settings)

        async def publish(_recommendation):
            return None

        orchestrator = CouncilOrchestrator(settings, publish, runner=runner)
        with pytest.raises(RuntimeError):
            await orchestrator.handle(alert)
        assert (await orchestrator.handle(alert)).status == "new"

    asyncio.run(scenario())


def test_audit_records_runs_and_skips(settings, alert, context, tmp_path) -> None:
    async def scenario():
        audit = AuditLog(tmp_path / "audit.jsonl")
        harness = Harness(settings, context, audit)
        await harness.send(alert)
        await harness.send(alert)
        run, skip = read_audit_log(audit.path)
        assert (run["event"], skip["event"]) == ("COUNCIL_RUN", "ALERT_DEDUPLICATED")
        for key in ("alert", "rag_context", "agent_consensus", "parameter_diff", "recommendation"):
            assert key in run

    asyncio.run(scenario())


def test_unwritable_audit_log_does_not_fail_the_run(settings, alert, context, tmp_path) -> None:
    async def scenario():
        blocker = tmp_path / "file"
        blocker.write_text("")
        harness = Harness(settings, context, AuditLog(blocker / "audit.jsonl"))
        assert (await harness.send(alert)).status == "new"

    asyncio.run(scenario())
