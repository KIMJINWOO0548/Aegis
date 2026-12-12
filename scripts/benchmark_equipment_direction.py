"""Paired v4 development replay. Run with python -m scripts.benchmark_equipment_direction."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import blake2b, sha256
from math import isfinite
from pathlib import Path

from aegis.flow_direction import FlowFrame, Reading, assess_direction
from scripts import benchmark_equipment_ai_v3 as v3

DWELL = v3.HERTZ // 2
DEADLINE = 2 * v3.HERTZ
ARMS = ("primary", "primary+downstream", "primary+reference", "all")
CASES = v3.CASES + (
    v3.Case(
        "sensor-drift-positive",
        v3.Scenario(faults=(v3.disturbance(v3.SENSOR_DRIFT, 0.35),)),
    ),
    v3.Case(
        "sensor-bias-positive",
        v3.Scenario(faults=(v3.disturbance(v3.SENSOR_BIAS, 2.4),)),
    ),
)
SOURCES = (
    "emulators/Aegis.Emulator/aegis_emulator/plant.py",
    "scripts/benchmark_equipment_ai_v3.py",
    "scripts/benchmark_equipment_direction.py",
    "src/aegis/flow_direction.py",
)


@dataclass(frozen=True, slots=True)
class Approval:
    effective_tick: int
    target_lpm: float
    known_tick: int


# Explicit lab records, independent of the plant's setpoint schedule.
APPROVALS = {
    "normal-setpoint-up": (Approval(v3.ONSET, 11.0, v3.ONSET),),
    "normal-setpoint-down": (Approval(v3.ONSET, 9.0, v3.ONSET),),
}


def _truth_direction(error):
    if type(error) not in (int, float) or not isfinite(error):
        raise ValueError("Expected finite scoring truth")
    if abs(error) <= v3.TOLERANCE_LPM:
        return "IN_BAND"
    return "ABOVE" if error > 0 else "BELOW"


def score_event(errors, guesses):
    """Score the first sustained deviation. Index zero is the injection tick."""
    if len(errors) != len(guesses):
        raise ValueError("Unequal trace lengths")
    truth = [_truth_direction(error) for error in errors]
    start = 0
    for index, direction in enumerate(truth):
        if index and direction != truth[index - 1]:
            start = index
        if direction != "IN_BAND" and index - start >= DWELL:
            break
    else:
        return {"outcome": "NO_EVENT"}

    event = {"confirmedIndex": index, "expected": direction, "delayTicks": None}
    end = index + DEADLINE + 1
    if end > len(truth):
        return {**event, "outcome": "INCOMPLETE"}
    opposite = "ABOVE" if direction == "BELOW" else "BELOW"
    if opposite in truth[index:end]:
        return {**event, "outcome": "TRANSITION"}
    for tick in range(index, end):
        if truth[tick] != direction:
            break  # Never match a later episode after a return to tolerance.
        if guesses[tick] == opposite:
            return {**event, "outcome": "OPPOSITE"}
        if guesses[tick] == direction and event["delayTicks"] is None:
            event["delayTicks"] = tick - index
    return {**event, "outcome": "MISSED" if event["delayTicks"] is None else "CORRECT"}


def _noise(seed, channel, tick, bound):
    digest = blake2b(f"{seed}:{channel}:{tick}".encode(), digest_size=8).digest()
    return bound * (2 * int.from_bytes(digest, "big") / 2**64 - 1)


def _observations(plant, seed, changed_at, approvals):
    """Lab sensor adapter. Only the adapter and scorer may access hidden state."""
    frame, truth = plant.current, plant.truth
    tick = frame.tick
    primary = frame.signal("actualFlowLpm")
    target = frame.signal("setpointFlowLpm")
    flow = truth.actual_flow_lpm
    load = 0.8 + sum(
        f.magnitude for f in truth.active_faults if f.kind == v3.DOWNSTREAM_LOAD
    )
    reference = max(0.0, flow + _noise(seed, "referenceFlowLpm", tick, 0.02))
    pressure = 30.0 + load * flow**2 + _noise(seed, "downstreamPressureKpa", tick, 0.12)
    if abs(reference - flow) > 0.02 + 1e-9:
        raise ValueError("Reference outside the registered accuracy envelope")
    transition = "STEADY"
    if changed_at is not None:
        if not any(
            record.effective_tick == changed_at
            and record.known_tick <= tick
            and record.target_lpm == target.value
            for record in approvals
        ):
            transition = "UNVERIFIED"
        elif tick - changed_at < 2 * v3.HERTZ:
            transition = "APPROVED"
    return FlowFrame(
        tick,
        target.value,
        Reading(primary.value, primary.unit, "main", tick, primary.quality, True),
        Reading(reference, "L/min", "reference", tick, "GOOD", True),
        Reading(pressure, "kPa", "downstream", tick, "GOOD", True),
        transition,
        reference_bound_verified=True,  # Fixed property of this synthetic instrument.
    )


def _replay(case, seed, *, approvals=()):
    plant = v3.VirtualPlant(case.scenario, config=v3.PLANT, seed=seed)
    previous = plant.current.signal("setpointFlowLpm").value
    changed_at = None
    errors = []
    decisions = {arm: [] for arm in ARMS}
    for tick in range(v3.END):
        target = plant.current.signal("setpointFlowLpm").value
        if target != previous:
            changed_at = tick
            previous = target
        if tick >= v3.ONSET:
            frame = _observations(plant, seed, changed_at, approvals)
            errors.append(
                plant.truth.actual_flow_lpm - plant.truth.accepted_setpoint_lpm
            )
            for arm, observed in zip(
                ARMS,
                (
                    replace(frame, reference=None, downstream=None),
                    replace(frame, reference=None),
                    replace(frame, downstream=None),
                    frame,
                ),
                strict=True,
            ):
                decisions[arm].append(assess_direction(observed))
        plant.step()
    return errors, decisions


def _summarize(runs, arm, normal):
    reasons = Counter()
    outcomes = Counter()
    decided = opposite = false_in_band = false_deviation = tail_correct = 0
    events = []
    for seed, (errors, decisions) in runs.items():
        guesses = [d.direction for d in decisions[arm]]
        reasons.update(d.reason for d in decisions[arm])
        event = {"outcome": "NORMAL"} if normal else score_event(errors, guesses)
        outcomes[event["outcome"]] += 1
        if "confirmedIndex" in event:
            events.append({"seed": seed, **event})
        for i, (error, guess) in enumerate(zip(errors, guesses, strict=True)):
            expected = _truth_direction(error)
            if guess == "UNKNOWN":
                continue
            decided += 1
            if expected == "IN_BAND":
                false_deviation += guess != expected
            elif guess == "IN_BAND":
                false_in_band += 1
            elif guess != expected:
                opposite += 1
            elif i >= len(errors) - v3.HERTZ:
                tail_correct += 1
    return {
        "ticks": reasons.total(),
        "decidedTicks": decided,
        "oppositeTicks": opposite,
        "falseInBandTicks": false_in_band,
        "falseDeviationTicks": false_deviation,
        "tailCorrectDeviationTicks": tail_correct,
        "eligible": sum(outcomes[key] for key in ("CORRECT", "OPPOSITE", "MISSED")),
        "correct": outcomes["CORRECT"],
        "outcomes": dict(outcomes),
        "events": events,
        "reasons": dict(reasons),
    }


def build_report(cases=CASES, seeds=v3.SEEDS):
    if (
        not cases
        or not seeds
        or len(set(seeds)) != len(seeds)
        or len({c.name for c in cases}) != len(cases)
    ):
        raise ValueError("Expected distinct non-empty cases and seeds")
    results = {}
    for case in cases:
        runs = {
            seed: _replay(case, seed, approvals=APPROVALS.get(case.name, ()))
            for seed in seeds
        }
        results[case.name] = {
            arm: _summarize(runs, arm, not case.scenario.faults) for arm in ARMS
        }
    return {
        "schema": "equipment-ai-v4-direction-dev-1",
        "source": "SIMULATOR",
        "fieldMode": "SHADOW",
        "promotionEligible": False,
        "gate": "INCONCLUSIVE",
        "limitations": [
            "DEVELOPMENT_SEEDS",
            "SYNTHETIC_INSTRUMENTS",
            "NO_BLIND_HOLDOUT",
        ],
        "seeds": list(seeds),
        "referenceBoundLpm": 0.02,
        "referenceBoundVerified": True,
        "referenceLatencyTicks": 0,
        "pressureBoundKpa": 0.12,
        "controller": "PID",
        "hz": v3.HERTZ,
        "startTick": v3.ONSET,
        "endTickExclusive": v3.END,
        "confirmationTicks": DWELL,
        "deadlineTicks": DEADLINE,
        "toleranceLpm": v3.TOLERANCE_LPM,
        "sourceSha256Lf": {
            name: sha256(
                (v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in SOURCES
        },
        "cases": results,
    }


def write_report(path, report):
    payload = json.dumps(report, allow_nan=False, indent=2, sort_keys=True) + "\n"
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new path. Existing reports are never overwritten.")
    write_report(args.report, build_report())
    print(f"SHADOW development replay written to {args.report}")


if __name__ == "__main__":
    main()
