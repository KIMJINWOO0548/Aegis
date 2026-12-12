"""Paired offline comparison. The third flow meter is an extra virtual instrument."""

import argparse
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from aegis import flow_direction as flow
from aegis.flow_consensus import assess_consensus
from scripts import benchmark_direction_stress as stress
from scripts import benchmark_equipment_direction as replay

SOURCES = stress.SOURCES + (
    "scripts/benchmark_flow_consensus.py",
    "src/aegis/flow_consensus.py",
)
TWO = ("referenceOnly", "v4", "interval2")
THREE = ("median3", "interval3", "interval3Max2")
WITNESS_BOUND = 0.025


def samples(seed):
    """Return scorer-only truth separately from the immutable observations."""
    for name, error, frame in stress.samples(seed):
        noise = replay._noise(seed, "witness", frame.tick, WITNESS_BOUND)
        witness = flow.Reading(
            frame.target_lpm + error + noise,
            "L/min",
            "witness",
            frame.tick,
            "GOOD",
            True,
        )
        yield name, error, frame, witness

        if name == "nominal":
            biased = replace(witness, value=witness.value - 2 * error)
            yield "latent-witness-bias", error, frame, biased
            yield "shared-witness", error, frame, frame.primary
            # Keep good quality flags, but the third reading arrived one tick behind.
            tick = frame.tick + 1
            later = replace(
                frame,
                tick=tick,
                primary=replace(frame.primary, tick=tick),
                reference=replace(frame.reference, tick=tick),
                downstream=replace(frame.downstream, tick=tick),
            )
            yield "stale-witness", error, later, witness
            # Separate sources with a hidden common calibration shift towards target.
            common = replace(
                frame,
                primary=replace(frame.primary, value=frame.primary.value - error),
                reference=replace(frame.reference, value=frame.reference.value - error),
            )
            yield "common-mode-bias", error, common, witness

        if name == "latent-reference-bias+load" and (error > 0) == bool(seed % 2):
            # Two bad meters and changed load OR one bad primary at nominal load.
            # Pressure, all three meters, flags and identities stay exactly equal.
            biased = replace(witness, value=witness.value - 2 * error)
            yield "beyond-model-pair", error, frame, biased
            yield "beyond-model-pair", -error, frame, biased


def _median(frame, witness):
    """Unadjusted median against ±0.25 L/min on the same qualified fixtures."""
    meters = (frame.primary, frame.reference, witness)
    if frame.reference_bound_verified is not True:
        return "UNKNOWN"
    if not all(flow._valid(r, frame.tick, "L/min") for r in meters):
        return "UNKNOWN"
    groups = {r.source.strip().casefold() for r in meters}
    if "" in groups or len(groups) != 3:
        return "UNKNOWN"
    median = sorted(r.value for r in meters)[1]
    return replay._truth_direction(median - frame.target_lpm)


def _compare(frame, witness):
    intervals = {
        "interval2": assess_consensus(frame),
        "interval3": assess_consensus(frame, witness),
        "interval3Max2": assess_consensus(frame, witness, max_faults=2),
    }
    directions = {
        "referenceOnly": stress.reference_only(frame),
        "v4": flow.assess_direction(frame).direction,
        "median3": _median(frame, witness),
        **{arm: result.direction for arm, result in intervals.items()},
    }
    return directions, intervals


def _snapshot(seed, error, frame, witness, directions, intervals):
    return {
        "seed": seed,
        "targetLpm": frame.target_lpm,
        "actualLpm": frame.target_lpm + error,
        "primaryLpm": frame.primary.value,
        "referenceLpm": frame.reference.value,
        "downstreamKpa": frame.downstream.value,
        "witnessLpm": witness.value,
        "referenceBoundVerified": frame.reference_bound_verified,
        "witnessQuality": witness.quality,
        "witnessAgeTicks": frame.tick - witness.tick,
        "flowSources": [r.source for r in (frame.primary, frame.reference, witness)],
        "directions": directions,
        **{
            arm: {
                "reason": r.reason,
                "lowerLpm": r.lower_lpm,
                "upperLpm": r.upper_lpm,
                "nextCheck": r.next_check,
            }
            for arm, r in intervals.items()
        },
    }


def _totals(cases, names):
    return {
        arm: {
            metric: sum(cases[name][arm][metric] for name in names)
            for metric in stress.METRICS
        }
        for arm in TWO + THREE
    }


def build_report():
    originals = sorted({name for name, _, _ in stress.samples(stress.SEEDS[0])})
    cases, snapshots = {}, {}
    for seed in stress.SEEDS:
        for name, error, frame, witness in samples(seed):
            directions, intervals = _compare(frame, witness)
            expected = replay._truth_direction(error)
            if name not in snapshots:
                snapshots[name] = _snapshot(
                    seed, error, frame, witness, directions, intervals
                )
                if name == "beyond-model-pair":
                    snapshots[name]["alternativeActualLpm"] = frame.target_lpm - error
            case = cases.setdefault(name, {})
            for arm, guess in directions.items():
                counts = case.setdefault(arm, dict.fromkeys(stress.METRICS, 0))
                counts["total"] += 1
                counts["decided"] += guess != "UNKNOWN"
                counts[stress._outcome(expected, guess)] += 1
    totals = _totals(cases, cases)
    failed = any(
        totals["interval3"][key]
        for key in ("opposite", "falseInBand", "falseDeviation")
    )
    return {
        "schema": "equipment-ai-v4-flow-consensus-1",
        "source": "SYNTHETIC_SNAPSHOTS",
        "fieldMode": "SHADOW",
        "promotionEligible": False,
        "gate": "FAIL" if failed else "INCONCLUSIVE",
        "limitations": [
            "PAIRED_DEVELOPMENT_SEEDS",
            "NO_TIME_SERIES",
            "NO_BLIND_HOLDOUT",
            "EXTRA_VIRTUAL_METER",
        ],
        "seeds": list(stress.SEEDS),
        "toleranceLpm": replay.v3.TOLERANCE_LPM,
        "witnessBoundLpm": WITNESS_BOUND,
        "originalMeterArms": list(TWO),
        "extraMeterArms": list(THREE),
        "beyondModelPairs": len(stress.SEEDS),
        "sourceSha256Lf": {
            name: sha256(
                (replay.v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in SOURCES
        },
        "originalCases": originals,
        "originalTotals": _totals(cases, originals),
        "totals": totals,
        "cases": cases,
        "snapshots": snapshots,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        replay.write_report(args.report, build_report())
    except FileExistsError:
        parser.error("Choose a new path. Existing reports are never overwritten.")


if __name__ == "__main__":
    main()
