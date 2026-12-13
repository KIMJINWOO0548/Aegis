"""Paired, post-window profile replay. Only the scorer knows fault schedules."""

import argparse
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from aegis.flow_checks import ORDER, audit
from aegis.flow_profiles import LABELS, PROFILES, describe, resolve
from aegis.flow_residuals import DWELL_SAMPLES
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_direction as direction
from scripts import benchmark_equipment_residuals as replay
from scripts import benchmark_flow_checks as checks
from scripts.flow_check_observations import _finding, _trace

# Frozen synthetic challenge, distinct timing, duration, amplitude and noise.
# Not an independent plant, field holdout or training set.
VARIANTS = (
    (5107, 13, 0, 0.75, 1.5),
    (6251, 47, 35, 1.15, 2.5),
    (7879, 28, 79, 0.90, 1.75),
    (9311, 71, 12, 0.60, 3.0),
)
MODES = ("binary", "direction", "temporal")


def challenge():
    for seed, delay, early_end, scale, period in VARIANTS:
        start, end = v3.ONSET + delay, v3.END - early_end

        def fault(kind, value, start=start, end=end, scale=scale, period=period):
            return v3.Fault(kind, start, end, value * scale, period_seconds=period)

        high = fault(v3.SENSOR_BIAS, 1.8)
        low = fault(v3.SENSOR_BIAS, -1.8)
        loss = fault(v3.SUPPLY_LOSS, 45)
        swing = fault(v3.SUPPLY_OSCILLATION, 28)
        ramp = fault(v3.SENSOR_DRIFT, 0.29)
        load = fault(v3.DOWNSTREAM_LOAD, 0.58)
        # Expected *observable families*, not a process cause. None denotes
        # a negative control where a specific conclusion is not warranted.
        for name, expected, faults in (
            ("high", "OFFSET_HIGH", (high,)),
            ("low", "OFFSET_LOW", (low,)),
            ("rising", "RAMP_UP", (ramp,)),
            ("falling", "RAMP_DOWN", (fault(v3.SENSOR_DRIFT, -0.29),)),
            ("weak-rising", "RAMP_UP", (fault(v3.SENSOR_DRIFT, 0.035),)),
            ("weak-falling", "RAMP_DOWN", (fault(v3.SENSOR_DRIFT, -0.035),)),
            ("drop", "DROP", (loss,)),
            ("reversal", "ALTERNATING", (swing,)),
            ("high-and-loss", "OFFSET_HIGH+DROP", (high, loss)),
            ("low-and-loss", "OFFSET_LOW+DROP", (low, loss)),
            ("rise-and-reversal", "RAMP_UP+ALTERNATING", (ramp, swing)),
            ("load", "LOAD_HIGH", (load,)),
            ("load-reduction", "LOAD_LOW", (fault(v3.DOWNSTREAM_LOAD, -0.19),)),
            ("tracking-slow", "LOAD_HIGH+TRACKING", (load, fault(v3.VALVE_LAG, 2.5))),
            (
                "tracking-stuck",
                "LOAD_HIGH+TRACKING",
                (load, fault(v3.VALVE_STICTION, 13)),
            ),
            ("unlisted-pair", None, (low, load)),
            ("short-offset", None, (v3.Fault(v3.SENSOR_BIAS, start, start + 24, 0.9),)),
            (
                "sign-switch",
                None,
                (
                    v3.Fault(v3.SENSOR_BIAS, start, start + 90, 0.8),
                    v3.Fault(v3.SENSOR_BIAS, start + 90, end, -0.8),
                ),
            ),
            ("missing", None, (v3.Fault(v3.SENSOR_MISSING, start, end),)),
        ):
            yield v3.Case(name, v3.Scenario(faults=faults)), seed, expected
        for case in replay.CASES:
            if case.name in (
                "normal-steady",
                "normal-setpoint-up",
                "normal-setpoint-down",
            ):
                yield case, seed, "NONE"
            if case.name == "valve-lag-unexcited":
                yield case, seed, None


def _describe(trace):
    return {k: describe(k, trace) for k in ORDER}


def _record(item):
    return {
        "signature": item.signature,
        "positiveTicks": item.positive_ticks,
        "negativeTicks": item.negative_ticks,
        "delta": item.delta,
    }


def _signed(key, reading, profile):
    if reading.outcome != "PRESENT":
        return reading.outcome
    up = profile.positive_ticks >= DWELL_SAMPLES
    down = profile.negative_ticks >= DWELL_SAMPLES
    if key == "valve":
        return "TRACKING"
    if key == "supply":
        return "ALTERNATING" if up and down else "DROP" if down else "UNKNOWN"
    if up == down:
        return "UNKNOWN"
    if key == "meter":
        return "UP" if up else "DOWN"
    return "LOAD_HIGH" if up else "LOAD_LOW"


