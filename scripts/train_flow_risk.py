"""Train and verify the local flow-risk model against closed RAW_V1 archives."""

import argparse
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import file_digest, sha256
from itertools import groupby, pairwise
from math import exp, log1p
from pathlib import Path
from statistics import fmean, pstdev
from tempfile import TemporaryDirectory

from aegis.flow_early_warning import MAX_GAP_SECONDS
from aegis.flow_models import _solve
from aegis.flow_risk_model import (
    FEATURE_SCHEMA_VERSION,
    FEATURES,
    HORIZON_SECONDS,
    MODEL_SCHEMA_VERSION,
    MODEL_VERSION,
    SUPPORTED_MODE_IDS,
    FlowRiskFeatures,
    FlowRiskModel,
)

if __package__:
    from .replay_flow_early_warning import (
        Labels,
        RunKey,
        _file_identity,
        read_archive,
        read_labels,
    )
else:
    from replay_flow_early_warning import (
        Labels,
        RunKey,
        _file_identity,
        read_archive,
        read_labels,
    )

SPLIT_NAMES = ("train", "validation", "holdout")
HORIZON = timedelta(seconds=HORIZON_SECONDS)
REPORT_SCHEMA = "flow-risk-validation-1"
L2 = 0.01
GRADIENT_TOLERANCE = 1e-8
SCORE_TOLERANCE = 1e-12


@dataclass(frozen=True)
class Example:
    features: tuple[float, ...]
    target: int


@dataclass(frozen=True)
class Frame:
    observed: datetime
    received: datetime
    continuous: bool
    features: tuple[float, ...] | None
    target: int | None
    action_at: datetime | None


@dataclass(frozen=True)
class Fit:
    means: tuple[float, ...]
    scales: tuple[float, ...]
    coefficients: tuple[float, ...]

    def score(self, features: tuple[float, ...]) -> float:
        row = (
            1.0,
            *(
                (x - m) / s
                for x, m, s in zip(features, self.means, self.scales, strict=True)
            ),
        )
        return _probability(
            sum(w * x for w, x in zip(self.coefficients, row, strict=True))
        )


def _run_id(key: RunKey) -> dict[str, str]:
    return dict(zip(("deviceId", "runId"), key, strict=True))


def _read_manifest(path: Path) -> tuple[dict[str, tuple[RunKey, ...]], str]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("schemaVersion") != "flow-risk-splits-1"
    ):
        raise ValueError("Expected a flow-risk-splits-1 manifest.")
    source = manifest.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("The split manifest must declare the archive source.")

    def parse_key(item) -> RunKey:
        if not isinstance(item, dict):
            raise TypeError("Split entries must contain a deviceId and runId.")
        device, run = item.get("deviceId"), item.get("runId")
        if not all(isinstance(value, str) and value.strip() for value in (device, run)):
            raise ValueError("Split entries must contain a deviceId and runId.")
        return device, run

    if any(not isinstance(manifest.get(name), list) for name in SPLIT_NAMES):
        raise ValueError("Train, validation and holdout must be run arrays.")
    return {name: tuple(map(parse_key, manifest[name])) for name in SPLIT_NAMES}, source


def read_splits(path: Path) -> dict[str, tuple[RunKey, ...]]:
    return _read_manifest(path)[0]


def validate_splits(splits, ranges, label_ends=None) -> None:
    if set(splits) != set(SPLIT_NAMES) or any(not splits[name] for name in SPLIT_NAMES):
        raise ValueError("Train, validation and holdout must all have complete runs.")
    keys = [key for name in SPLIT_NAMES for key in splits[name]]
    if len(set(keys)) != len(keys):
        raise ValueError("A device/run may appear only once across the splits.")
    if set(keys) != set(ranges):
        raise ValueError(
            "The split manifest must cover all and only the archived runs."
        )
    for earlier, later in pairwise(SPLIT_NAMES):
        next_start = min(ranges[key][0] for key in splits[later])
        if max(ranges[key][1] for key in splits[earlier]) >= next_start:
            raise ValueError(
                "Splits must be chronological with no observation overlap."
            )
        if label_ends and any(label_ends[key] > next_start for key in splits[earlier]):
            raise ValueError("Label exposure cannot cross into the next split.")


