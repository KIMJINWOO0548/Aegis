import json
from datetime import timedelta
from itertools import product
from pathlib import Path

import pytest

from scripts import benchmark_flow_ablation as study
from scripts.benchmark_flow_detection import _Comparison
from scripts.build_flow_risk_training_fixture import Fault, Plan
from scripts.flow_holdout_replay import _score_run
from scripts.flow_persistence_baseline import SustainedExceedance


def test_nested_nuisance_does_not_mark_the_rest_of_an_event_normal():
    labels = study.labels_for(4201, Plan("missing", Fault(21, 200, 1)))
    episode = labels.episodes[0]
    assert len(labels.normal_intervals) == 2
    assert labels.normal_intervals[1].start == episode.end


def test_offline_decision_requires_an_incremental_gain_without_regressions():
    groups = {
        "clean": {
            "comparison": {"gained": 0, "lost": 0, "medianReceivedGainSeconds": 0}
        }
    }

    def metrics():
        return {
            name: {"readiness": 1.0, "commonFalseStartsPerNormalHour": 0}
            for name in study.Ablation.methods
        }

    groups["clean"]["metrics"] = metrics()
    controls = metrics()
    assert study.review(groups, controls) == ["NO_INCREMENTAL_GAIN"]
    groups["clean"]["comparison"]["medianReceivedGainSeconds"] = 0.5
    assert study.review(groups, controls) == []
    groups["clean"]["comparison"]["lost"] = 1
    groups["clean"]["metrics"]["withML"]["readiness"] = 0.98
    controls["withML"]["commonFalseStartsPerNormalHour"] = 1
    assert set(study.review(groups, controls)) == {
        "TIMELY_LOSS",
        "COVERAGE_LOSS",
        "FALSE_START_INCREASE",
    }
    controls["withML"]["commonFalseStartsPerNormalHour"] = None
    assert "INSUFFICIENT_EVIDENCE" in study.review(groups, controls)


def test_checked_report_reproduces_frozen_comparison():
    path = (
        Path(__file__).resolve().parents[1]
        / "docs/evidence/equipment-ai-flow-ablation.json"
    )
    report = json.loads(path.read_bytes())
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    groups = report["conditions"]
    assert set(groups) == set(study.CONDITIONS)
    controls = report["controls"]
    assert study.review(groups, controls["metrics"]) == report["holdReasons"]
    for name in study.Ablation.methods:
        assert (
            sum(row[name] for row in controls["falseStartsByKind"].values())
            == controls["metrics"][name]["falseStarts"]
        )
    for group in groups.values():
        paired = group["comparison"]
        assert (
            paired["bothTimely"]
            == paired["earlier"] + paired["later"] + paired["equal"]
        )
        for name, extra in [("withML", "gained"), ("withoutML", "lost")]:
            metrics = group["metrics"][name]
            assert metrics["timelyEvents"] == paired["bothTimely"] + paired[extra]
            assert metrics["events"] == 72
    assert groups["expired"]["staleFrames"] == 504
    assert groups["delayed"]["staleFrames"] == 0


def test_plan_crosses_all_signed_rates_and_disturbances_without_reusing_seeds():
    controls = list(study.plans(controls=True))
    events = list(study.plans(controls=False))
    assert [s for s, _ in controls] == list(range(4101, 4125))
    assert [s for s, _ in events] == list(range(4201, 4273))
    kinds = (None, "spike", "pulse2", "pulse3", "bias", "missing")
    assert all(plan.fault is None for _, plan in controls)
    assert all(sum(p.nuisance == kind for _, p in controls) == 4 for kind in kinds)
    assert {
        (p.fault.direction, p.fault.rate_milli_lpm_per_second, p.nuisance)
        for _, p in events
    } == set(product((-1, 1), (80, 125, 200, 400, 800, 1200), kinds))


def test_ablation_uses_identical_trend_history_but_never_borrows_ml_readiness(
    monkeypatch,
):
    positive, negative, missing = (
        ("READY", True),
        ("READY", False),
        ("UNAVAILABLE", False),
    )

    def signals(self, batch, **kwargs):
        return {
            "persistence": negative,
            "v1": positive,
            "shadow": batch,
            "union": batch,
        }

    monkeypatch.setattr(_Comparison, "accept", signals)
    detector = study.Ablation(study.identity(4101), None)
    result = detector.accept(positive, continuous=False, fresh=True)
    assert result == {"withoutML": negative, "withML": positive}
    assert detector.accept(missing, continuous=True, fresh=True) == {
        "withoutML": positive,
        "withML": positive,
    }
    assert detector.accept(missing, continuous=False, fresh=True) == {
        "withoutML": negative,
        "withML": missing,
    }


@pytest.mark.parametrize(
    "kind, expected", [("spike", []), ("pulse2", []), ("pulse3", [30])]
)
def test_two_positive_ticks_are_not_two_elapsed_seconds(kind, expected):
    seed = 4101
    plan = Plan(kind)
    frames = list(study.frames(seed, plan, "original"))
    labels = study.labels_for(seed, plan)
    assert not labels.episodes and len(labels.normal_intervals) == 1
    assert len(frames) == 121
    rule = SustainedExceedance()
    active = []
    for frame in frames:
        values = {row.signalKey: row.value for row in frame.rows}
        if rule.accept(
            frame.observed_at, values["actualFlowLpm"] - values["setpointFlowLpm"]
        ):
            active.append(frame.sequence)
    assert active == expected


def test_in_event_missing_does_not_erase_the_event_or_its_unknown_prior_interval():
    plan = Plan("bias", Fault(45, 1200, -1))
    seed = 4201
    labels = study.labels_for(seed, plan)
    assert len(labels.episodes) == 1
    assert labels.episodes[0].start == labels.start + timedelta(seconds=45)
    assert labels.episodes[0].action_at == labels.start + timedelta(seconds=49)
    assert len(labels.normal_intervals) == 3
    original = list(study.frames(seed, plan, "original"))
    changed = list(study.frames(seed, plan, "missing"))
    assert [a.sequence for a, b in zip(original, changed, strict=True) if a != b] == [
        46,
        47,
        48,
    ]
    for batch in changed[46:49]:
        signal = next(row for row in batch.rows if row.signalKey == "actualFlowLpm")
        assert signal.quality == "MISSING" and signal.value is None
        assert (
            labels.episodes[0].start < batch.observed_at < labels.episodes[0].action_at
        )


@pytest.mark.parametrize(
    "condition, delay, stale", [("delayed", 3000, 0), ("expired", 3001, 7)]
)
def test_receipts_never_reverse_and_all_rows_share_the_shifted_time(
    condition, delay, stale
):
    seed, plan = 4201, Plan(fault=Fault(45, 400, 1))
    frames = list(study.frames(seed, plan, condition))
    assert frames[45].received_at == frames[45].observed_at + timedelta(
        milliseconds=delay
    )
    receipts = [batch.received_at for batch in frames]
    assert sorted(receipts) == receipts
    assert all(
        row.receivedAtUtc == batch.received_at for batch in frames for row in batch.rows
    )
    model, _ = study.locked_model()
    key = study.identity(seed)
    run = _score_run(
        key, frames, study.labels_for(seed, plan), study.Ablation(key, model)
    )
    assert run["staleFrames"] == stale
    assert set(run["models"]) == {"withML", "withoutML"}
    assert run["labeledFrames"] == 120
