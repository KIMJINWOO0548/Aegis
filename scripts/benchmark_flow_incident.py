"""Counterfactual incident linkage on a single synthetic 60 Hz template."""

import argparse
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

from aegis.flow_incident import FollowUp, Incident, Intervention, assess_incident
from aegis.flow_recovery import (
    DEADLINE_TICKS,
    HZ,
    Context,
    Evidence,
    Window,
    assess_recovery,
)
from scripts.benchmark_equipment_direction import write_report

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    "scripts/benchmark_flow_incident.py",
    "src/aegis/flow_incident.py",
    "src/aegis/flow_recovery.py",
    "src/aegis/flow_direction.py",
)


def _template():
    context = Context("AUTO", "R1", "NOMINAL", 10.0)
    # Hash the pre-intervention readings as tick and milli-L/min in ASCII.
    before = "".join(
        f"{tick},{10000 if tick < 3 * HZ else 9400}\n" for tick in range(10 * HZ)
    )
    incident = Incident(
        "lab-a",
        "run-1",
        "event-1",
        sha256(before.encode("ascii")).hexdigest(),
        10 * HZ,
        context,
    )
    work = Intervention(incident, "visit-1", 20 * HZ, confirmed=True)
    samples = (10.0, 10.04, 9.96) * (75 * HZ // 3)
    windows = tuple(
        Window(f"cycle-{i}", i * 5 * 60 * HZ, context, samples) for i in range(4)
    )
    evidence = Evidence(
        context,
        windows[0],
        windows[1:],
        observed_until_tick=DEADLINE_TICKS,
        action_confirmed=True,
        measurement_independent=True,
        control_normal=True,
        cause_cleared=True,
        product_ok=True,
        neighbors_ok=True,
    )
    return incident, work, FollowUp(incident, "visit-1", 20 * HZ, evidence)


def _cases(incident, work, after):
    # Expected states are fixed before calling either assessment.
    yield "complete", "VERIFIED", (work,), (after,)
    for name, expected, change in (
        ("recurrence", "RECURRENT", {"recurrence_ticks": (21 * 60 * HZ,)}),
        ("too-early", "INCONCLUSIVE", {"observed_until_tick": DEADLINE_TICKS - 1}),
        ("shared-meter", "INCONCLUSIVE", {"measurement_independent": False}),
    ):
        altered = replace(after, evidence=replace(after.evidence, **change))
        yield name, expected, (work,), (altered,)

    for name, change in (
        ("other-asset", {"asset_id": "lab-b"}),
        ("other-run", {"run_id": "run-2"}),
        ("other-incident", {"incident_id": "event-2"}),
        ("other-window", {"window_sha256": sha256(b"other").hexdigest()}),
    ):
        altered = replace(after, incident=replace(incident, **change))
        yield name, "BLOCKED", (work,), (altered,)

    yield "other-work", "BLOCKED", (work,), (replace(after, work_id="visit-2"),)
    yield (
        "wrong-origin",
        "BLOCKED",
        (work,),
        (replace(after, origin_tick=after.origin_tick + 1),),
    )
    early_tick = incident.end_tick_exclusive - 1
    yield (
        "overlap",
        "BLOCKED",
        (replace(work, completed_tick=early_tick),),
        (replace(after, origin_tick=early_tick),),
    )
    yield "unconfirmed-work", "BLOCKED", (replace(work, confirmed=False),), (after,)
    yield "no-work", "BLOCKED", (), (after,)
    yield "two-work-records", "BLOCKED", (work, work), (after,)
    yield "no-observation", "BLOCKED", (work,), ()
    yield "two-observations", "BLOCKED", (work,), (after, after)


def build_report():
    incident, work, after = _template()
    rows = []
    for name, expected, interventions, observations in _cases(incident, work, after):
        linked = assess_incident(incident, interventions, observations)
        result = linked.assessment
        observation_only = (
            assess_recovery(observations[0].evidence).state
            if len(observations) == 1
            else None
        )
        rows.append(
            {
                "case": name,
                "expected": expected,
                "observationOnly": observation_only,
                "linked": result.state if result else "BLOCKED",
                "blockedReason": linked.blocked_reason,
                "recurrenceTick": result.recurrence_tick if result else None,
            }
        )
    paired = [row for row in rows if row["observationOnly"] is not None]

    def misattributed(key):
        return sum(
            row[key] == "VERIFIED" and row["expected"] != "VERIFIED" for row in paired
        )

    return {
        "schema": "incident-link-benchmark-1",
        "hz": HZ,
        "mode": "SHADOW",
        "source": "SYNTHETIC_COUNTEREXAMPLES",
        "promotionEligible": False,
        "template": asdict(incident),
        "sourceSha256Lf": {
            name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in SOURCES
        },
        "runs": rows,
        "summary": {
            "total": len(rows),
            "paired": len(paired),
            "blocked": sum(row["linked"] == "BLOCKED" for row in rows),
            "observationOnlyMisattributions": misattributed("observationOnly"),
            "linkedMisattributions": misattributed("linked"),
            "missedVerified": sum(
                row["expected"] == "VERIFIED" and row["linked"] != "VERIFIED"
                for row in rows
            ),
            "missedRecurrences": sum(
                row["expected"] == "RECURRENT" and row["linked"] != "RECURRENT"
                for row in rows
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
