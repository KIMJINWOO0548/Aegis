"""Compare symptom review order on the same sealed 60 Hz lab recordings."""

import argparse
from dataclasses import asdict
from hashlib import sha256
from itertools import permutations, product
from pathlib import Path
from statistics import median

from aegis.flow_checks import (
    CHECKS,
    ORDER,
    OUTCOMES,
    PATTERNS,
    Access,
    advance,
    audit,
    inspect_state,
    start_review,
)
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_direction as direction
from scripts import benchmark_equipment_residuals as residuals
from scripts.flow_check_observations import observations

# Original Diagnosis Lab stage display order, fixed before scoring.
FIXED = ("supply", "valve", "meter", "load")
INFO = {item.id: item for item in CHECKS}
SIGNALS = {
    residuals.METER: "meter",
    residuals.SUPPLY: "supply",
    residuals.LOAD: "load",
    residuals.VALVE: "valve",
}
SOURCES = (
    *direction.SOURCES,
    "src/aegis/flow_residuals.py",
    "scripts/benchmark_equipment_residuals.py",
    "src/aegis/flow_checks.py",
    "scripts/flow_check_observations.py",
    "scripts/benchmark_flow_checks.py",
)


def review(key, read, order=None):
    """Both arms pay for each opening, including a nonresponse."""
    opened = []
    node = inspect_state(key)
    while node.choices:
        choice = node.choices[0].id
        if order is not None:
            available = {item.id for item in node.choices}
            choice = next(name for name in order if name in available)
        opened.append(choice)
        key = advance(key, choice, read(choice))
        node = inspect_state(key)
    return {
        "key": key,
        "opened": opened,
        "match": node.candidates[0] if node.state == "MATCH" else None,
        "cost": sum(INFO[name].cost for name in opened),
        "waitSeconds": sum(INFO[name].wait_seconds for name in opened),
    }


def _eligibility(findings):
    # Only availability is exposed. The simulated permission is scoped to the
    # frozen lab record, and is not a grant for any operating equipment.
    access = {
        c.id: Access(
            c.revision,
            True,
            True,
            findings[c.id].observed_ticks > 0,
            v3.END + 1,
            c.source,
            "LAB_REVIEWER",
        )
        for c in CHECKS
    }
    return start_review(access, tick=v3.END)


def _score(path, case, read):
    audited = audit(path["key"], read)
    result = inspect_state(audited)
    expected = {SIGNALS[c] for c in residuals.EXPECTED[case]}
    if result.state != "MATCH" or "?" in audited:
        verdict = "UNRESOLVED"
    elif set(PATTERNS[path["match"]]) == expected and case not in {
        "sensor-missing",
        "valve-lag-unexcited",
    }:
        verdict = "CORRECT"
    else:
        verdict = "WRONG"
    return {
        **path,
        "audited": audited,
        "automatic": path["key"].count("-") - audited.count("-"),
        "verdict": verdict,
        "scoredChecks": len(path["opened"]) if verdict == "CORRECT" else len(ORDER),
    }


def _summary(paths):
    return {
        "correct": sum(p["verdict"] == "CORRECT" for p in paths),
        "wrong": sum(p["verdict"] == "WRONG" for p in paths),
        "unresolved": sum(p["verdict"] == "UNRESOLVED" for p in paths),
        "medianChecks": median(p["scoredChecks"] for p in paths),
        "scoredChecks": sum(p["scoredChecks"] for p in paths),
        "opened": sum(len(p["opened"]) for p in paths),
        "automatic": sum(p["automatic"] for p in paths),
        "cost": sum(p["cost"] for p in paths),
        "waitSeconds": sum(p["waitSeconds"] for p in paths),
    }


def _outside_catalogue():
    failures = []
    for values in product("01", repeat=len(ORDER)):
        full = "".join(values)
        if inspect_state(full).state != "CONFLICT":
            continue

        def read(name, full=full):
            return "PRESENT" if full[ORDER.index(name)] == "1" else "ABSENT"

        path = review("----", read)
        failures.append(
            {
                "fullKey": full,
                "adaptive": path["match"],
                "audited": audit(path["key"], read),
                "fixed": review("----", read, FIXED)["match"],
            }
        )
    return {
        "total": len(failures),
        "adaptivePrematureMatches": sum(f["adaptive"] is not None for f in failures),
        "fixedPrematureMatches": sum(f["fixed"] is not None for f in failures),
        "conflictsAfterFullReview": sum(
            inspect_state(f["audited"]).state == "CONFLICT" for f in failures
        ),
        "cases": failures,
    }


def _record(item):
    return {
        "outcome": item.outcome,
        "observedTicks": item.observed_ticks,
        "peakStreak": item.peak_streak,
        "tick": item.tick,
        "peakValue": item.peak_value,
        "bound": item.bound,
    }


def _node(key):
    node = inspect_state(key)
    return {
        "state": node.state,
        "candidates": list(node.candidates),
        "choices": [asdict(c) for c in node.choices],
    }


def build_report():
    runs = []
    fixed_orders = {order: [] for order in permutations(ORDER)}
    for case, seed, findings in observations():
        key = _eligibility(findings)

        def read(name, findings=findings):
            return findings[name].outcome

        adaptive = review(key, read)
        controls = {order: review(key, read, order) for order in fixed_orders}
        # Labels enter only after every path has stopped.
        for order, path in controls.items():
            fixed_orders[order].append(_score(path, case, read))
        full = "".join(OUTCOMES[read(name)] for name in ORDER)
        runs.append(
            {
                "case": case,
                "seed": seed,
                "initialKey": key,
                "findings": {name: _record(item) for name, item in findings.items()},
                "adaptive": _score(adaptive, case, read),
                "fixed": fixed_orders[FIXED][-1],
                "fullKey": full,
                "fullState": inspect_state(full).state,
            }
        )

    keys = ("".join(values) for values in product("-01?", repeat=len(ORDER)))
    names = {
        code: " + ".join(INFO[k].label.removesuffix(" 대조") for k in signals)
        or "지속 이탈 근거 없음"
        for code, signals in PATTERNS.items()
    }
    return {
        "schema": "equipment-ai-v4-flow-checks-1",
        "mode": "SHADOW",
        "gate": "INCONCLUSIVE",
        "promotionEligible": False,
        "source": "SIMULATOR",
        "hz": v3.HERTZ,
        "startTick": v3.ONSET,
        "endTickExclusive": v3.END,
        "sourceSha256Lf": {
            name: sha256(
                (v3.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for name in SOURCES
        },
        "checks": [
            {
                "id": c.id,
                "source": c.source,
                "revision": c.revision,
                "unit": c.unit,
                "label": c.label,
                "purpose": c.purpose,
                "cost": c.cost,
                "waitSeconds": c.wait_seconds,
            }
            for c in CHECKS
        ],
        "patterns": names,
        "order": list(ORDER),
        "fixedOrder": list(FIXED),
        "nodes": {key: _node(key) for key in keys},
        "runs": runs,
        "summary": {
            "total": len(runs),
            **{
                arm: _summary([run[arm] for run in runs])
                for arm in ("fixed", "adaptive")
            },
        },
        "fixedSensitivity": [
            {"order": list(order), **_summary(paths)}
            for order, paths in fixed_orders.items()
        ],
        "outsideCatalogue": _outside_catalogue(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new output file")
    direction.write_report(args.report, build_report())


if __name__ == "__main__":
    main()
