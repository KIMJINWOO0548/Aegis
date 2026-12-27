"""Compare fixed detectors on the published synthetic split, never field data."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from statistics import median

from aegis.flow_early_warning import LIMIT_LPM
from aegis.flow_risk_model import FlowRiskModel

from .benchmark_equipment_direction import write_report
from .evaluate_flow_holdout import MODEL_PATH, VALIDATION_PATH, _method_metrics
from .flow_holdout_replay import METHODS, _Comparators, _score_run
from .flow_persistence_baseline import PERSISTENCE_SECONDS
from .replay_flow_early_warning import _interval_index, read_archive, read_labels
from .train_flow_risk import _archive_evidence, read_splits, validate_splits


def union(left, right):
    """A single available positive suffices, a negative requires both inputs."""
    if ("READY", True) in (left, right):
        return "READY", True
    if left[0] == right[0] == "READY":
        return "READY", False
    return "UNAVAILABLE", False


def _agreement(left, right):
    if left[0] != "READY" or right[0] != "READY":
        return "incomplete"
    if left[1] == right[1]:
        return "bothPositive" if left[1] else "bothNegative"
    return "shadowOnly" if left[1] else "persistenceOnly"


class _Comparison(_Comparators):
    methods = (*METHODS, "union")

    def __init__(self, key, model):
        super().__init__(key, model)
        self.trace = []

    def accept(self, batch, *, continuous, fresh):
        decisions = super().accept(batch, continuous=continuous, fresh=fresh)
        pair = decisions["shadow"], decisions["persistence"]
        self.trace.append((batch.observed_at, _agreement(*pair)))
        return {**decisions, "union": union(*pair)}


def compare_run(key, batches, labels, model, *, detector=_Comparison):
    comparators = detector(key, model)
    report = _score_run(key, batches, labels, comparators)
    # Only the scorer sees the labels. The last boundary frame is not exposure.
    buckets = {name: Counter() for name in ("event", "normal", "unlabeled")}
    for stamp, agreement in comparators.trace:
        if not labels.start <= stamp < labels.end:
            continue
        if _interval_index(labels.episodes, stamp) is not None:
            bucket = "event"
        elif _interval_index(labels.normal_intervals, stamp) is not None:
            bucket = "normal"
        else:
            bucket = "unlabeled"
        buckets[bucket][agreement] += 1
    report["agreement"] = {name: dict(counts) for name, counts in buckets.items()}
    return report


def _paired(runs, baseline, candidate):
    gained = lost = 0
    gains = []
    for run in runs:
        models = run["models"]
        for joint, other in zip(
            models[candidate]["events"], models[baseline]["events"], strict=True
        ):
            timely = joint["status"] == "TIMELY"
            reference = other["status"] == "TIMELY"
            if timely and reference:
                gains.append(
                    round(
                        joint["receivedLeadSeconds"] - other["receivedLeadSeconds"], 6
                    )
                )
            gained += timely and not reference
            lost += reference and not timely
    return {
        "gained": gained,
        "lost": lost,
        "bothTimely": len(gains),
        "receivedGainsSeconds": gains,
        "medianReceivedGainSeconds": median(gains) if gains else None,
    }


def summarize(runs, candidate="union"):
    methods = runs[0]["models"]
    labeled = sum(run["labeledFrames"] for run in runs)
    common = sum(run["commonReadyNormalSeconds"] for run in runs)
    return {
        "commonReadyNormalSeconds": common,
        "metrics": {
            name: _method_metrics(runs, name, labeled, common) for name in methods
        },
        "versus": {
            name: _paired(runs, name, candidate)
            for name in methods
            if name != candidate
        },
    }


def _check_inputs(directory, validation):
    archive = directory / "archive.sqlite3"
    if [_archive_evidence(archive)] != validation["archives"]:
        raise ValueError("Synthetic archive digest does not match stage 2.")
    for name, field in (
        ("labels.json", "labelsSha256"),
        ("splits.json", "splitManifestSha256"),
    ):
        payload = (directory / name).read_bytes()
        # The original fixture writer used Windows newlines for these JSON files.
        if b"\r" not in payload:
            payload = payload.replace(b"\n", b"\r\n")
        if sha256(payload).hexdigest() != validation[field]:
            raise ValueError(f"Fixture digest mismatch for {name}")


def locked_model():
    validation = json.loads(VALIDATION_PATH.read_bytes())
    payload = MODEL_PATH.read_bytes()
    if sha256(payload).hexdigest() != validation["modelSha256"]:
        raise ValueError("Model digest does not match stage 2.")
    return FlowRiskModel.from_json(payload), validation


def build_report(directory):
    model, validation = locked_model()
    _check_inputs(directory, validation)
    splits = read_splits(directory / "splits.json")
    labels = read_labels(directory / "labels.json")
    ranges = {}
    runs = []
    for key, group in groupby(
        read_archive(directory / "archive.sqlite3"), lambda b: (b.device_id, b.run_id)
    ):
        batches = list(group)
        ranges[key] = batches[0].observed_at, batches[-1].observed_at
        if key in splits["holdout"]:
            runs.append(compare_run(key, batches, labels[key], model))
    validate_splits(splits, ranges, {key: label.end for key, label in labels.items()})
    _check_inputs(directory, validation)
    return {
        "schema": "flow-detection-comparison-1",
        "mode": "SHADOW",
        "source": "PUBLIC_SYNTHETIC_HOLDOUT",
        "promotionEligible": False,
        "inputs": {
            name: validation[name]
            for name in (
                "archives",
                "labelsSha256",
                "splitManifestSha256",
                "modelSha256",
                "modelVersion",
            )
        },
        "policy": {
            "union": ["shadow", "persistence"],
            "scoreThreshold": model.threshold,
            "limitLpm": LIMIT_LPM,
            "dwellSeconds": PERSISTENCE_SECONDS,
        },
        "summary": summarize(runs),
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path.")
    try:
        write_report(args.report, build_report(args.fixture))
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
