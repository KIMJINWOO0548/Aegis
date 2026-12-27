"""Offline sensitivity of a SHADOW review to an unreliable reference meter.

Change observations only. The plant is run once per scenario/seed, never
stepped with feedback from any review. Isolated travel evidence cannot form
a work order or replace a full profile.
"""

import argparse
import json
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from aegis.flow_checks import ORDER, OUTCOMES
from aegis.flow_direction import REFERENCE_BOUND_LPM, FlowFrame, Reading, _valid
from aegis.flow_profiles import PROFILES, Profile, describe
from aegis.flow_residuals import FlowResidualMonitor
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_direction as direction
from scripts import benchmark_equipment_residuals as replay
from scripts import benchmark_flow_checks as checks
from scripts import benchmark_flow_profiles as profiles
from scripts.flow_check_observations import Finding, _finding

REF_CASES = ("rename", "one-bad", "missing", "bad", "stuck", "high", "low")
CONTROLS = ("feedback-bad", "feedback-alias")
TRANSPORT = ("stale", "restamped")
NORMAL = {"normal-steady", "normal-setpoint-up", "normal-setpoint-down"}
LAG_TICKS = 6
ARMS = ("original", "alternate", *REF_CASES, *CONTROLS)
MID = (v3.ONSET + v3.END) // 2
BIAS = 0.40
TARGETS = {"valve-lag", "valve-stiction"}
FROZEN_CHECKS = "docs/evidence/equipment-ai-v4-flow-checks.json"
FROZEN_PROFILES = "docs/evidence/equipment-ai-v4-flow-profiles.json"


@dataclass(frozen=True)
class Sample:
    frame: FlowFrame
    supply: Reading
    command: Reading
    feedback: Reading


@dataclass(frozen=True)
class Review:
    profile: str | None
    raw: dict[str, Finding]
    features: dict[str, Profile]
    isolated: str
    # None means no residual. False means a residual without a motion opportunity.
    available: tuple[bool | None, ...]
    digest: str | None
    first_hold: tuple[int, str] | None


def record(case, seed):
    """Sensor adapter. The separate truth tuple is for scoring measurement error."""
    config = v3.PLANT
    if case.name == "valve-lag-unexcited":
        config = replace(config, sensor_noise_scale=0.0)
    plant = v3.VirtualPlant(case.scenario, config=config, seed=seed)
    approvals = replay.APPROVALS.get(case.name, ())
    previous = plant.current.signal("setpointFlowLpm").value
    changed = None
    originals, alternatives, truth = [], [], []
    for tick in range(v3.END):
        published = plant.current
        target = published.signal("setpointFlowLpm").value
        if target != previous:
            changed, previous = tick, target
        frame = direction._observations(plant, seed, changed, approvals)
        sample = Sample(
            frame,
            replay._reading(published, "supplyPressureKpa"),
            replay._reading(published, "valveCommandPct"),
            replay._reading(published, "valveFeedbackPct"),
        )
        originals.append(sample)
        flow = plant.truth.actual_flow_lpm
        truth.append(flow)
        noise = direction._noise(seed, "secondReferenceLpm", tick, REFERENCE_BOUND_LPM)
        other = replace(
            frame.reference, source="second-reference", value=max(0.0, flow + noise)
        )
        alternatives.append(replace(sample, frame=replace(frame, reference=other)))
        plant.step()
    return tuple(originals), tuple(alternatives), tuple(truth)


def perturb(samples, arm):
    """Same warmup and same alternate sensor for all paired conditions."""
    if arm not in (*REF_CASES, *CONTROLS, *TRANSPORT):
        raise ValueError("Unknown sensitivity condition")
    rows = list(samples)
    for tick in range(v3.ONSET, v3.END):
        sample = samples[tick]
        if arm in TRANSPORT:
            feedback = samples[tick - LAG_TICKS].feedback
            if arm == "restamped":
                feedback = replace(feedback, tick=tick)
            rows[tick] = replace(sample, feedback=feedback)
            continue
        if arm in CONTROLS:
            bad = (
                replace(sample.feedback, quality="BAD")
                if arm == "feedback-bad"
                else replace(
                    sample.feedback, source=sample.command.source.upper() + " "
                )
            )
            rows[tick] = replace(sample, feedback=bad)
            continue
        ref = sample.frame.reference
        if arm == "rename" and tick >= MID:
            ref = replace(ref, source="renamed-reference")
        elif arm == "bad" or (arm == "one-bad" and tick == MID):
            ref = replace(ref, quality="BAD")
        elif arm == "missing":
            ref = None
        elif arm == "stuck":
            ref = replace(ref, value=samples[v3.ONSET - 1].frame.reference.value)
        elif arm in ("high", "low"):
            ref = replace(
                ref, value=max(0.0, ref.value + (BIAS if arm == "high" else -BIAS))
            )
        else:
            continue
        rows[tick] = replace(sample, frame=replace(sample.frame, reference=ref))
    return tuple(rows)