def target_at(labels: Labels, stamp: datetime) -> int | None:
    """Return whether the independently known first action is due within the horizon."""
    return _label_at(labels, stamp)[0]


def _label_at(labels: Labels, stamp: datetime) -> tuple[int | None, datetime | None]:
    deadline = stamp + HORIZON
    for event in labels.episodes:
        if event.start <= stamp < event.end:
            if event.action_at is not None and stamp < event.action_at:
                return (
                    (1, event.action_at) if event.action_at <= deadline else (0, None)
                )
            return None, None
    for normal in labels.normal_intervals or ():
        if normal.start <= stamp < normal.end:
            # A verified healthy frame can precede the onset of the next labeled event.
            for event in labels.episodes:
                if event.action_at is not None and stamp < event.action_at <= deadline:
                    return 1, event.action_at
            return (0 if deadline < normal.end else None), None
    return None, None


def _replay(paths, labels) -> dict[RunKey, list[Frame]]:
    runs = {}
    for path in paths:
        batches = read_archive(path)
        for key, run in groupby(
            batches, key=lambda batch: (batch.device_id, batch.run_id)
        ):
            if key in runs or key not in labels:
                raise ValueError(
                    f"Each archived run needs one source archive and labels: {key}"
                )
            run_labels = labels[key]
            extractor = FlowRiskFeatures()
            frames = []
            previous = None
            for batch in run:
                if previous is not None and batch.observed_at <= previous.observed_at:
                    raise ValueError(
                        f"Observation time must strictly increase in {key}."
                    )
                continuous = previous is not None and (
                    batch.sequence == previous.sequence + 1
                    and (batch.observed_at - previous.observed_at).total_seconds()
                    <= MAX_GAP_SECONDS
                )
                features = extractor.accept(list(batch.rows), continuous=continuous)
                target, action_at = _label_at(run_labels, batch.observed_at)
                frames.append(
                    Frame(
                        batch.observed_at,
                        batch.received_at,
                        continuous,
                        features,
                        target,
                        action_at,
                    )
                )
                previous = batch
            if run_labels.start < frames[0].observed or run_labels.end > (
                frames[-1].observed + timedelta(seconds=MAX_GAP_SECONDS)
            ):
                raise ValueError(f"Label exposure extends outside archived run {key}.")
            runs[key] = frames
    if set(runs) != set(labels):
        raise ValueError("Labels must cover all and only the archived runs.")
    return runs


def _probability(logit: float) -> float:
    tail = exp(-abs(logit))
    return 1 / (1 + tail) if logit >= 0 else tail / (1 + tail)


def fit_model(train: list[Example]) -> Fit:
    """Minimize mean binary log loss with L2 on the feature weights."""
    if {example.target for example in train} != {0, 1}:
        raise ValueError("Training must contain eligible positive and negative frames.")
    columns = tuple(zip(*(example.features for example in train), strict=True))
    means = tuple(map(fmean, columns))
    scales = tuple(s if (s := pstdev(column)) > 1e-12 else 1.0 for column in columns)
    inputs = [
        (
            1.0,
            *(
                (x - m) / s
                for x, m, s in zip(example.features, means, scales, strict=True)
            ),
        )
        for example in train
    ]
    dimension = len(means) + 1
    coefficients = (0.0,) * dimension
    penalty = L2 * len(train)

    def objective(weights):
        total = 0.0
        for row, example in zip(inputs, train, strict=True):
            z = sum(w * x for w, x in zip(weights, row, strict=True))
            total += max(z, 0) - z * example.target + log1p(exp(-abs(z)))
        return total + penalty / 2 * sum(w * w for w in weights[1:])

    for _ in range(60):
        gradient = [0.0, *(penalty * w for w in coefficients[1:])]
        hessian = [[0.0] * dimension for _ in range(dimension)]
        for i in range(1, dimension):
            hessian[i][i] = penalty
        for row, example in zip(inputs, train, strict=True):
            z = sum(w * x for w, x in zip(coefficients, row, strict=True))
            p = _probability(z)
            curvature = p * (1 - p)
            for i, x in enumerate(row):
                gradient[i] += (p - example.target) * x
                for j, y in enumerate(row):
                    hessian[i][j] += curvature * x * y
        if max(map(abs, gradient)) / len(train) <= GRADIENT_TOLERANCE:
            return Fit(means, scales, coefficients)
        direction = _solve(hessian, gradient)
        loss = objective(coefficients)
        for backtrack in range(24):
            step = 0.5**backtrack
            candidate = tuple(
                w - step * delta
                for w, delta in zip(coefficients, direction, strict=True)
            )
            if objective(candidate) <= loss:
                coefficients = candidate
                break
        else:
            break
    raise ValueError("Logistic regression did not converge.")