def _path(start, binary, profiles, order):
    def read(key):
        return binary[key].outcome

    direct = checks.review(start, read, order)
    automatic = []

    def cross_check(key):
        automatic.append(key)
        return read(key)

    audited = audit(direct["key"], cross_check)
    evidence = {mode: {} for mode in MODES}
    for key in direct["opened"] + automatic:
        evidence["binary"][key] = read(key)
        evidence["direction"][key] = _signed(key, binary[key], profiles[key])
        evidence["temporal"][key] = profiles[key].signature
    return {
        "opened": direct["opened"],
        "automatic": automatic,
        "audited": audited,
        **{
            mode: resolve(items, mode) if set(audited) <= set("01") else None
            for mode, items in evidence.items()
        },
    }


def _window_hash(trace):
    digest = sha256()
    for tick, rows in trace:
        digest.update(v3.canonical([tick, [asdict(item) for item in rows]]))
    return digest.hexdigest()


def _trial(case, seed, expected):
    trace = tuple(_trace(case.scenario, seed))
    raw = {k: _finding(trace, "r_" + k) for k in ORDER}
    eligibility = checks._eligibility(raw)
    profiles = _describe(trace)
    adaptive = _path(eligibility, raw, profiles, None)
    fixed = _path(eligibility, raw, profiles, checks.FIXED)
    return {
        "case": case.name,
        "seed": seed,
        "expected": expected,
        "windowSha256": _window_hash(trace),
        "initialKey": eligibility,
        "adaptive": adaptive,
        "fixed": fixed,
        "responses": {k: p.signature for k, p in profiles.items()},
    }


def _summary(cases, mode, policy):
    counts = {"correct": 0, "wrong": 0, "unresolved": 0}
    scored = []
    for row in cases:
        path = row[policy]
        guess = path[mode]
        verdict = (
            "unresolved"
            if guess is None
            else "correct"
            if guess == row["expected"]
            else "wrong"
        )
        counts[verdict] += 1
        scored.append(
            len(path["opened"]) + len(path["automatic"])
            if verdict == "correct"
            else len(ORDER)
        )
    return {
        **counts,
        "medianChecks": median(scored),
        "opened": sum(len(r[policy]["opened"]) for r in cases),
        "automatic": sum(len(r[policy]["automatic"]) for r in cases),
    }


def build_report():
    public = []
    for case in replay.CASES:
        for seed in v3.SEEDS:
            trace = tuple(_trace(case.scenario, seed))
            features = _describe(trace)
            raw = {k: _finding(trace, "r_" + k) for k in ORDER}
            reviewed = _path(checks._eligibility(raw), raw, features, None)
            public.append(
                {
                    "case": case.name,
                    "seed": seed,
                    "windowSha256": _window_hash(trace),
                    "match": reviewed["temporal"],
                    "findings": {k: _record(p) for k, p in features.items()},
                }
            )
    cases = [_trial(*args) for args in challenge()]
    scored = [c for c in cases if c["expected"] is not None]
    controls = [c for c in cases if c["expected"] is None]
    sources = (
        *checks.SOURCES,
        "scripts/flow_check_observations.py",
        "src/aegis/residual_window.py",
        "src/aegis/flow_profiles.py",
        "scripts/benchmark_flow_profiles.py",
    )
    return {
        "schema": "equipment-ai-v4-flow-profiles-1",
        "mode": "SHADOW",
        "source": "SIMULATOR",
        "promotionEligible": False,
        "hz": v3.HERTZ,
        "startTick": v3.ONSET,
        "endTickExclusive": v3.END,
        "sourceSha256Lf": {
            name: sha256(
                (v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in sources
        },
        "order": list(ORDER),
        "labels": LABELS,
        "profiles": [
            {
                "id": name,
                "label": " + ".join(
                    LABELS[r] for r in required.values() if r != "ABSENT"
                )
                or "지속 이탈 없음",
                "requires": required,
            }
            for name, required in PROFILES.items()
        ],
        "runs": public,
        "validation": {
            "total": len(scored),
            "cases": cases,
            **{mode: _summary(scored, mode, "adaptive") for mode in MODES},
            "fixed": {mode: _summary(scored, mode, "fixed") for mode in MODES},
            "controls": {
                "total": len(controls),
                "distinctWindows": len({row["windowSha256"] for row in controls}),
                **{
                    mode + "Accepted": sum(
                        row["adaptive"][mode] is not None for row in controls
                    )
                    for mode in MODES
                },
            },
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new file")
    direction.write_report(args.report, build_report())


if __name__ == "__main__":
    main()