def isolated_valve(pairs, *, start_tick=0):
    """Diagnostic control using the exact valve formula and no other channels."""
    monitor = FlowResidualMonitor()
    previous = None
    trace = []
    if not 0 <= start_tick < v3.ONSET or len(pairs) != v3.END - start_tick:
        return "UNKNOWN"
    for tick, (command, feedback) in enumerate(pairs, start=start_tick):
        if (
            not _valid(command, tick, "%")
            or not _valid(feedback, tick, "%")
            or command.value > 100
            or feedback.value > 100.06
        ):
            return "UNKNOWN"
        sources = tuple(
            r.source.strip().casefold() if isinstance(r.source, str) else ""
            for r in (command, feedback)
        )
        if (
            not all(sources)
            or len(set(sources)) != 2
            or (previous and previous != sources)
        ):
            return "UNKNOWN"
        previous = sources
        row = monitor._valve(command.value, feedback.value)
        if tick >= v3.ONSET:
            trace.append((tick, (row,)))
    return describe("valve", trace).signature


def aligned_valve(commands, arrivals, as_of):
    """Test-only, one frozen run. No fallback to original feedback or future rows."""
    if type(as_of) is not int:
        return "UNKNOWN"
    by_tick = {}
    for arrival, reading in arrivals:
        if type(arrival) is not int:
            return "UNKNOWN"
        if arrival > as_of:
            continue
        if not isinstance(reading, Reading):
            return "UNKNOWN"
        tick = reading.tick
        if (
            type(tick) is not int
            or not 0 <= tick < v3.END
            or tick in by_tick
            or not 0 <= arrival - tick <= LAG_TICKS
        ):
            return "UNKNOWN"
        by_tick[tick] = reading
    if len(by_tick) != v3.END or len(commands) != v3.END:
        return "UNKNOWN"
    return isolated_valve([(cmd, by_tick[i]) for i, cmd in enumerate(commands)])


def _alignment(samples, control):
    # A separate fixed-delay experiment, without reusing any feedback sample.
    commands = [s.command for s in samples]
    arrivals = [(s.frame.tick + LAG_TICKS, s.feedback) for s in samples]
    cutoff = v3.END - 1
    received = [(commands[t], replace(f, tick=t)) for t, f in arrivals if t <= cutoff]
    return {
        "clean": control.isolated,
        "shortWarmup": isolated_valve(
            [(s.command, s.feedback) for s in samples[LAG_TICKS:]], start_tick=LAG_TICKS
        ),
        "arrivalClock": isolated_valve(received, start_tick=LAG_TICKS),
        "beforeDeadline": aligned_valve(commands, arrivals, cutoff),
        "acquisitionClock": aligned_valve(commands, arrivals, cutoff + LAG_TICKS),
    }


def evaluate(samples, *, digest=False):
    """Run the registered binary review, then the stricter full-window profiles."""
    monitor = FlowResidualMonitor()
    trace = []
    first_hold = None
    for row in samples:
        result = monitor.accept(
            row.frame, supply=row.supply, command=row.command, feedback=row.feedback
        )
        if row.frame.tick >= v3.ONSET:
            if first_hold is None and not result.evidence:
                first_hold = (row.frame.tick, result.reason)
            trace.append((row.frame.tick, result.evidence))
    raw = {name: _finding(trace, "r_" + name) for name in ORDER}
    features = profiles._describe(trace)
    path = profiles._path(checks._eligibility(raw), raw, features, None)
    return Review(
        path["temporal"],
        raw,
        features,
        isolated_valve([(s.command, s.feedback) for s in samples]),
        tuple(
            next((r.observable for r in evidence if r.feature == "r_valve"), None)
            for _, evidence in trace
        ),
        profiles._window_hash(trace) if digest else None,
        first_hold,
    )


def compare(control, result, samples, truth):
    pairs = tuple(zip(control.available, result.available, strict=True))
    valid = outside = 0
    for sample, actual in zip(samples[v3.ONSET :], truth[v3.ONSET :], strict=True):
        ref = sample.frame.reference
        if _valid(ref, sample.frame.tick, "L/min"):
            valid += 1
            outside += abs(ref.value - actual) > REFERENCE_BOUND_LPM + 1e-9
    return {
        "profile": result.profile,
        "firstHold": None
        if result.first_hold is None
        else {"tick": result.first_hold[0], "reason": result.first_hold[1]},
        "key": "".join(OUTCOMES[result.raw[k].outcome] for k in ORDER),
        "signatures": {k: result.features[k].signature for k in ORDER},
        "isolated": result.isolated,
        "validReferenceTicks": valid,
        "outOfBounds": outside,
        "observable": result.available.count(True),
        "blocked": sum(a is True and b is None for a, b in pairs),
        "lostOpportunity": sum(a is True and b is False for a, b in pairs),
        "newOpportunity": sum(a is not True and b is True for a, b in pairs),
    }


