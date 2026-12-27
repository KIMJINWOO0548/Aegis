import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from uuid import UUID

import pytest

from scripts import benchmark_flow_confirmation as study
from scripts.benchmark_flow_detection import _Comparison, compare_run, summarize
from scripts.replay_flow_early_warning import ArchiveBatch, Episode, Interval, Labels

POS = ("READY", True)
NEG = ("READY", False)
UNKNOWN = ("UNAVAILABLE", False)


@pytest.mark.parametrize(
    ("trend", "base", "gap_at", "active"),
    [
        ([NEG, POS, NEG], NEG, None, []),
        ([NEG, POS, POS], NEG, None, [2]),
        ([POS, UNKNOWN, POS], NEG, None, []),
        ([POS, POS, POS], NEG, 1, [2]),
        ([NEG, NEG, NEG], POS, None, [0, 1, 2]),
        ([POS, POS, POS], UNKNOWN, None, [1, 2]),
    ],
)
def test_explicit_second_positive_or_immediate_baseline(
    monkeypatch, trend, base, gap_at, active
):
    def decisions(self, batch, **kw):
        return {"v1": trend[batch], "union": base}

    monkeypatch.setattr(_Comparison, "accept", decisions)
    detector = study.Confirmation(("lab", str(UUID(int=1))), None)
    results = [
        detector.accept(i, continuous=i > 0 and i != gap_at, fresh=True)["confirmed"]
        for i in range(3)
    ]
    assert [i for i, decision in enumerate(results) if decision == POS] == active
    if base == UNKNOWN:
        assert results[0] == UNKNOWN


def test_confidence_does_not_move_the_onset_back_to_first_frame(monkeypatch):
    key = "lab", str(UUID(int=1))

    def at(i):
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=i)

    def predictions(self, batch, **kw):
        return {"v1": POS, "shadow": NEG, "persistence": NEG, "union": NEG}

    monkeypatch.setattr(_Comparison, "accept", predictions)
    batches = [ArchiveBatch(*key, i, at(i), at(i + 0.1), ()) for i in range(5)]
    labels = Labels(
        at(0), at(4), (Episode(at(0), at(3), at(1)),), (Interval(at(3), at(4)),)
    )
    run = compare_run(key, batches, labels, None, detector=study.Confirmation)
    assert run["models"]["confirmed"]["events"][0]["status"] == "LATE"
    assert summarize([run], "confirmed")["versus"]["v1"]["lost"] == 1


def test_checked_study_preserves_late_events_and_unlabeled_starts():
    path = (
        Path(__file__).resolve().parents[1]
        / "docs/evidence/equipment-ai-flow-confirmation.json"
    )
    report = json.loads(path.read_bytes())
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    assert report["source"] == "SYNTHETIC_DEVELOPMENT"
    runs = report["runs"]
    assert [(r["seed"], r["plan"]) for r in runs] == [
        (s, asdict(p)) for s, p in study.plans()
    ]
    assert len({r["runId"] for r in runs}) == 16
    summary = report["summary"]
    assert (
        sum(r["commonReadyNormalSeconds"] for r in runs)
        == summary["commonReadyNormalSeconds"]
    )
    for name, metrics in summary["metrics"].items():
        records = [r["models"][name] for r in runs]
        leads = [r["receivedLeadSeconds"] for r in records if r["status"] == "TIMELY"]
        assert len(leads) == metrics["timelyEvents"]
        assert median(leads) == metrics["medianTimelyReceivedLeadSeconds"]
        assert sum(r["status"] == "LATE" for r in records) == metrics["lateEvents"]
        for field in ("falseStarts", "unlabeledStarts"):
            assert sum(r[field] for r in records) == metrics[field]
    confirmed = summary["metrics"]["confirmed"]
    assert (
        confirmed["timelyEvents"],
        confirmed["falseStarts"],
        confirmed["unlabeledStarts"],
    ) == (12, 0, 4)
    assert summary["versus"]["persistence"]["gained"] == 2
    assert summary["metrics"]["persistence"]["readiness"] > confirmed["readiness"]


def test_development_challenge_is_disjoint_and_frozen():
    scenarios = list(study.plans())
    assert [seed for seed, _ in scenarios] == list(range(3101, 3117))
    assert [plan.fault for _, plan in scenarios[:4]] == [None] * 4
    faults = [plan.fault for _, plan in scenarios[4:]]
    assert {(item.direction, item.rate_milli_lpm_per_second) for item in faults} == {
        (direction, rate)
        for direction in (-1, 1)
        for rate in (80, 125, 200, 400, 800, 1200)
    }
    assert all(item.onset == 45 for item in faults)
    assert {plan.nuisance for _, plan in scenarios} == {
        None,
        "spike",
        "bias",
        "missing",
    }
