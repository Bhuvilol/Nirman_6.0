from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from run_scenarios import run_scenario, scenario_paths


@pytest.mark.parametrize("path", scenario_paths(), ids=lambda path: path.stem)
def test_scenario(path: Path, settings) -> None:
    failures, run = asyncio.run(run_scenario(path, settings))
    assert failures == []
    options = run.recommendation.trade_off
    assert len(options) == 3
    assert sum(option.selected for option in options) == 1


def test_scenarios_exist() -> None:
    assert len(scenario_paths()) >= 4
