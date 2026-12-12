import json

import pytest

from scripts import benchmark_flow_recovery as bench


@pytest.fixture(scope="module")
def report():
    return bench.build_report()


@pytest.fixture(scope="module")
def runs(report):
    return {run["case"]: run for run in report["runs"]}


def test_time_and_independent_labels(report, runs):
    assert report["hz"] == 60
    assert report["deadlineTicks"] == 108000
    assert report["mode"] == "SHADOW"
    assert report["summary"] == {
        "total": 17,
        "verified": 1,
        "inconclusive": 14,
        "recurrent": 2,
        "falseClosures": 0,
        "missedVerified": 0,
    }
    assert len(runs) == len(report["runs"])
    assert all(row["expected"] == row["state"] for row in runs.values())
    verified = runs["verified"]
    assert verified["state"] == "VERIFIED"
    assert verified["selected"] == ["C1", "C2", "C3"]
    assert all(w["longestStableTicks"] >= 3600 for w in verified["windows"])


def test_bad_first_cycle_is_never_replaced_by_fourth(runs):
    row = runs["poor-first"]
    assert row["state"] == "INCONCLUSIVE"
    assert row["selected"] == ["C1", "C2", "C3"]
    first, fourth = row["windows"][1], row["windows"][-1]
    assert first["qualityRatio"] == pytest.approx(0.90)
    assert first["longestStableTicks"] >= 3600
    assert "LOW_QUALITY" in first["reasons"]
    assert fourth["id"] == "C4" and fourth["role"] == "EXTRA"
    assert fourth["qualityRatio"] == 1


def test_report_carries_exact_runtime_policy_and_observed_exposure(report, runs):
    assert report["criteria"] == {
        "stableTicks": 3600,
        "minQualityPct": 95,
        "followups": 3,
        "toleranceLpm": 0.25,
    }
    assert runs["recurring-partial"]["observedTicks"] == 1275 * 60
    assert runs["incomplete"]["observedTicks"] == 1200 * 60
    assert runs["verified"]["observedTicks"] == report["deadlineTicks"]


@pytest.mark.parametrize("name", ["recurring-extra", "recurring-partial"])
def test_independent_recurrence_outside_first_three_overrides_missing_checks(
    runs, name
):
    row = runs[name]
    assert row["state"] == "RECURRENT"
    assert row["recurrenceTick"] == 1260 * 60
    assert row["windows"][-1]["role"] == "EXTRA"
    assert "RECURRENCE" in row["windows"][-1]["reasons"]


@pytest.mark.parametrize(
    "name,index,reason",
    [
        ("no-load", 1, "CONTEXT_MISMATCH"),
        ("changed-setpoint", 1, "CONTEXT_MISMATCH"),
        ("gap", 1, "GAP"),
        ("transient", 0, "SHORT_STABILITY"),
        ("late-deviation", 1, "LATE_DEVIATION"),
        ("deadline-crossing", 3, "WINDOW_INCOMPLETE"),
    ],
)
def test_misleading_recovery_is_not_closed(runs, name, index, reason):
    assert runs[name]["state"] == "INCONCLUSIVE"
    assert reason in runs[name]["windows"][index]["reasons"]


def test_wrong_assessments_change_error_counts(monkeypatch):
    from dataclasses import replace

    assess = bench.assess_recovery

    def wrong(evidence):
        actual = assess(evidence)
        wrong_state = "INCONCLUSIVE" if actual.state == "VERIFIED" else "VERIFIED"
        return replace(actual, state=wrong_state)

    monkeypatch.setattr(bench, "assess_recovery", wrong)
    summary = bench.build_report()["summary"]
    assert summary["falseClosures"] == 16
    assert summary["missedVerified"] == 1


def test_cli_writes_only_to_a_new_file(report, tmp_path, monkeypatch):
    path = tmp_path / "recovery.json"
    monkeypatch.setattr("sys.argv", ["benchmark", "--report", str(path)])
    bench.main()
    assert json.loads(path.read_bytes()) == report
    path.write_bytes(b"prior report")
    with pytest.raises(SystemExit):
        bench.main()
    assert path.read_bytes() == b"prior report"
