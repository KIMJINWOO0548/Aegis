"""Offline counterexamples for attributing recovery and recurrence to an incident.

The incident identity is trusted. Neither assessment function gets a label,
an independent receipt, or a separate copy of the original follow-up.
"""

import argparse
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from aegis.flow_incident import FollowUp, Intervention, assess_incident
from aegis.flow_recovery import HZ, assess_recovery
from scripts.benchmark_equipment_direction import write_report
from scripts.benchmark_flow_incident import ROOT, SOURCES, _template

END = 1800 * HZ
LATE = 1260 * HZ
EARLIER = 1140 * HZ
WITNESSES = ("WINDOW_SOURCE", "WORK_CLOCK", "RECURRENCE_LOG", "MEASUREMENTS")


@dataclass(frozen=True)
class Receipt:
    owner: Intervention
    cycle_id: str
    start: int
    end: int


@dataclass(frozen=True)
class Bundle:
    work: Intervention
    after: FollowUp
    receipts: tuple[Receipt, ...]


@dataclass(frozen=True)
class Case:
    name: str
    group: str
    original: Bundle
    presented: Bundle
    reference: str
    tick: int | None = None


def _record(work, evidence):
    origin = work.completed_tick
    receipts = tuple(
        Receipt(
            work,
            w.cycle_id,
            origin + w.start_tick,
            origin + w.start_tick + len(w.samples),
        )
        for w in (evidence.initial, *evidence.cycles)
    )
    return Bundle(
        work, FollowUp(work.incident, work.work_id, origin, evidence), receipts
    )


def _splice(target, donor, dest, source):
    """Copy a complete cycle under the destination label, retaining its real receipt."""
    evidence = target.after.evidence
    windows = list(evidence.cycles)
    slot = windows[dest]
    windows[dest] = replace(
        donor.after.evidence.cycles[source],
        cycle_id=slot.cycle_id,
        start_tick=slot.start_tick,
    )
    receipts = list(target.receipts)
    # Receipt 0 is the initial observation, not a follow-up cycle.
    receipts[dest + 1] = donor.receipts[source + 1]
    after = replace(target.after, evidence=replace(evidence, cycles=tuple(windows)))
    return Bundle(target.work, after, tuple(receipts))


def cases():
    incident, work, after = _template()
    first, second, third = after.evidence.cycles
    extra = replace(first, cycle_id="cycle-4", start_tick=1200 * HZ)
    base = replace(after.evidence, cycles=(first, second, third, extra))
    normal = _record(work, base)
    late = _record(
        work,
        replace(base, cycles=(*base.cycles[:3], replace(extra, recurrence_tick=LATE))),
    )
    last = _record(work, replace(base, recurrence_ticks=(END - 1,)))
    short = _record(work, replace(base, observed_until_tick=END - 1))
    fragments = tuple(replace(c, samples=c.samples[: 30 * HZ]) for c in (first, second))
    controls = (
        ("complete", normal, "VERIFIED", None),
        ("extra-recurrence", late, "RECURRENT", LATE),
        ("deadline-last", last, "RECURRENT", END - 1),
        (
            "deadline-exact",
            _record(work, replace(base, recurrence_ticks=(END,))),
            "VERIFIED",
            None,
        ),
        ("incomplete", short, "INCONCLUSIVE", None),
        (
            "early-confirmation",
            _record(work, replace(late.after.evidence, observed_until_tick=LATE + 1)),
            "RECURRENT",
            LATE,
        ),
        (
            "short-cycles",
            _record(work, replace(base, cycles=(*fragments, third, extra))),
            "INCONCLUSIVE",
            None,
        ),
        (
            "multiple-confirmations",
            _record(
                work, replace(late.after.evidence, recurrence_ticks=(LATE, EARLIER))
            ),
            "RECURRENT",
            EARLIER,
        ),
    )
    for name, record, label, tick in controls:
        yield Case(name, "control", record, record, label, tick)

    others = {
        "asset": replace(work, incident=replace(incident, asset_id="lab-b")),
        "run": replace(work, incident=replace(incident, run_id="run-2")),
        "incident": replace(work, incident=replace(incident, incident_id="event-2")),
        "work": replace(work, work_id="visit-2"),
    }
    for name, other in {
        **others,
        "origin": replace(work, completed_tick=work.completed_tick + 1),
    }.items():
        donor = _record(other, late.after.evidence)
        yield Case(
            f"header-{name}", "header", normal, replace(donor, work=work), "VERIFIED"
        )

    # Same numeric signal, local cycle ID and time, independently recorded owners.
    for name, other in others.items():
        yield Case(
            f"window-{name}",
            "internal",
            normal,
            _splice(normal, _record(other, base), 1, 1),
            "VERIFIED",
        )
    yield Case(
        "window-reuse", "internal", normal, _splice(normal, normal, 1, 0), "VERIFIED"
    )
    shifted = replace(work, completed_tick=work.completed_tick + 1)
    moved = replace(
        normal,
        work=shifted,
        after=replace(normal.after, origin_tick=shifted.completed_tick),
    )
    yield Case("shift-origin", "internal", normal, moved, "VERIFIED")
    yield Case("pad-horizon", "internal", short, normal, "INCONCLUSIVE")
    yield Case(
        "erase-cycle", "internal", late, _splice(late, normal, 3, 3), "RECURRENT", LATE
    )
    yield Case(
        "insert-cycle", "internal", normal, _splice(normal, late, 3, 3), "VERIFIED"
    )
    yield Case("erase-log", "internal", last, normal, "RECURRENT", END - 1)
    yield Case("insert-log", "internal", normal, last, "VERIFIED")
    moved_log = _record(work, replace(base, recurrence_ticks=(END - 2,)))
    yield Case("move-log", "internal", last, moved_log, "RECURRENT", END - 1)
    missing = len(first.samples) // 10
    poor = replace(first, samples=(None,) * missing + first.samples[missing:])
    degraded = _record(work, replace(base, cycles=(poor, second, third, extra)))
    yield Case(
        "mask-quality",
        "internal",
        degraded,
        _splice(degraded, normal, 0, 0),
        "INCONCLUSIVE",
    )