def select_threshold(scores: list[float], targets: list[int]) -> float:
    """Maximize validation F1, breaking ties by fewer false positives and higher threshold."""
    if set(targets) != {0, 1}:
        raise ValueError(
            "Validation must contain eligible positive and negative frames."
        )
    positives = sum(targets)
    tp = fp = 0
    best = (0.0, 0, 0.0)
    ordered = sorted(zip(scores, targets, strict=True), reverse=True)
    for score, group in groupby(ordered, key=lambda pair: pair[0]):
        for _, target in group:
            tp += target
            fp += 1 - target
        best = max(best, (2 * tp / (tp + fp + positives), -fp, score))
    upper = best[2]
    lower = max((score for score in scores if score < upper), default=0.0)
    boundary = lower + (upper - lower) / 2
    return boundary if boundary > lower else upper


def _split_examples(keys, runs) -> list[Example]:
    return [
        Example(frame.features, frame.target)
        for key in keys
        for frame in runs[key]
        if frame.features is not None and frame.target is not None
    ]


def _run_report(key, frames, labels, fit, model):
    counts = dict.fromkeys(
        ("truePositive", "falsePositive", "trueNegative", "falseNegative"), 0
    )
    scored = []
    previous_normal = None
    previous_alert = False
    normal_hours = 0.0
    normal_alerts = 0
    premature_alerts = 0
    unknown_alerts = 0
    max_error = 0.0
    decision_mismatches = 0
    for frame in frames:
        normal = next(
            (
                interval
                for interval in labels.normal_intervals or ()
                if frame.target == 0
                and interval.start <= frame.observed
                and frame.observed + HORIZON < interval.end
            ),
            None,
        )
        if frame.features is None:
            previous_normal = None
            previous_alert = False
            continue
        expected = fit.score(frame.features)
        actual = model.score(frame.features)
        max_error = max(max_error, abs(expected - actual))
        alert = actual >= model.threshold
        starts = alert and (not previous_alert or not frame.continuous)
        previous_alert = alert
        scored.append((frame, alert, starts))
        decision_mismatches += alert != (expected >= model.threshold)
        if frame.target is not None:
            counts[
                ("truePositive" if alert else "falseNegative")
                if frame.target
                else ("falsePositive" if alert else "trueNegative")
            ] += 1
        if normal is not None:
            adjacent = (
                previous_normal is not None
                and frame.continuous
                and previous_normal[0] == normal
            )
            if adjacent:
                normal_hours += (
                    frame.observed - previous_normal[1]
                ).total_seconds() / 3600
            normal_alerts += starts
            previous_normal = (normal, frame.observed)
        else:
            previous_normal = None
            premature_alerts += starts and frame.target == 0
            unknown_alerts += starts and frame.target is None

    events = []
    for event in labels.episodes:
        if event.action_at is None:
            continue
        eligible = [
            (frame, alert, starts)
            for frame, alert, starts in scored
            if frame.action_at == event.action_at
        ]
        first = next((frame for frame, alert, _ in eligible if alert), None)
        first_start = next((frame for frame, _, starts in eligible if starts), None)
        events.append(
            {
                "onsetAtUtc": event.start.isoformat(),
                "actionAtUtc": event.action_at.isoformat(),
                "recoveryAtUtc": event.end.isoformat(),
                "eligibleFrames": len(eligible),
                "leadSecondsObserved": (
                    event.action_at - first.observed
                ).total_seconds()
                if first
                else None,
                "leadSecondsReceived": (
                    event.action_at - first.received
                ).total_seconds()
                if first
                else None,
                "newAlertLeadSecondsObserved": (
                    (event.action_at - first_start.observed).total_seconds()
                    if first_start
                    else None
                ),
            }
        )
    return (
        {
            **_run_id(key),
            "firstObservedAtUtc": frames[0].observed.isoformat(),
            "lastObservedAtUtc": frames[-1].observed.isoformat(),
            "frames": len(frames),
            "labelledFrames": sum(frame.target is not None for frame in frames),
            "scoredFrames": len(scored),
            "sampleMetrics": counts,
            "normalReadyHours": normal_hours,
            "normalAlertStarts": normal_alerts,
            "preActionEarlyAlertStarts": premature_alerts,
            "unlabelledAlertStarts": unknown_alerts,
            "events": events,
            "eventsWithoutActionLabel": sum(
                event.action_at is None for event in labels.episodes
            ),
        },
        max_error,
        decision_mismatches,
    )


