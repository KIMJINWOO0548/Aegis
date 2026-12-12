"""Same-input metrology stress snapshots. No control, plant replay or field data."""

import argparse
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from aegis import flow_direction as flow
from scripts import benchmark_equipment_direction as replay

SEEDS = tuple(range(41401, 41451))
TARGET = 10.0
METRICS = (
    "total",
    "decided",
    "unknown",
    "correct",
    "opposite",
    "falseInBand",
    "falseDeviation",
)
SOURCES = (
    "scripts/benchmark_direction_stress.py",
    "scripts/benchmark_equipment_direction.py",
    "scripts/benchmark_equipment_ai_v3.py",
    "src/aegis/flow_direction.py",
)


def reference_only(frame):
    """Same validity gates for the complete three-channel fixtures, no pressure vote."""
    if (
        type(frame.tick) is not int
        or frame.tick < 0
        or frame.transition not in ("STEADY", "APPROVED")
        or not flow._valid_number(frame.target_lpm)
        or frame.target_lpm == 0
        or frame.reference_bound_verified is not True
    ):
        return "UNKNOWN"
    groups = set()
    for reading, unit in (
        (frame.primary, "L/min"),
        (frame.reference, "L/min"),
        (frame.downstream, "kPa"),
    ):
        if not flow._valid(reading, frame.tick, unit) or not isinstance(
            reading.source, str
        ):
            return "UNKNOWN"
        group = reading.source.strip().casefold()
        if not group or group in groups:
            return "UNKNOWN"
        groups.add(group)
    error = frame.reference.value - frame.target_lpm
    if abs(error) > 0.27 + 1e-9:
        return "ABOVE" if error > 0 else "BELOW"
    return "IN_BAND" if abs(error) < 0.23 - 1e-9 else "UNKNOWN"


def samples(seed):
    # Freeze certification and independent instrument errors before injecting faults.
    # Reuse each channel's draw across arms and profiles. A known alias is tested separately.
    def reading(channel, value, bound, unit):
        observed = value + replay._noise(seed, channel, 0, bound)
        return flow.Reading(observed, unit, channel, 0, "GOOD", True)

    base = flow.FlowFrame(
        0,
        TARGET,
        reading("main", TARGET, 0.015, "L/min"),
        reading("ref", TARGET, 0.02, "L/min"),
        reading("pressure", 30.0, 0.12, "kPa"),
        reference_bound_verified=True,
    )
    unverified = replace(base, reference_bound_verified=False)

    def observe(primary, reference, hydraulic, fixture=base):
        # Deltas from target. For true flow Q the implied resistance is
        # 0.8 * ((TARGET + hydraulic) / Q)**2. Only the scorer gets truth.
        return replace(
            fixture,
            primary=replace(fixture.primary, value=fixture.primary.value + primary),
            reference=replace(
                fixture.reference, value=fixture.reference.value + reference
            ),
            downstream=replace(
                fixture.downstream,
                value=fixture.downstream.value + 0.8 * (TARGET + hydraulic) ** 2,
            ),
        )

    for d in (-0.4, 0.4):
        yield "nominal", d, observe(d, d, d)
        yield "primary-bias", d, observe(-d, d, d)
        yield "primary-bias+load", d, observe(-d, d, 0)
        yield "latent-reference-bias", d, observe(d, -d, d)
        yield "latent-reference-bias+load", d, observe(d, -d, -d)
        yield "masked-deviation", d, observe(d, 0, 0)
        yield "fabricated-deviation", 0, observe(0, d, d)
        shared = observe(0, 0, d)
        yield "shared-origin", d, replace(shared, reference=shared.primary)
    for d in (-0.25, 0.25):
        yield "tolerance-edge", d, observe(d, d, d)
    for d in (-0.26, -0.24, 0.24, 0.26):
        yield "near-tolerance", d, observe(d, d, d)

    # Same raw observations. Either primary bias or reference bias + changed load.
    d = 0.4 if seed % 2 else -0.4
    pair = observe(d, -d, -d, unverified)
    yield "unverified-pair", d, pair
    yield "unverified-pair", -d, pair


def _outcome(expected, direction):
    if direction == "UNKNOWN":
        return "unknown"
    if direction == expected:
        return "correct"
    if direction == "IN_BAND":
        return "falseInBand"
    return "falseDeviation" if expected == "IN_BAND" else "opposite"


def build_report():
    cases = {}
    for seed in SEEDS:
        for name, error, frame in samples(seed):
            guesses = {
                "referenceOnly": reference_only(frame),
                "v4": flow.assess_direction(frame).direction,
            }
            expected = replay._truth_direction(error)
            case = cases.setdefault(name, {})
            for arm, guess in guesses.items():
                counts = case.setdefault(arm, dict.fromkeys(METRICS, 0))
                counts["total"] += 1
                counts["decided"] += guess != "UNKNOWN"
                counts[_outcome(expected, guess)] += 1
    opposite = any(case["v4"]["opposite"] for case in cases.values())
    return {
        "schema": "equipment-ai-v4-direction-stress-1",
        "source": "SYNTHETIC_SNAPSHOTS",
        "fieldMode": "SHADOW",
        "promotionEligible": False,
        "gate": "FAIL" if opposite else "INCONCLUSIVE",
        "limitations": [
            "PAIRED_DEVELOPMENT_SEEDS",
            "NO_TIME_SERIES",
            "NO_BLIND_HOLDOUT",
        ],
        "seeds": list(SEEDS),
        "identicalPairs": len(SEEDS),
        "targetLpm": TARGET,
        "referenceBoundVerifiedExcept": ["unverified-pair"],
        "referenceBoundLpm": 0.02,
        "toleranceLpm": replay.v3.TOLERANCE_LPM,
        "sourceSha256Lf": {
            name: sha256(
                (replay.v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in SOURCES
        },
        "cases": cases,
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
