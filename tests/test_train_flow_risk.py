import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import exp
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from aegis.archive import SCHEMA
from aegis.collector import SIGNAL_UNITS
from aegis.flow_risk_model import FlowRiskModel
from scripts.replay_flow_early_warning import Episode, Interval, Labels
from scripts.train_flow_risk import (
    Frame,
    _label_at,
    _run_report,
    read_splits,
    select_threshold,
    target_at,
    validate_splits,
)

START = datetime(2026, 2, 1, tzinfo=UTC)
TRAIN = ("device-a", str(UUID(int=11)))
VALIDATION = ("device-b", str(UUID(int=12)))
HOLDOUT = ("device-c", str(UUID(int=13)))
SPLITS = {"train": (TRAIN,), "validation": (VALIDATION,), "holdout": (HOLDOUT,)}


def at(second: int) -> datetime:
    return START + timedelta(seconds=second)


def write_splits(path: Path, splits: dict) -> Path:
    payload = {"schemaVersion": "flow-risk-splits-1", "source": "Independent test runs"}
    payload.update(
        {
            name: [{"deviceId": device, "runId": run} for device, run in keys]
            for name, keys in splits.items()
        }
    )
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_splits_keep_independent_whole_runs_in_order(tmp_path: Path):
    groups = read_splits(write_splits(tmp_path / "splits.json", SPLITS))
    assert groups == SPLITS
    validate_splits(
        groups,
        {
            TRAIN: (at(0), at(19)),
            VALIDATION: (at(20), at(39)),
            HOLDOUT: (at(40), at(59)),
        },
    )


@pytest.mark.parametrize(
    "case",
    [
        "split-run-reuse",
        "clock-overlap",
        "holdout-before-validation",
        "unknown-run",
        "omitted-run",
    ],
)
def test_rejects_run_reuse_or_nonchronological_splits(tmp_path: Path, case: str):
    groups = dict(SPLITS)
    ranges = {
        TRAIN: (at(0), at(19)),
        VALIDATION: (at(20), at(39)),
        HOLDOUT: (at(40), at(59)),
    }
    if case == "split-run-reuse":
        groups["validation"] = (TRAIN, VALIDATION)
    elif case == "clock-overlap":
        ranges[VALIDATION] = (at(18), at(39))
    elif case == "holdout-before-validation":
        ranges[HOLDOUT] = (at(-20), at(-1))
    elif case == "unknown-run":
        groups["holdout"] = (("device-missing", str(UUID(int=14))),)
    else:
        ranges[("device-extra", str(UUID(int=15)))] = (at(60), at(79))

    with pytest.raises(ValueError):
        validate_splits(
            read_splits(write_splits(tmp_path / "splits.json", groups)), ranges
        )


def test_split_rejects_label_exposure_extending_past_next_split_start():
    ranges = {
        TRAIN: (at(0), at(19)),
        VALIDATION: (at(20), at(39)),
        HOLDOUT: (at(40), at(59)),
    }
    ends = {
        TRAIN: at(20) + timedelta(milliseconds=100),
        VALIDATION: at(40),
        HOLDOUT: at(60),
    }
    with pytest.raises(ValueError, match="Label exposure"):
        validate_splits(SPLITS, ranges, ends)


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (0, 0),
        (3, 0),
        (4, None),  # The horizon includes the exclusive end of the normal label.
        (5, None),  # Horizon extends into an unverified interval.
        (9, None),
        (
            10,
            0,
        ),  # Independently labeled pre-action event, action over five seconds away.
        (12, 0),
        (13, 1),  # The action at exactly t + 5 seconds is a positive.
        (17, 1),
        (18, None),  # The action itself is outside the forecast target.
        (21, None),
        (27, None),  # Event without an independent action label.
        (44, 0),
        (45, None),
        (50, None),
    ],
)
def test_targets_respect_causal_horizon_and_verified_exposure(
    second: int, expected: int | None
):
    labels = Labels(
        at(0),
        at(60),
        (Episode(at(10), at(24), at(18)), Episode(at(26), at(32))),
        (Interval(at(0), at(9)), Interval(at(36), at(50))),
    )
    assert target_at(labels, at(second)) == expected


def test_upcoming_action_does_not_label_an_unknown_timestamp():
    labels = Labels(
        at(0), at(30), (Episode(at(10), at(24), at(12)),), (Interval(at(0), at(9)),)
    )
    assert target_at(labels, at(7)) == 1
    assert target_at(labels, at(9)) is None


def test_a_held_alert_across_labels_is_a_single_start():
    labels = Labels(
        at(0),
        at(30),
        (Episode(at(5), at(20), at(15)),),
        (Interval(at(0), at(5)), Interval(at(20), at(30))),
    )
    model = SimpleNamespace(threshold=0.5, score=lambda features: features[0])
    frames = []
    for second in range(30):
        target, action = _label_at(labels, at(second))
        frames.append(
            Frame(
                at(second),
                at(second),
                second > 0,
                (float(second >= 9),),
                target,
                action,
            )
        )

    report, _, _ = _run_report(TRAIN, frames, labels, model, model)
    assert report["preActionEarlyAlertStarts"] == 1
    assert report["normalAlertStarts"] == 0
    assert report["events"][0]["leadSecondsObserved"] == 5
    assert report["events"][0]["newAlertLeadSecondsObserved"] is None


def test_threshold_tie_prefers_fewer_false_positives():
    # Both sides of the tied 0.8 score group yield F1 2/3. Only the upper
    # partition leaves the two negative frames below the threshold.
    threshold = select_threshold([0.9, 0.8, 0.8, 0.8], [1, 0, 0, 1])
    assert threshold == pytest.approx(0.85)


