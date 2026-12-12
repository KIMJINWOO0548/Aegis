"""Offline v4 residual candidate replay at 60 Hz in the virtual flow loop."""

import argparse
from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

from aegis.flow_direction import Reading
from aegis.flow_residuals import FlowResidualMonitor
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_direction as direction

METER = "METER_DISAGREEMENT"
SUPPLY = "SUPPLY_PRESSURE_CHANGE"
LOAD = "DOWNSTREAM_LOAD_CHANGE"
VALVE = "VALVE_TRACKING"
CASES = direction.CASES + (
    v3.Case(
        "valve-lag-unexcited", v3.Scenario(faults=(v3.disturbance(v3.VALVE_LAG, 3),))
    ),
    v3.Case(
        "setpoint-and-bias",
        v3.Scenario(
            setpoints=(v3.SetpointChange(v3.ONSET, 11),),
            faults=(v3.disturbance(v3.SENSOR_BIAS, -2.4),),
        ),
    ),
)
APPROVALS = {
    **direction.APPROVALS,
    "setpoint-and-bias": (direction.Approval(v3.ONSET, 11, v3.ONSET),),
}
# Predeclared observable signatures. An injected fault without excitation is a control.
EXPECTED = {
    "normal-steady": (),
    "normal-setpoint-up": (),
    "normal-setpoint-down": (),
    "supply-loss": (SUPPLY,),
    "supply-fluctuation": (SUPPLY,),
    "supply-interlock": (SUPPLY,),
    "valve-lag": (VALVE, LOAD),
    "valve-stiction": (VALVE, LOAD),
    "sensor-bias": (METER,),
    "sensor-bias-positive": (METER,),
    "sensor-drift": (METER,),
    "sensor-drift-positive": (METER,),
    "sensor-missing": (),
    "downstream-load": (LOAD,),
    "pressure-and-sensor": (SUPPLY, METER),
    "valve-lag-unexcited": (),
    "setpoint-and-bias": (METER,),
}


def score_episode(trace, expected):
    """Count first evidence offsets from injection, never infer causal onset."""
    states = Counter()
    first = {}
    first_set = []
    exact = None
    active = 0
    for index, result in enumerate(trace):
        states[result.state] += 1
        if not result.candidates:
            continue
        active += 1
        if not first_set:
            first_set = sorted(result.candidates)
        for name in result.candidates:
            first.setdefault(name, index)
        if exact is None and set(result.candidates) == set(expected):
            exact = index
    return {
        "expected": sorted(expected),
        "firstCandidates": first_set,
        "firstSupportTicks": first,
        "firstExactTick": exact,
        "missed": sorted(set(expected) - first.keys()),
        "unexpected": sorted(first.keys() - set(expected)),
        "candidateTicks": active,
        "states": dict(states),
    }


def _snapshot(trace, score):
    offset = score["firstExactTick"]
    if offset is None and score["firstSupportTicks"]:
        offset = min(score["firstSupportTicks"].values())
    if offset is None:
        offset = next(
            (i for i in reversed(range(len(trace))) if trace[i].evidence),
            len(trace) - 1,
        )
    result = trace[offset]
    return {
        "tick": v3.ONSET + offset,
        "offsetTick": offset,
        "state": result.state,
        "reason": result.reason,
        "candidates": sorted(result.candidates),
        "evidence": [asdict(item) for item in result.evidence],
    }


def _reading(frame, key):
    signal = frame.signal(key)
    return Reading(signal.value, signal.unit, key, frame.tick, signal.quality, True)