def _split_report(runs):
    def total(field):
        return sum(run[field] for run in runs)

    counts = {
        key: sum(run["sampleMetrics"][key] for run in runs)
        for key in runs[0]["sampleMetrics"]
    }
    tp, fp, tn, fn = (
        counts[k]
        for k in ("truePositive", "falsePositive", "trueNegative", "falseNegative")
    )
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn)
    hours = total("normalReadyHours")
    false_starts = total("normalAlertStarts")
    events = [event for run in runs for event in run["events"]]
    return {
        "runs": runs,
        "sampleMetrics": {
            **counts,
            "precision": precision,
            "recall": recall,
            "f1": 2 * tp / (2 * tp + fp + fn),
        },
        "events": {
            "withActionLabel": len(events),
            "missed": sum(event["leadSecondsObserved"] is None for event in events),
            "withoutNewAlert": sum(
                event["newAlertLeadSecondsObserved"] is None for event in events
            ),
            "unscorable": sum(event["eligibleFrames"] == 0 for event in events),
        },
        "frameCoverage": {
            "scored": total("scoredFrames"),
            "archived": total("frames"),
            "labelledAndScored": tp + fp + tn + fn,
            "labelled": total("labelledFrames"),
        },
        "normalReadyHours": hours,
        "normalAlertStarts": false_starts,
        "normalAlertStartsPerHour": false_starts / hours if hours else None,
        "preActionEarlyAlertStarts": total("preActionEarlyAlertStarts"),
        "unlabelledAlertStarts": total("unlabelledAlertStarts"),
    }