def fixture_batch(
    key: tuple[str, str], origin: int, second: int, error: float
) -> tuple:
    device, run = key
    stamp, receipt = at(origin + second), at(origin + second + 1)
    values = {
        "setpointFlowLpm": 30.0,
        "actualFlowLpm": 30.0 + error,
        "supplyPressureKpa": 300.0 - 4.0 * error,
        "valveCommandPct": 40.0,
        "valveFeedbackPct": 40.0 - 0.4 * error,
        "motorCurrentAmp": 6.0,
        "temperatureC": 24.0,
        "cycleCount": second,
    }
    record = {
        "protocolVersion": "1.1",
        "source": "SIMULATOR",
        "deviceId": device,
        "runId": run,
        "sequence": second + 1,
        "observedAtUtc": stamp.isoformat(),
        "deviceStateVersion": 1,
        "modeId": "PRODUCTION",
        "signals": [
            {"signalKey": key, "value": values[key], "unit": unit, "quality": "GOOD"}
            for key, unit in SIGNAL_UNITS.items()
        ],
    }
    return (
        device,
        run,
        second + 1,
        stamp.isoformat(),
        receipt.isoformat(),
        None,
        None,
        json.dumps(record),
    )


def run_fixture_trainer(folder: Path, *, change: str = "none") -> tuple[Path, dict]:
    folder.mkdir()
    archive = folder / "archive.sqlite3"
    labels_path = folder / "labels.json"
    model_path = folder / "model.json"
    report_path = folder / "report.json"
    split_names = ("train", "validation", "holdout")
    groups = {}
    labels = []
    with closing(sqlite3.connect(archive)) as db, db:
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("PRAGMA user_version=1")
        for index, name in enumerate(split_names):
            origin = 100 * index
            action = 27 if change == name else 30
            run = str(UUID(int=index + 4 if change == name else index + 1))
            device = f"fixture-{name}"
            groups[name] = ((device, run),)
            labels.append(
                {
                    "deviceId": device,
                    "runId": run,
                    "fromUtc": at(origin).isoformat(),
                    "toUtc": at(origin + 39).isoformat(),
                    "normalIntervals": [
                        {
                            "startAtUtc": at(origin).isoformat(),
                            "endAtUtc": at(origin + 12).isoformat(),
                        }
                    ],
                    "episodes": [
                        {
                            "startAtUtc": at(origin + 12).isoformat(),
                            "endAtUtc": at(origin + 38).isoformat(),
                            "actionAtUtc": at(origin + action).isoformat(),
                        }
                    ],
                }
            )
            for second in range(41):
                error = max(0.0, (second - 12) * 0.4) + (second % 3) * 0.1
                if change == name:
                    error = 14.0 - error
                db.execute(
                    "INSERT INTO raw_batches VALUES(?,?,?,?,?,?,?,?)",
                    fixture_batch((device, run), origin, second, error),
                )
    labels_path.write_text(
        json.dumps({"schemaVersion": "flow-early-warning-labels-2", "runs": labels}),
        encoding="utf-8",
    )
    split_path = write_splits(folder / "splits.json", groups)
    source_bytes = archive.read_bytes()
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.train_flow_risk",
            str(archive),
            "--labels",
            str(labels_path),
            "--splits",
            str(split_path),
            "--model",
            str(model_path),
            "--report",
            str(report_path),
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert process.returncode == 0, process.stderr
    assert archive.read_bytes() == source_bytes
    return model_path, json.loads(report_path.read_text(encoding="utf-8"))


def test_trainer_keeps_holdout_out_of_scaling_and_calibration(tmp_path: Path):
    model, report = run_fixture_trainer(tmp_path / "baseline")
    altered_holdout, holdout_report = run_fixture_trainer(
        tmp_path / "altered-holdout", change="holdout"
    )
    assert model.read_bytes() == altered_holdout.read_bytes()
    assert report["splits"]["holdout"] != holdout_report["splits"]["holdout"]

    altered_validation, _ = run_fixture_trainer(
        tmp_path / "altered-validation", change="validation"
    )
    original = json.loads(model.read_text(encoding="utf-8"))
    recalibrated = json.loads(altered_validation.read_text(encoding="utf-8"))
    assert original["features"] == recalibrated["features"]
    assert original["intercept"] == recalibrated["intercept"]
    assert original["threshold"] != recalibrated["threshold"]

    assert set(report["splits"]) == set(SPLITS)
    assert report["horizonSeconds"] == original["horizonSeconds"] == 5
    assert report["modelSha256"] == sha256(model.read_bytes()).hexdigest()
    assert report["thresholdSelection"]["split"] == "validation"
    assert report["thresholdSelection"]["threshold"] == original["threshold"]
    assert report["scoreParity"]["comparedScores"] > 0
    assert report["scoreParity"]["thresholdDecisionMismatches"] == 0
    assert (
        report["scoreParity"]["maxAbsoluteError"]
        <= report["scoreParity"]["absoluteTolerance"]
    )
    loaded = FlowRiskModel.load(model)
    assert loaded.threshold == original["threshold"]

    raw = tuple(feature["mean"] + feature["scale"] for feature in original["features"])
    logit = original["intercept"] + sum(
        feature["weight"] for feature in original["features"]
    )
    assert loaded.score(raw) == pytest.approx(1 / (1 + exp(-logit)), abs=1e-12)
