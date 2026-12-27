"""Isolate the contribution of the locked flow model in paired synthetic runs."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import product
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .benchmark_equipment_direction import write_report
from .benchmark_flow_confirmation import Confirmation
from .benchmark_flow_detection import locked_model, summarize, union
from .build_flow_risk_training_fixture import Fault, Plan, iter_run, run_labels
from .flow_holdout_input import _frame
from .flow_holdout_replay import _score_run
from .replay_flow_early_warning import parse_labels

KINDS = (None, "spike", "pulse2", "pulse3", "bias", "missing")
RATES = (80, 125, 200, 400, 800, 1200)
CONDITIONS = ("original", "missing", "delayed", "expired")


class Ablation(Confirmation):
    methods = ("withoutML", "withML")

    def combine(self, decisions, trend):
        return {
            "withoutML": union(decisions["persistence"], trend),
            "withML": union(decisions["union"], trend),
        }


def plans(*, controls):
    if controls:
        for index, kind in enumerate(KINDS * 4):
            yield 4101 + index, Plan(kind)
        return
    for seed, (direction, rate, kind) in enumerate(
        product((-1, 1), RATES, KINDS), 4201
    ):
        yield seed, Plan(kind, Fault(45, rate, direction))


def identity(seed):
    return f"LAB-PAIR-{seed}", str(uuid5(NAMESPACE_URL, f"aegis-flow-ablation/{seed}"))


def _inputs(seed, plan):
    device, run = identity(seed)
    start = datetime(2026, 3, 1, tzinfo=UTC) + timedelta(minutes=5 * (seed - 4101))
    return plan, start, {"deviceId": device, "runId": run}, seed


def labels_for(seed, plan):
    record = run_labels(*_inputs(seed, plan))
    document = {"schemaVersion": "flow-early-warning-labels-2", "runs": [record]}
    return parse_labels(document)[identity(seed)]


def frames(seed, plan, condition, digest=None):
    """Perturb delivery only after the independent physical schedule is frozen."""
    if condition not in CONDITIONS:
        raise ValueError("Unknown collection condition")
    previous = None
    for snapshot, receipt in iter_run(*_inputs(seed, plan)):
        second = snapshot.sequence
        raw = snapshot.model_dump(mode="json", exclude={"protocolVersion", "source"})
        if condition == "missing" and 46 <= second < 49:
            for signal in raw["signals"]:
                if signal["signalKey"] == "actualFlowLpm":
                    signal.update(value=None, quality="MISSING")
        if condition in ("delayed", "expired") and 45 <= second < 52:
            lag_ms = 3000 if condition == "delayed" else 3001
            receipt = snapshot.observedAtUtc + timedelta(milliseconds=lag_ms)
        if previous is not None:
            receipt = max(receipt, previous)
        previous = receipt
        raw["receivedAtUtc"] = receipt.isoformat()
        payload = json.dumps(
            raw, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
        if digest is not None:
            digest.update(payload + b"\n")
        yield _frame(payload)


def _evaluate(seed, plan, condition, model, digest):
    key = identity(seed)
    return _score_run(
        key,
        frames(seed, plan, condition, digest),
        labels_for(seed, plan),
        Ablation(key, model),
    )


def _event_group(runs):
    result = summarize(runs, "withML")
    comparison = result["versus"]["withoutML"]
    gains = comparison.pop("receivedGainsSeconds")
    comparison.update(
        earlier=sum(gain > 0 for gain in gains),
        later=sum(gain < 0 for gain in gains),
        equal=sum(gain == 0 for gain in gains),
    )
    changed = []
    for run in runs:
        left, right = (run["models"][name]["events"][0] for name in Ablation.methods)
        if (left["status"], left["receivedLeadSeconds"]) != (
            right["status"],
            right["receivedLeadSeconds"],
        ):
            changed.append(
                {
                    "deviceId": run["deviceId"],
                    "withoutML": [left["status"], left["receivedLeadSeconds"]],
                    "withML": [right["status"], right["receivedLeadSeconds"]],
                }
            )
    return {
        "staleFrames": sum(run["staleFrames"] for run in runs),
        "comparison": comparison,
        "changed": changed,
        "metrics": result["metrics"],
        "commonReadyNormalSeconds": result["commonReadyNormalSeconds"],
    }


def review(groups, controls):
    """Blockers to further offline testing, never an operational approval."""
    reasons = []
    pairs = [group["comparison"] for group in groups.values()]
    if not any(
        pair["gained"] > pair["lost"] or (pair["medianReceivedGainSeconds"] or 0) > 0
        for pair in pairs
    ):
        reasons.append("NO_INCREMENTAL_GAIN")
    if any(pair["lost"] for pair in pairs):
        reasons.append("TIMELY_LOSS")
    for metrics in [controls, *(group["metrics"] for group in groups.values())]:
        before, after = (metrics[name]["readiness"] for name in Ablation.methods)
        if before is None or after is None:
            reasons.append("INSUFFICIENT_EVIDENCE")
        elif after < before:
            reasons.append("COVERAGE_LOSS")
    before, after = (
        controls[name]["commonFalseStartsPerNormalHour"] for name in Ablation.methods
    )
    if before is None or after is None:
        reasons.append("INSUFFICIENT_EVIDENCE")
    elif after > before:
        reasons.append("FALSE_START_INCREASE")
    return list(dict.fromkeys(reasons))


def build_report():
    model, validation = locked_model()
    digest = sha256()
    controls = [
        (plan.nuisance or "clean", _evaluate(seed, plan, "original", model, digest))
        for seed, plan in plans(controls=True)
    ]
    normals = summarize([run for _, run in controls], "withML")
    by_kind = {}
    for kind, run in controls:
        totals = by_kind.setdefault(kind, dict.fromkeys(Ablation.methods, 0))
        for method in totals:
            totals[method] += run["models"][method]["falseStarts"]
    groups = {
        condition: _event_group(
            [
                _evaluate(seed, plan, condition, model, digest)
                for seed, plan in plans(controls=False)
            ]
        )
        for condition in CONDITIONS
    }
    return {
        "schema": "flow-ablation-1",
        "mode": "SHADOW",
        "promotionEligible": False,
        "holdReasons": review(groups, normals["metrics"]),
        "source": "PAIRED_SYNTHETIC_DEVELOPMENT",
        "modelSha256": validation["modelSha256"],
        "framesSha256": digest.hexdigest(),
        "sampleIntervalSeconds": 1,
        "controlSeeds": [4101, 4124],
        "eventSeeds": [4201, 4272],
        "controls": {
            "commonReadyNormalSeconds": normals["commonReadyNormalSeconds"],
            "metrics": normals["metrics"],
            "falseStartsByKind": by_kind,
        },
        "conditions": groups,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path.")
    try:
        write_report(args.report, build_report())
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