def _summarize(runs, arm):
    rows = [run["arms"][arm] for run in runs]
    baseline = "original" if arm in ("original", "alternate") else "alternate"
    controls = [run["arms"][baseline] for run in runs]
    codes = {v: k for k, v in OUTCOMES.items()}

    def binary(row, key):
        return codes[row["key"][ORDER.index(key)]]

    def changes(read):
        return {
            k: dict(
                Counter(
                    read(a, k) + "->" + read(b, k)
                    for a, b in zip(controls, rows, strict=True)
                )
            )
            for k in ORDER
        }

    targets = [run["case"] in TARGETS for run in runs]
    drafts = [r["profile"] for r in rows if r["profile"] not in (None, "NONE")]
    return {
        "comparedWith": baseline,
        "drafts": len(drafts),
        "draftItems": {
            name: sum(PROFILES[p][name] != "ABSENT" for p in drafts) for name in ORDER
        },
        "normal": sum(r["profile"] == "NONE" for r in rows),
        "unresolved": sum(r["profile"] is None for r in rows),
        "binary": dict(Counter(binary(r, "valve") for r in rows)),
        "binaryChanges": changes(binary),
        "signatureChanges": changes(lambda row, k: row["signatures"][k]),
        "tracking": sum(r["signatures"]["valve"] == "TRACKING" for r in rows),
        "isolatedUnknown": sum(r["isolated"] == "UNKNOWN" for r in rows),
        "isolatedTargets": sum(
            t and r["isolated"] == "TRACKING"
            for t, r in zip(targets, rows, strict=True)
        ),
        "isolatedOtherHits": sum(
            not t and r["isolated"] == "TRACKING"
            for t, r in zip(targets, rows, strict=True)
        ),
        **{
            key: sum(r[key] for r in rows)
            for key in (
                "observable",
                "blocked",
                "lostOpportunity",
                "newOpportunity",
                "outOfBounds",
                "validReferenceTicks",
            )
        },
    }


def _verify(runs, file, render):
    catalog = json.loads((v3.ROOT / file).read_text(encoding="utf-8"))["runs"]
    frozen = [(r["case"], r["seed"], r["findings"]) for r in catalog]
    actual = [(case, seed, render(review)) for case, seed, review in runs]
    if actual != frozen:
        raise ValueError(f"Original readings do not match {file}")
    return catalog


def build_report():
    runs = []
    transport = []
    alignment = []
    originals = []
    for case in replay.CASES:
        for seed in v3.SEEDS:
            original, alternate, truth = record(case, seed)
            source = evaluate(original, digest=True)
            originals.append((case.name, seed, source))
            control = evaluate(alternate)
            arms = {
                "original": compare(source, source, original, truth),
                "alternate": compare(source, control, alternate, truth),
            }
            for arm in (*REF_CASES, *CONTROLS):
                changed = perturb(alternate, arm)
                arms[arm] = compare(control, evaluate(changed), changed, truth)
            # Post-hoc controls. Do not add these to the original denominators.
            if case.name in NORMAL:
                pair = {
                    "case": case.name,
                    "seed": seed,
                    "clean": compare(control, control, alternate, truth),
                }
                for arm in TRANSPORT:
                    changed = perturb(alternate, arm)
                    pair[arm] = compare(control, evaluate(changed), changed, truth)
                transport.append(pair)
            if case.name in NORMAL | TARGETS:
                alignment.append(
                    {"case": case.name, "seed": seed, **_alignment(alternate, control)}
                )
            runs.append(
                {
                    "case": case.name,
                    "seed": seed,
                    "windowSha256": source.digest,
                    "arms": arms,
                }
            )
    _verify(
        originals, FROZEN_CHECKS, lambda r: {k: checks._record(r.raw[k]) for k in ORDER}
    )
    expected = _verify(
        originals,
        FROZEN_PROFILES,
        lambda r: {k: profiles._record(r.features[k]) for k in ORDER},
    )
    actual = [
        (r["case"], r["seed"], r["windowSha256"], r["arms"]["original"]["profile"])
        for r in runs
    ]
    frozen = [(r["case"], r["seed"], r["windowSha256"], r["match"]) for r in expected]
    if actual != frozen:
        raise ValueError(
            "Original evidence does not reproduce the frozen profile catalogue"
        )
    return {
        "schema": "reference-sensitivity-1",
        "mode": "SHADOW",
        "source": "SIMULATOR",
        "promotionEligible": False,
        "hz": v3.HERTZ,
        "startTick": v3.ONSET,
        "endTickExclusive": v3.END,
        "changeTick": MID,
        "biasLpm": BIAS,
        "boundLpm": REFERENCE_BOUND_LPM,
        "keyOrder": list(ORDER),
        "outcomes": OUTCOMES,
        "lagTicks": LAG_TICKS,
        "transport": transport,
        "alignment": alignment,
        "sourceSha256Lf": {
            name: sha256(
                (v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in (
                *checks.SOURCES,
                "src/aegis/residual_window.py",
                "src/aegis/flow_profiles.py",
                "scripts/benchmark_flow_profiles.py",
                "scripts/benchmark_flow_reference.py",
                FROZEN_CHECKS,
                FROZEN_PROFILES,
            )
        },
        "summary": {arm: _summarize(runs, arm) for arm in ARMS},
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path. Existing files are never overwritten.")
    direction.write_report(args.report, build_report())


if __name__ == "__main__":
    main()