def _witnesses(record):
    """Project the frozen fixture only. No decision, class, or case ID is an input."""
    after = record.after
    evidence = after.evidence
    origin = after.origin_tick
    windows = (evidence.initial, *evidence.cycles)
    return {
        "WINDOW_SOURCE": record.receipts,
        "WORK_CLOCK": (
            record.work.completed_tick,
            origin,
            origin + evidence.observed_until_tick,
        ),
        "RECURRENCE_LOG": (
            tuple(sorted(origin + tick for tick in evidence.recurrence_ticks)),
            tuple(
                (w.cycle_id, origin + w.recurrence_tick)
                for w in windows
                if w.recurrence_tick is not None
            ),
        ),
        "MEASUREMENTS": tuple((w.context, w.samples, w.gap_ticks) for w in windows),
    }


def _score(case):
    ref, sent = case.original, case.presented
    work, after = sent.work, sent.after
    link = assess_incident(ref.work.incident, (work,), (after,))
    result = link.assessment
    tick = result.recurrence_tick if result else None
    original, presented = _witnesses(ref), _witnesses(sent)
    return {
        "case": case.name,
        "group": case.group,
        "reference": case.reference,
        "referenceTick": case.tick,
        "referenceAbsoluteTick": None
        if case.tick is None
        else ref.work.completed_tick + case.tick,
        "sourceEnd": ref.after.origin_tick + ref.after.evidence.observed_until_tick,
        "claimedEnd": after.origin_tick + after.evidence.observed_until_tick,
        "sameVisibleInput": work == ref.work and after == ref.after,
        "witnessDifferences": [
            key for key in WITNESSES if original[key] != presented[key]
        ],
        "changedReceipts": [
            i
            for i, (a, b) in enumerate(zip(ref.receipts, sent.receipts, strict=True))
            if a != b
        ],
        "expected": case.reference if case.group == "control" else "BLOCKED",
        "observationOnly": assess_recovery(after.evidence).state,
        "linked": result.state if result else "BLOCKED",
        "earliestTick": tick,
        "earliestAbsoluteTick": None if tick is None else after.origin_tick + tick,
        "blockedReason": link.blocked_reason,
    }


def build_report():
    rows = [_score(case) for case in cases()]
    controls = [r for r in rows if r["group"] == "control"]
    changed = [r for r in rows if r["group"] != "control"]
    internal = [set(r["witnessDifferences"]) for r in rows if r["group"] == "internal"]
    accepted = [r for r in changed if r["linked"] != "BLOCKED"]
    return {
        "schema": "incident-source-audit-1",
        "mode": "SHADOW",
        "source": "SYNTHETIC_COUNTEREXAMPLES",
        "promotionEligible": False,
        "hz": HZ,
        "sourceSha256Lf": {
            name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in (*SOURCES, "scripts/benchmark_flow_incident_sources.py")
        },
        "runs": rows,
        "summary": {
            "total": len(rows),
            "controls": len(controls),
            "controlMatches": sum(
                r["linked"] == r["expected"]
                and r["referenceTick"] == r["earliestTick"]
                and r["referenceAbsoluteTick"] == r["earliestAbsoluteTick"]
                for r in controls
            ),
            "changed": len(changed),
            "quarantined": len(changed) - len(accepted),
            "unsupportedRecovery": sum(r["linked"] == "VERIFIED" for r in accepted),
            "incorrectRecovery": sum(
                r["linked"] == "VERIFIED" and r["reference"] != "VERIFIED"
                for r in accepted
            ),
            "unsupportedRecurrence": sum(r["linked"] == "RECURRENT" for r in accepted),
            "stateChanges": sum(r["linked"] != r["reference"] for r in accepted),
            "lostRecurrences": sum(
                r["reference"] == "RECURRENT" and r["linked"] != "RECURRENT"
                for r in accepted
            ),
            "addedRecurrences": sum(
                r["reference"] != "RECURRENT" and r["linked"] == "RECURRENT"
                for r in accepted
            ),
            "mistimedRecurrences": sum(
                r["reference"] == r["linked"] == "RECURRENT"
                and (
                    r["earliestTick"] != r["referenceTick"]
                    or r["earliestAbsoluteTick"] != r["referenceAbsoluteTick"]
                )
                for r in accepted
            ),
            "equalInputsWithForeignReceipts": sum(
                r["sameVisibleInput"] and bool(r["changedReceipts"]) for r in changed
            ),
            "internalWithNoDifference": sum(
                not differences for differences in internal
            ),
            "onlyDifferingWitness": {
                key: sum(differences == {key} for differences in internal)
                for key in WITNESSES
            },
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        write_report(args.report, build_report())
    except FileExistsError:
        parser.error("Choose a new report path. Existing files are never overwritten.")


if __name__ == "__main__":
    main()