def _run(case, seed):
    config = v3.PLANT
    if case.name == "valve-lag-unexcited":
        # Avoid PID motion caused by the primary meter's simulated noise.
        config = replace(config, sensor_noise_scale=0.0)
    plant = v3.VirtualPlant(case.scenario, config=config, seed=seed)
    monitor = FlowResidualMonitor()
    approvals = APPROVALS.get(case.name, ())
    previous = plant.current.signal("setpointFlowLpm").value
    changed_at = None
    trace, commands = [], []
    # Display only. Snapshot scoring and the monitor still consume every tick.
    preview = {
        "startTick": v3.ONSET - v3.HERTZ,
        "stepTicks": v3.HERTZ // 10,
        "target": [],
        "primary": [],
        "reference": [],
    }
    warmup_hits = 0
    for tick in range(v3.END):
        published = plant.current
        target = published.signal("setpointFlowLpm").value
        if target != previous:
            changed_at, previous = tick, target
        command = _reading(published, "valveCommandPct")
        frame = direction._observations(plant, seed, changed_at, approvals)
        if (
            tick >= preview["startTick"]
            and (tick - preview["startTick"]) % preview["stepTicks"] == 0
        ):
            preview["target"].append(frame.target_lpm)
            value = frame.primary.value
            preview["primary"].append(None if value is None else round(value, 3))
            preview["reference"].append(round(frame.reference.value, 3))
        result = monitor.accept(
            frame,
            supply=_reading(published, "supplyPressureKpa"),
            command=command,
            feedback=_reading(published, "valveFeedbackPct"),
        )
        if tick < v3.ONSET:
            warmup_hits += bool(result.candidates)
        else:
            commands.append(command.value)
            trace.append(result)
        plant.step()

    expected = EXPECTED[case.name]
    score = score_episode(trace, expected)
    group = {"sensor-missing": "MISSING", "valve-lag-unexcited": "UNEXCITED"}.get(
        case.name, "TARGET" if expected else "NORMAL"
    )
    return {
        "case": case.name,
        "seed": seed,
        "group": group,
        "commandSpanPct": round(max(commands) - min(commands), 6),
        "warmupCandidateTicks": warmup_hits,
        **score,
        "snapshot": _snapshot(trace, score),
        "preview": preview,
    }


def build_report(cases=CASES, seeds=v3.SEEDS):
    if (
        not cases
        or not seeds
        or len(set(seeds)) != len(seeds)
        or len({c.name for c in cases}) != len(cases)
    ):
        raise ValueError("Expected distinct non-empty cases and seeds")
    runs = [_run(case, seed) for case in cases for seed in seeds]
    targets = [r for r in runs if r["group"] == "TARGET"]
    normal = [r for r in runs if r["group"] == "NORMAL"]
    sources = direction.SOURCES + (
        "src/aegis/flow_residuals.py",
        "scripts/benchmark_equipment_residuals.py",
    )
    return {
        "schema": "equipment-ai-v4-residuals-dev-1",
        "source": "SIMULATOR",
        "fieldMode": "SHADOW",
        "promotionEligible": False,
        "gate": "INCONCLUSIVE",
        "limitations": [
            "DEVELOPMENT_SEEDS",
            "SYNTHETIC_INSTRUMENTS",
            "CANDIDATES_ONLY",
        ],
        "hz": v3.HERTZ,
        "startTick": v3.ONSET,
        "endTickExclusive": v3.END,
        "sourceSha256Lf": {
            name: sha256(
                (v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in sources
        },
        "summary": {
            "targetRuns": len(targets),
            "firstSetExactRuns": sum(
                r["firstCandidates"] == r["expected"] for r in targets
            ),
            "everExactRuns": sum(r["firstExactTick"] is not None for r in targets),
            "expectedCandidates": sum(len(r["expected"]) for r in targets),
            "missedCandidates": sum(len(r["missed"]) for r in targets),
            "unexpectedCandidates": sum(len(r["unexpected"]) for r in runs),
            "targetNoResidualTicks": sum(
                r["states"].get("NO_RESIDUAL", 0) for r in targets
            ),
            "normalRuns": len(normal),
            "normalCandidateTicks": sum(r["candidateTicks"] for r in normal),
            "warmupCandidateTicks": sum(r["warmupCandidateTicks"] for r in runs),
        },
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path.")
    direction.write_report(args.report, build_report())


if __name__ == "__main__":
    main()
