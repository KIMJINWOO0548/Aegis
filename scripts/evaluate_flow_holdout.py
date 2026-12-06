"""Compare the three fixed flow methods on an approved, read-only holdout export."""

import argparse
import json
from itertools import groupby
from pathlib import Path
from statistics import median

from aegis.flow_early_warning import FLOW_MODEL_VERSION, LIMIT_LPM
from aegis.flow_risk_model import HORIZON_SECONDS, MODEL_VERSION
from aegis.raw_history import _timestamp

from .flow_holdout_input import frames, read_approval, read_inputs
from .flow_holdout_replay import METHODS, replay_run
from .flow_persistence_baseline import PERSISTENCE_SECONDS

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / "docs/evidence/flow-risk-logistic-v1-model.json"
VALIDATION_PATH = ROOT / "docs/evidence/flow-risk-logistic-v1-validation.json"


def _rate(count: int | None, seconds: float) -> float | None:
    return count * 3600 / seconds if count is not None and seconds > 0 else None


def _middle(values) -> float | None:
    samples = list(values)
    return median(samples) if samples else None


def _measured_count(rows: list[dict], field: str) -> int | None:
    values = [row[field] for row in rows if row[field] is not None]
    return sum(values) if values else None


def _method_metrics(
    runs: list[dict], method: str, labeled: int, common_seconds: float
) -> dict:
    data = [run["models"][method] for run in runs]
    events = [event for row in data for event in row["events"]]
    timely = [event for event in events if event["status"] == "TIMELY"]
    counts = {
        status: sum(event["status"] == status for event in events)
        for status in ("MISSED", "INOPERABLE", "LATE")
    }
    ready = sum(row["readyFrames"] for row in data)
    seconds = sum(row["normalReadySeconds"] for row in data)
    false_starts = _measured_count(data, "falseStarts")
    common_starts = _measured_count(data, "commonNormalFalseStarts")
    return {
        "labeledFrames": labeled,
        "readyFrames": ready,
        "readiness": ready / labeled if labeled else None,
        "normalReadySeconds": seconds,
        "falseStarts": false_starts,
        "falseStartsPerNormalHour": _rate(false_starts, seconds),
        "commonNormalFalseStarts": common_starts,
        "commonFalseStartsPerNormalHour": _rate(common_starts, common_seconds),
        "unlabeledStarts": sum(row["unlabeledStarts"] for row in data),
        "events": len(events),
        "timelyEvents": len(timely),
        "lateEvents": counts["LATE"],
        "missedEvents": counts["MISSED"] + counts["INOPERABLE"],
        "inoperableEvents": counts["INOPERABLE"],
        "beforeActionMisses": len(events) - len(timely),
        "medianTimelyObservedLeadSeconds": _middle(
            event["observedLeadSeconds"] for event in timely
        ),
        "medianTimelyReceivedLeadSeconds": _middle(
            event["receivedLeadSeconds"] for event in timely
        ),
    }


def _not_higher(left: float | None, right: float | None) -> bool:
    return left is not None and right is not None and left <= right


def _gate(runs: list[dict], results: dict, baseline: str) -> dict:
    candidate, comparator = results["shadow"], results[baseline]
    pairs = [
        (shadow, base)
        for run in runs
        for shadow, base in zip(
            run["models"]["shadow"]["events"],
            run["models"][baseline]["events"],
            strict=True,
        )
        if shadow["status"] == base["status"] == "TIMELY"
    ]
    observed_gain = _middle(
        shadow["observedLeadSeconds"] - base["observedLeadSeconds"]
        for shadow, base in pairs
    )
    received_gain = _middle(
        shadow["receivedLeadSeconds"] - base["receivedLeadSeconds"]
        for shadow, base in pairs
    )
    checks = {
        "observedLeadImproves": observed_gain is not None and observed_gain > 0,
        "receivedLeadMaintained": received_gain is not None and received_gain >= 0,
        "eventMissesDoNotIncrease": candidate["missedEvents"]
        <= comparator["missedEvents"],
        "beforeActionMissesDoNotIncrease": candidate["beforeActionMisses"]
        <= comparator["beforeActionMisses"],
        "ownNormalFalseStartsPerHourDoNotIncrease": _not_higher(
            candidate["falseStartsPerNormalHour"],
            comparator["falseStartsPerNormalHour"],
        ),
        "commonNormalFalseStartsPerHourDoNotIncrease": _not_higher(
            candidate["commonFalseStartsPerNormalHour"],
            comparator["commonFalseStartsPerNormalHour"],
        ),
        "readinessMaintained": _not_higher(
            comparator["readiness"], candidate["readiness"]
        ),
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "pairedTimelyEvents": len(pairs),
        "medianPairedObservedLeadGainSeconds": observed_gain,
        "medianPairedReceivedLeadGainSeconds": received_gain,
    }