def _json_bytes(data) -> bytes:
    return (
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode()


def _sha256_file(path: Path) -> str:
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def _archive_evidence(path: Path) -> dict[str, str | None]:
    wal = path.with_name(path.name + "-wal")
    identity = _file_identity(wal)
    return {
        "file": path.name,
        "databaseSha256": _sha256_file(path),
        "walSha256": _sha256_file(wal) if identity and identity[2] else None,
    }


def _replace_file(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        staging = Path(directory) / path.name
        staging.write_bytes(payload)
        staging.replace(path)


def train(archives, labels_path, splits_path, model_path, report_path) -> None:
    archives = [path.resolve(strict=True) for path in archives]
    inputs = [labels_path, splits_path]
    for archive in archives:
        inputs.extend(
            archive.with_name(archive.name + suffix)
            for suffix in ("", "-wal", "-shm", "-journal")
        )
    outputs = {model_path.resolve(), report_path.resolve()}
    if len(outputs) != 2 or outputs.intersection(path.resolve() for path in inputs):
        raise ValueError(
            "Model and report must be separate from each other and all input files."
        )
    input_identities = [_file_identity(path) for path in inputs]
    labels = read_labels(labels_path)
    if any(label.normal_intervals is None for label in labels.values()):
        raise ValueError(
            "Training requires explicit normal and event intervals (labels v2)."
        )
    splits, source = _read_manifest(splits_path)
    runs = _replay(archives, labels)
    ranges = {
        key: (frames[0].observed, frames[-1].observed) for key, frames in runs.items()
    }
    validate_splits(splits, ranges, {key: label.end for key, label in labels.items()})
    splits = {
        name: sorted(keys, key=lambda key: (ranges[key][0], key))
        for name, keys in splits.items()
    }
    training = _split_examples(splits["train"], runs)
    fit = fit_model(training)
    validation = _split_examples(splits["validation"], runs)
    threshold = select_threshold(
        [fit.score(ex.features) for ex in validation], [ex.target for ex in validation]
    )
    if {ex.target for ex in _split_examples(splits["holdout"], runs)} != {0, 1}:
        raise ValueError("Holdout must contain eligible positive and negative frames.")
    fingerprint = sha256(
        _json_bytes(
            [
                splits["train"],
                [(ex.features, ex.target) for ex in training],
            ]
        )
    ).hexdigest()
    artifact = {
        "schemaVersion": MODEL_SCHEMA_VERSION,
        "modelVersion": MODEL_VERSION,
        "featureSchemaVersion": FEATURE_SCHEMA_VERSION,
        "horizonSeconds": HORIZON_SECONDS,
        "sourceDeclaration": source,
        "validationReportSchemaVersion": REPORT_SCHEMA,
        "supportedModeIds": list(SUPPORTED_MODE_IDS),
        "trainingFingerprint": fingerprint,
        "features": [
            {"id": name, "unit": unit, "mean": mean, "scale": scale, "weight": weight}
            for (name, unit), mean, scale, weight in zip(
                FEATURES, fit.means, fit.scales, fit.coefficients[1:], strict=True
            )
        ],
        "intercept": fit.coefficients[0],
        "threshold": threshold,
    }
    model_bytes = _json_bytes(artifact)
    with TemporaryDirectory(prefix="aegis-flow-model-") as directory:
        staged = Path(directory) / "model.json"
        staged.write_bytes(model_bytes)
        model = FlowRiskModel.load(staged)
        metrics = {}
        max_error = 0.0
        decision_mismatches = 0
        for name, keys in splits.items():
            measured = [
                _run_report(key, runs[key], labels[key], fit, model) for key in keys
            ]
            metrics[name] = _split_report([report for report, _, _ in measured])
            max_error = max(max_error, *(error for _, error, _ in measured))
            decision_mismatches += sum(count for _, _, count in measured)
    if max_error > SCORE_TOLERANCE:
        raise ValueError(
            f"Reloaded local inference differs from the fitted model by {max_error}."
        )
    if decision_mismatches:
        raise ValueError("Reloaded local inference disagrees on a threshold decision.")

    report = {
        "schemaVersion": REPORT_SCHEMA,
        "modelVersion": artifact["modelVersion"],
        "modelSha256": sha256(model_bytes).hexdigest(),
        "trainingFingerprint": fingerprint,
        "sourceDeclaration": source,
        "rawV1Source": "SIMULATOR",
        "archives": [_archive_evidence(path) for path in archives],
        "labelsSha256": _sha256_file(labels_path),
        "splitManifestSha256": _sha256_file(splits_path),
        "horizonSeconds": HORIZON_SECONDS,
        "training": {
            "optimizer": "damped Newton",
            "meanLogLossL2": L2,
            "scaling": "train population mean and standard deviation",
        },
        "thresholdSelection": {
            "split": "validation",
            "objective": "max F1, then min false positives, then max threshold",
            "placement": "midpoint between adjacent validation score groups",
            "threshold": threshold,
        },
        "splits": metrics,
        "scoreParity": {
            "comparedScores": sum(
                item["frameCoverage"]["scored"] for item in metrics.values()
            ),
            "maxAbsoluteError": max_error,
            "absoluteTolerance": SCORE_TOLERANCE,
            "thresholdDecisionMismatches": decision_mismatches,
        },
    }
    if [_file_identity(path) for path in inputs] != input_identities:
        raise ValueError("Training inputs changed during replay or fitting.")
    for path, payload in (
        (model_path, model_bytes),
        (report_path, _json_bytes(report)),
    ):
        _replace_file(path, payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, nargs="+")
    for option in ("labels", "splits", "model", "report"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    try:
        train(args.archives, args.labels, args.splits, args.model, args.report)
    except (OSError, TypeError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
