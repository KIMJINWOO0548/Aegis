import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "docs/evidence/flow-risk-logistic-v1-model.json"
VALIDATION_REPORT = ROOT / "docs/evidence/flow-risk-logistic-v1-validation.json"
DEVICE = "test-only-synthetic-flow-loop"
RUN = str(UUID(int=31_415))
ORIGIN = datetime(2026, 2, 2, 12, tzinfo=UTC)


def _cli(
    approval: Path,
    frames: Path,
    labels: Path,
    report: Path,
    *options: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.evaluate_flow_holdout",
            "--approval",
            str(approval),
            "--frames",
            str(frames),
            "--labels",
            str(labels),
            "--report",
            str(report),
            *options,
        ],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, allow_nan=False) + "\n", encoding="utf-8")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utc(second: float) -> str:
    return (ORIGIN + timedelta(seconds=second)).isoformat()


def _interval(start: int, end: int) -> dict:
    return {"startAtUtc": _utc(start), "endAtUtc": _utc(end)}


@dataclass(frozen=True)
class HoldoutFiles:
    approval: Path
    frames: Path
    labels: Path
    report: Path

    def evaluate(
        self, *options: str, report: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return _cli(
            self.approval, self.frames, self.labels, report or self.report, *options
        )


def _frame(run: str, second: int, *, leading_signal: bool) -> dict:
    # Independent test schedule: actual flow crosses 1.5 L/min at 15s, then
    # recovers at 26s. The later labelled episode has no usable telemetry.
    deviation = max(0.0, (second - 12) * 0.5) if second < 26 else 0.0
    unavailable = 34 <= second < 39
    leading_evidence = leading_signal and 12 <= second < 26
    return {
        "deviceId": DEVICE,
        "runId": run,
        "sequence": second + 1,
        "observedAtUtc": _utc(second),
        "receivedAtUtc": _utc(second + 0.25),
        "modeId": "PRODUCTION",
        "deviceStateVersion": 1,
        "signals": [
            {
                "signalKey": signal,
                "unit": unit,
                "value": None if unavailable else value,
                "quality": "MISSING" if unavailable else "GOOD",
            }
            for signal, unit, value in (
                ("setpointFlowLpm", "L/min", 30.0),
                ("actualFlowLpm", "L/min", 30.0 + deviation),
                ("supplyPressureKpa", "kPa", 350.0 if leading_evidence else 300.0),
                ("valveCommandPct", "%", 40.0),
                ("valveFeedbackPct", "%", 65.0 if leading_evidence else 40.0),
                ("motorCurrentAmp", "A", 6.0),
                ("temperatureC", "degC", 24.0),
                ("cycleCount", "count", second),
            )
        ],
    }


def _holdout_files(
    tmp_path: Path,
    *,
    source: str = "FIELD",
    run: str = RUN,
    with_action: bool = True,
    leading_signal: bool = False,
) -> HoldoutFiles:
    files = HoldoutFiles(
        tmp_path / "approval.json",
        tmp_path / "frames.ndjson",
        tmp_path / "labels.json",
        tmp_path / "evaluation.json",
    )
    # FIELD exercises the wire contract; these values are generated inside tests.
    export = {
        "schemaVersion": "flow-holdout-frames-1",
        "sourceKind": source,
        "exportRef": "test-only-export-01",
    }
    records = [
        export,
        *(_frame(run, second, leading_signal=leading_signal) for second in range(41)),
    ]
    files.frames.write_text(
        "".join(json.dumps(record, allow_nan=False) + "\n" for record in records),
        encoding="utf-8",
    )
    episode = _interval(12, 26)
    if with_action:
        episode["actionAtUtc"] = _utc(22)
    episodes = [episode]
    if not leading_signal:
        episodes.append({**_interval(34, 39), "actionAtUtc": _utc(37)})
    evaluation_start, evaluation_end = (6, 34) if leading_signal else (0, 40)
    _write_json(
        files.labels,
        {
            "schemaVersion": "flow-early-warning-labels-2",
            "runs": [
                {
                    "deviceId": DEVICE,
                    "runId": run,
                    "fromUtc": _utc(evaluation_start),
                    "toUtc": _utc(evaluation_end),
                    "normalIntervals": [
                        _interval(evaluation_start, 12),
                        _interval(30, 34),
                    ],
                    "episodes": episodes,
                }
            ],
        },
    )
    _write_json(
        files.approval,
        {
            "schemaVersion": "flow-holdout-approval-1",
            "sourceKind": source,
            "exportRef": export["exportRef"],
            "approvalRef": "test-only-approval-01",
            "approvedBy": "test-only-data-owner",
            "approvedAtUtc": _utc(50),
            "labelRef": "test-only-label-01",
            "labelledBy": "test-only-independent-reviewer",
            "labelsLockedAtUtc": _utc(45),
            "framesSha256": _sha256(files.frames),
            "labelsSha256": _sha256(files.labels),
            "modelSha256": _sha256(MODEL),
            "validationReportSha256": _sha256(VALIDATION_REPORT),
        },
    )
    return files


def test_refuses_evaluation_without_an_approval_document(tmp_path: Path) -> None:
    files = _holdout_files(tmp_path)
    files.approval.unlink()

    process = files.evaluate()

    assert process.returncode != 0
    assert "approval" in process.stderr.lower()
    assert not files.report.exists()


def test_refuses_an_approval_without_a_provenance_reference(tmp_path: Path) -> None:
    files = _holdout_files(tmp_path)
    manifest = json.loads(files.approval.read_text(encoding="utf-8"))
    del manifest["approvalRef"]
    _write_json(files.approval, manifest)

    process = files.evaluate()

    assert process.returncode != 0
    assert "approval" in process.stderr.lower()
    assert not files.report.exists()


@pytest.mark.parametrize("artifact", ["frames", "labels", "model", "validation-report"])
def test_refuses_approved_artifact_after_its_bytes_change(
    tmp_path: Path, artifact: str
) -> None:
    files = _holdout_files(tmp_path)
    if artifact == "frames":
        original = files.frames.read_bytes()
        files.frames.write_bytes(
            original.replace(b'"value": 300.0', b'"value": 301.0', 1)
        )
        process = files.evaluate()
    elif artifact == "labels":
        files.labels.write_bytes(files.labels.read_bytes() + b"\n")
        process = files.evaluate()
    else:
        original = MODEL if artifact == "model" else VALIDATION_REPORT
        changed = tmp_path / original.name
        changed.write_bytes(original.read_bytes() + b"\n")
        process = files.evaluate(f"--{artifact}", str(changed))

    assert process.returncode != 0
    assert any(
        word in process.stderr.lower()
        for word in ("sha-256", "sha256", "digest", "hash")
    ), process.stderr
    assert not files.report.exists()


@pytest.mark.parametrize("split", ["train", "validation", "holdout"])
def test_refuses_known_stage_two_run_in_field_evaluation(
    tmp_path: Path, split: str
) -> None:
    stage_two = json.loads(VALIDATION_REPORT.read_text(encoding="utf-8"))
    run = stage_two["splits"][split]["runs"][0]
    files = _holdout_files(tmp_path, run=run["runId"])

    process = files.evaluate()

    assert process.returncode != 0
    assert any(
        word in process.stderr.lower()
        for word in ("stage", "overlap", "reuse", "split")
    )
    assert not files.report.exists()


def test_refuses_an_episode_without_an_independent_action_time(tmp_path: Path) -> None:
    files = _holdout_files(tmp_path, with_action=False)

    process = files.evaluate()

    assert process.returncode != 0
    assert "action" in process.stderr.lower()
    assert not files.report.exists()


def test_simulator_requires_rehearsal_and_keeps_shadow(tmp_path: Path) -> None:
    files = _holdout_files(tmp_path, source="SIMULATOR", leading_signal=True)

    normal = files.evaluate()

    assert normal.returncode != 0
    assert "rehearsal" in normal.stderr.lower()
    assert not files.report.exists()

    rehearsal = files.evaluate("--rehearsal")

    assert rehearsal.returncode == 0, rehearsal.stderr
    result = json.loads(files.report.read_text(encoding="utf-8"))
    assert result["sourceKind"] == "SIMULATOR"
    assert result["operatingMode"] == "SHADOW"
    assert result["decision"] == "KEEP_SHADOW"
    assert set(result["models"]) == {"shadow", "v1", "persistence"}
    assert all(gate["passed"] for gate in result["gates"].values())
    models = result["runs"][0]["models"]
    assert models["shadow"]["events"][0]["observedLeadSeconds"] == 10
    assert all(model["events"][0]["status"] == "TIMELY" for model in models.values())
    for comparator in ("v1", "persistence"):
        assert models[comparator]["events"][0]["observedLeadSeconds"] < 10


def test_field_fixture_can_reach_review_without_leaving_shadow(tmp_path: Path) -> None:
    files = _holdout_files(tmp_path, leading_signal=True)

    process = files.evaluate()

    assert process.returncode == 0, process.stderr
    result = json.loads(files.report.read_text(encoding="utf-8"))
    assert result["sourceKind"] == "FIELD"
    assert result["operatingMode"] == "SHADOW"
    assert result["decision"] == "FIELD_REVIEW_ELIGIBLE"
    assert all(gate["passed"] for gate in result["gates"].values())


@pytest.mark.parametrize("artifact", ["frames", "labels"])
def test_field_approval_does_not_relabel_simulator_provenance(
    tmp_path: Path, artifact: str
) -> None:
    files = _holdout_files(
        tmp_path, source="SIMULATOR" if artifact == "frames" else "FIELD"
    )
    manifest = json.loads(files.approval.read_text(encoding="utf-8"))
    manifest["sourceKind"] = "FIELD"
    if artifact == "labels":
        labels = json.loads(files.labels.read_text(encoding="utf-8"))
        labels["sourceKind"] = "SIMULATOR"
        _write_json(files.labels, labels)
        manifest["labelsSha256"] = _sha256(files.labels)
    _write_json(files.approval, manifest)

    process = files.evaluate()

    assert process.returncode != 0
    assert any(
        word in process.stderr.lower() for word in ("source", "export", "provenance")
    )
    assert not files.report.exists()


def test_field_format_produces_three_comparisons_without_changing_inputs(
    tmp_path: Path,
) -> None:
    files = _holdout_files(tmp_path)
    paths = (files.approval, files.frames, files.labels, MODEL, VALIDATION_REPORT)
    before = {path: path.read_bytes() for path in paths}

    process = files.evaluate()

    assert process.returncode == 0, process.stderr
    result = json.loads(files.report.read_text(encoding="utf-8"))
    assert result["schemaVersion"] == "flow-holdout-evaluation-1"
    assert result["sourceKind"] == "FIELD"
    assert result["operatingMode"] == "SHADOW"
    assert result["decision"] == "KEEP_SHADOW"
    assert set(result["models"]) == {"shadow", "v1", "persistence"}
    assert len(result["runs"]) == 1
    run = result["runs"][0]
    assert (run["deviceId"], run["runId"]) == (DEVICE, RUN)
    for model in run["models"].values():
        assert 0 < model["readiness"] < 1
        assert 0 < model["normalReadySeconds"] <= 16
        assert model["falseStarts"] == 0
        detected, unavailable = model["events"]
        assert detected["status"] == "TIMELY"
        assert detected["observedLeadSeconds"] - detected["receivedLeadSeconds"] == 0.25
        assert unavailable["status"] == "INOPERABLE"
        assert unavailable["firstAlert"] is None
    persistence = run["models"]["persistence"]["events"][0]
    assert persistence["firstAlert"] == {
        "observedAtUtc": _utc(17),
        "receivedAtUtc": _utc(17.25),
    }
    assert persistence["observedLeadSeconds"] == 5
    assert persistence["receivedLeadSeconds"] == 4.75
    assert result["gates"]
    assert 0 < result["commonReadyNormalSeconds"] <= 16
    for model in result["models"].values():
        assert model["missedEvents"] == 1
        assert model["inoperableEvents"] == 1
        assert model["timelyEvents"] == 1
        assert model["falseStartsPerNormalHour"] == 0
    assert {path: path.read_bytes() for path in paths} == before


@pytest.mark.parametrize("destination", ["report", "labels"])
def test_never_overwrites_an_existing_output_or_input(
    tmp_path: Path, destination: str
) -> None:
    files = _holdout_files(tmp_path)
    if destination == "report":
        files.report.write_bytes(b"prior report bytes\n")
    output = getattr(files, destination)
    before = output.read_bytes()

    process = files.evaluate(report=output)

    assert process.returncode != 0
    assert "report path" in process.stderr.lower()
    assert output.read_bytes() == before
