"""Read-only evidence from the entire fixed residual replay window."""

from dataclasses import dataclass, replace

from aegis.flow_residuals import DWELL_SAMPLES, FlowResidualMonitor
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_direction as direction
from scripts import benchmark_equipment_residuals as replay


@dataclass(frozen=True, slots=True)
class Finding:
    outcome: str
    observed_ticks: int
    peak_streak: int
    peak_value: float | None
    bound: float | None
    tick: int | None


def _trace(scenario, seed):
    # Match the registered lab setup before simulation, independently of the
    # caller's display label. Only the sensor adapter may see the plant state.
    config, approvals = v3.PLANT, ()
    for preset in replay.CASES:
        if preset.scenario == scenario:
            approvals = replay.APPROVALS.get(preset.name, ())
            if preset.name == "valve-lag-unexcited":
                config = replace(config, sensor_noise_scale=0.0)
            break
    plant = v3.VirtualPlant(scenario, config=config, seed=seed)
    monitor = FlowResidualMonitor()
    previous = plant.current.signal("setpointFlowLpm").value
    changed_at = None
    for tick in range(v3.END):
        published = plant.current
        target = published.signal("setpointFlowLpm").value
        if target != previous:
            changed_at, previous = tick, target
        result = monitor.accept(
            direction._observations(plant, seed, changed_at, approvals),
            supply=replay._reading(published, "supplyPressureKpa"),
            command=replay._reading(published, "valveCommandPct"),
            feedback=replay._reading(published, "valveFeedbackPct"),
        )
        if tick >= v3.ONSET:
            yield tick, result.evidence
        plant.step()


def _finding(trace, feature):
    valid = observed = consecutive = longest = peak = 0
    value = bound = at = None
    for tick, evidence in trace:
        item = next((r for r in evidence if r.feature == feature), None)
        if item is not None:
            valid += 1
        if item is None or not item.observable:
            consecutive = 0
            continue
        observed += 1
        consecutive += 1
        longest = max(longest, consecutive)
        # Clip any warmup streak. Keep the signed reading and its own envelope
        # together at the first longest run, or the first observable normal tick.
        streak = min(item.consecutive, consecutive)
        if at is None or streak > peak:
            peak, value, bound, at = streak, item.value, item.bound, tick
    if peak >= DWELL_SAMPLES:
        outcome = "PRESENT"
    elif valid == v3.END - v3.ONSET and longest >= DWELL_SAMPLES:
        outcome = "ABSENT"
    else:
        outcome = "UNKNOWN"
    return Finding(outcome, observed, peak, value, bound, at)


def observe(case, seed) -> dict[str, Finding]:
    """Absence requires full validity and a natural opportunity to detect a streak."""
    trace = tuple(_trace(case.scenario, seed))
    return {
        key: _finding(trace, "r_" + key) for key in ("meter", "supply", "load", "valve")
    }


def observations():
    for case in replay.CASES:
        for seed in v3.SEEDS:
            yield case.name, seed, observe(case, seed)
