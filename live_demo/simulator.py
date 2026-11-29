"""Scripted chamber scenarios for exercising the advisory and approval paths."""
from dataclasses import dataclass

from .showcase import SHOWCASE

SIMULATION = "attributed-simulation"
RECURRING_FAULT_INTERVAL_SEC = 30
RECURRING_FAULT_RAMP_SEC = RECURRING_FAULT_INTERVAL_SEC - 3
SIMULATIONS = {
    SHOWCASE: (f"Recurring faults · one alert every {RECURRING_FAULT_INTERVAL_SEC} seconds", None),
    "nominal": ("Nominal · no sustained alert", None),
    "short-spike": ("Transient spike · should be filtered", None),
    SIMULATION: ("Sustained drift · mitigation review", None),
    "fast-drift": ("Fast drift · urgent council review", "high_urgency_fast_drift"),
    "abort": ("Insufficient time · prepare abort", "insufficient_time_abort"),
    "bad-sensor": ("Inconsistent sensor data · investigate", "degraded_sensor_context"),
}


@dataclass
class Chamber:
    scenario: str
    pressure: float = 40.0
    mitigation_applied: bool = False

    def step(self, time_sec: float) -> float:
        if self.scenario == SHOWCASE:
            phase = (round(time_sec * 10) % (RECURRING_FAULT_INTERVAL_SEC * 10)) / 10
            if phase >= RECURRING_FAULT_RAMP_SEC:
                self.pressure = round(41.55 + (phase - RECURRING_FAULT_RAMP_SEC) * 0.55, 3)
            elif time_sec >= RECURRING_FAULT_INTERVAL_SEC and phase <= 0.2:
                self.pressure = round(43.2 - phase * 3, 3)
            else:
                self.pressure = round(40 + (phase % 1.5) * 0.12, 3)
        elif self.mitigation_applied:
            self.pressure = round(max(38.0, self.pressure - 0.08), 3)
        elif self.scenario in {"nominal", "short-spike"}:
            offset = ((int(time_sec * 10) % 13) - 6) * 0.013
            self.pressure = 45 + offset if self.scenario == "short-spike" and 4 <= time_sec < 5.3 else 40 + offset
        else:
            increment = {SIMULATION: 0.04, "fast-drift": 0.075, "abort": 0.11, "bad-sensor": 0.045}
            delta = increment[self.scenario]
            if self.scenario == "bad-sensor" and int(time_sec * 10) % 5 == 0:
                delta = -0.12
            self.pressure = round(max(38.0, self.pressure + delta), 3)
        return self.pressure

    def apply(self) -> None:
        self.mitigation_applied = True
