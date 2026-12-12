"""Synthetic evidence after an independently logged action. Offline SHADOW only."""

import argparse
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from aegis.flow_direction import TOLERANCE_LPM
from aegis.flow_recovery import (
    DEADLINE_TICKS,
    FOLLOWUPS,
    HZ,
    MIN_QUALITY_PCT,
    STABLE_TICKS,
    Context,
    Evidence,
    Window,
    assess_recovery,
)
from scripts.benchmark_equipment_direction import write_report

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    "scripts/benchmark_flow_recovery.py",
    "src/aegis/flow_recovery.py",
    "src/aegis/flow_direction.py",
)


def cases():
    """Freeze labels independently of the evaluator. Time zero is the external record."""
    context = Context("AUTO", "R1", "NOMINAL", 10.0)
    stable = (10.0, 10.04, 9.96) * (75 * HZ // 3)
    initial = Window("initial", 0, context, (9.4,) * (10 * HZ) + stable[10 * HZ :])
    c1, c2, c3, c4 = (
        Window(f"C{i}", i * 300 * HZ, context, stable) for i in range(1, 5)
    )
    base = Evidence(
        context,
        initial,
        (c1, c2, c3),
        observed_until_tick=1800 * HZ,
        action_confirmed=True,
        measurement_independent=True,
        control_normal=True,
        cause_cleared=True,
        product_ok=True,
        neighbors_ok=True,
    )
    yield "verified", "VERIFIED", base

    # Confirmation comes from the external log, not the observed flow deviation.
    recurrent = replace(
        c4,
        samples=stable[: 60 * HZ] + (9.4,) * (15 * HZ),
        recurrence_tick=c4.start_tick + 60 * HZ,
    )
    later = replace(base, cycles=(*base.cycles, recurrent))
    yield "recurring-extra", "RECURRENT", later
    missing = len(stable) // 10
    poor = replace(c1, samples=(None,) * missing + stable[missing:])
    yield "poor-first", "INCONCLUSIVE", replace(base, cycles=(poor, c2, c3, c4))

    for name, changed in (
        ("no-load", replace(context, load_band="NO_LOAD")),
        ("changed-setpoint", replace(context, target_lpm=8.0)),
    ):
        cycles = tuple(
            replace(c, context=changed, samples=(changed.target_lpm,) * len(stable))
            for c in base.cycles
        )
        yield name, "INCONCLUSIVE", replace(base, cycles=cycles)

    gap = replace(c1, gap_ticks=(c1.start_tick + 3 * HZ,))
    yield "gap", "INCONCLUSIVE", replace(base, cycles=(gap, c2, c3))
    brief = replace(initial, samples=stable[: 5 * HZ] + (9.4,) * (70 * HZ))
    yield "transient", "INCONCLUSIVE", replace(base, initial=brief)
    late = replace(c1, samples=stable[: 70 * HZ] + (10.6,) * (5 * HZ))
    yield "late-deviation", "INCONCLUSIVE", replace(base, cycles=(late, c2, c3))

    for name, flag in (
        ("missing-action", "action_confirmed"),
        ("dependent-meter", "measurement_independent"),
        ("control-abnormal", "control_normal"),
        ("cause-unresolved", "cause_cleared"),
        ("product-unknown", "product_ok"),
        ("neighbor-impact", "neighbors_ok"),
    ):
        yield name, "INCONCLUSIVE", replace(base, **{flag: False})
    yield "incomplete", "INCONCLUSIVE", replace(base, observed_until_tick=1200 * HZ)
    crossing = replace(c3, start_tick=1770 * HZ)
    yield "deadline-crossing", "INCONCLUSIVE", replace(base, cycles=(c1, c2, crossing))
    partial = replace(later, product_ok=False, observed_until_tick=1275 * HZ)
    yield "recurring-partial", "RECURRENT", partial


def _run(name, expected, evidence):
    result = assess_recovery(evidence)
    return {
        "case": name,
        "expected": expected,
        "state": result.state,
        "reasons": list(result.reasons),
        "selected": list(result.selected),
        "observedTicks": min(evidence.observed_until_tick, DEADLINE_TICKS),
        "recurrenceTick": result.recurrence_tick,
        "windows": [
            {
                "id": window.cycle_id,
                "role": window.role,
                "qualityRatio": window.quality_ratio,
                "longestStableTicks": window.longest_stable_ticks,
                "reasons": list(window.reasons),
            }
            for window in result.windows
        ],
    }


def build_report():
    runs = [_run(*case) for case in cases()]
    return {
        "schema": "equipment-ai-v4-flow-recovery-1",
        "hz": HZ,
        "deadlineTicks": DEADLINE_TICKS,
        "criteria": {
            "stableTicks": STABLE_TICKS,
            "minQualityPct": MIN_QUALITY_PCT,
            "followups": FOLLOWUPS,
            "toleranceLpm": TOLERANCE_LPM,
        },
        "mode": "SHADOW",
        "source": "SYNTHETIC_EVIDENCE",
        "promotionEligible": False,
        "sourceSha256Lf": {
            name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in SOURCES
        },
        "runs": runs,
        "summary": {
            "total": len(runs),
            "verified": sum(r["state"] == "VERIFIED" for r in runs),
            "inconclusive": sum(r["state"] == "INCONCLUSIVE" for r in runs),
            "recurrent": sum(r["state"] == "RECURRENT" for r in runs),
            "falseClosures": sum(
                r["state"] == "VERIFIED" and r["expected"] != "VERIFIED" for r in runs
            ),
            "missedVerified": sum(
                r["state"] != "VERIFIED" and r["expected"] == "VERIFIED" for r in runs
            ),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        write_report(args.report, build_report())
    except FileExistsError:
        parser.error("Choose a new path. Existing reports are never overwritten.")


if __name__ == "__main__":
    main()