def evaluate(
    approval_path: Path,
    frames_path: Path,
    labels_path: Path,
    model_path: Path,
    validation_path: Path,
    *,
    rehearsal: bool,
) -> dict:
    approval = read_approval(approval_path, rehearsal=rehearsal)
    model, labels = read_inputs(approval, (labels_path, model_path, validation_path))
    lock = _timestamp(approval["labelsLockedAtUtc"])
    runs = []
    seen = set()
    for key, group in groupby(
        frames(frames_path, approval, lock), lambda row: (row.device_id, row.run_id)
    ):
        if key in seen or key not in labels:
            raise ValueError(
                "Every approved run must be labeled and exported in one contiguous group."
            )
        seen.add(key)
        runs.append(replay_run(key, group, labels[key], model))
    if seen != labels.keys():
        raise ValueError(
            "The export is missing one or more independently labeled runs."
        )

    labeled = sum(run["labeledFrames"] for run in runs)
    common_seconds = sum(run["commonReadyNormalSeconds"] for run in runs)
    models = {
        name: _method_metrics(runs, name, labeled, common_seconds) for name in METHODS
    }
    gates = {name: _gate(runs, models, name) for name in METHODS[1:]}
    eligible = not rehearsal and all(result["passed"] for result in gates.values())
    if rehearsal:
        reason = "REHEARSAL_ONLY"
    else:
        reason = "FIELD_GATES_PASSED" if eligible else "FIELD_GATES_NOT_MET"
    return {
        "schemaVersion": "flow-holdout-evaluation-1",
        "sourceKind": approval["sourceKind"],
        "operatingMode": "SHADOW",
        "decision": "FIELD_REVIEW_ELIGIBLE" if eligible else "KEEP_SHADOW",
        "decisionReason": reason,
        "approval": approval,
        "configuration": {
            "shadow": {
                "modelVersion": MODEL_VERSION,
                "horizonSeconds": HORIZON_SECONDS,
                "threshold": model.threshold,
            },
            "v1": {"modelVersion": FLOW_MODEL_VERSION},
            "persistence": {
                "modelVersion": "sustained-flow-limit-dev-1",
                "limitLpm": LIMIT_LPM,
                "seconds": PERSISTENCE_SECONDS,
            },
        },
        "commonReadyNormalSeconds": common_seconds,
        "models": models,
        "gates": gates,
        "runs": runs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("approval", "frames", "labels", "report"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--model", type=Path, default=MODEL_PATH)
    parser.add_argument("--validation-report", type=Path, default=VALIDATION_PATH)
    parser.add_argument(
        "--rehearsal", action="store_true", help="Evaluate SIMULATOR data only."
    )
    args = parser.parse_args()
    try:
        if args.report.exists() or args.report.is_symlink():
            raise ValueError("Choose a new report path.")
        result = evaluate(
            args.approval,
            args.frames,
            args.labels,
            args.model,
            args.validation_report,
            rehearsal=args.rehearsal,
        )
        encoded = (
            json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        )
        with args.report.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encoded)
    except (
        OSError,
        ValueError,
        TypeError,
        LookupError,
        OverflowError,
        RecursionError,
    ) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
