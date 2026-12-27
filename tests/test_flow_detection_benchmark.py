import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

import pytest

from scripts import benchmark_flow_detection as bench
from scripts.flow_holdout_replay import METHODS, _Comparators
from scripts.replay_flow_early_warning import ArchiveBatch, Episode, Interval, Labels

POS = ("READY", True)
NEG = ("READY", False)
UNKNOWN = ("UNAVAILABLE", False)


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (POS, NEG, POS),
        (POS, UNKNOWN, POS),
        (POS, POS, POS),
        (NEG, NEG, NEG),
        (NEG, UNKNOWN, UNKNOWN),
        (UNKNOWN, UNKNOWN, UNKNOWN),
        (("WARMING", True), NEG, UNKNOWN),
    ],
)
def test_union_preserves_unknown_and_ignores_unready_positive(left, right, expected):
    assert bench.union(left, right) == bench.union(right, left) == expected


def test_continuous_handoff_does_not_start_a_second_alarm(monkeypatch):
    key = "lab", str(UUID(int=1))
    start = datetime(2026, 1, 1, tzinfo=UTC)

    def at(t):
        return start + timedelta(seconds=t)

    batches = [ArchiveBatch(*key, i, at(i), at(i + 0.1), ()) for i in range(8)]
    labels = Labels(
        at(0),
        at(7),
        (Episode(at(2), at(6), at(5)),),
        (Interval(at(0), at(2)), Interval(at(6), at(7))),
    )

    def decisions(self, batch, **kwargs):
        i = batch.sequence
        return {
            "v1": NEG,
            "shadow": POS if 1 <= i <= 2 else NEG,
            "persistence": POS if 2 <= i <= 4 else NEG,
        }

    monkeypatch.setattr(_Comparators, "accept", decisions)
    run = bench.compare_run(key, batches, labels, None)
    assert METHODS == ("shadow", "v1", "persistence")
    assert run["models"]["persistence"]["events"][0]["status"] == "TIMELY"
    union = run["models"]["union"]
    assert union["events"][0]["status"] == "MISSED"
    assert len(union["alertOnsets"]) == union["falseStarts"] == 1
    assert run["commonReadyNormalSeconds"] == 3
    assert run["labeledFrames"] == 7
    assert run["agreement"]["normal"]["shadowOnly"] == 1
    assert run["agreement"]["event"]["persistenceOnly"] == 2
    assert sum(sum(bucket.values()) for bucket in run["agreement"].values()) == 7
    report = bench.summarize([run])
    assert report["versus"]["persistence"]["lost"] == 1
    assert report["versus"]["persistence"]["medianReceivedGainSeconds"] is None
    assert report["metrics"]["union"]["falseStartsPerNormalHour"] == 1200


def test_unverified_fixture_is_rejected_before_scoring(tmp_path):
    for filename in ["archive.sqlite3", "labels.json", "splits.json"]:
        (tmp_path / filename).write_bytes(b"invalid")
    with pytest.raises(ValueError, match="digest"):
        bench.build_report(tmp_path)


def test_corrupt_model_stops_replay_before_archive_access(tmp_path, monkeypatch):
    model = tmp_path / "model.json"
    model.write_bytes(bench.MODEL_PATH.read_bytes() + b" ")
    monkeypatch.setattr(bench, "MODEL_PATH", model)
    with pytest.raises(ValueError, match="Model digest"):
        bench.build_report(tmp_path)


@pytest.mark.parametrize(
    "modified", ["labels.json", "splits.json", "archive.sqlite3-wal"]
)
def test_only_line_ending_differences_are_allowed(tmp_path, modified):
    archive = tmp_path / "archive.sqlite3"
    archive.write_bytes(b"example")
    for name in ("labels.json", "splits.json"):
        (tmp_path / name).write_bytes(b"{}\n")
    expected = sha256(b"{}\r\n").hexdigest()
    validation = {
        "archives": [bench._archive_evidence(archive)],
        "labelsSha256": expected,
        "splitManifestSha256": expected,
    }
    bench._check_inputs(tmp_path, validation)
    (tmp_path / modified).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        bench._check_inputs(tmp_path, validation)


def test_saved_report_only_scores_the_fixed_holdout_and_matches_its_run_totals():
    report = json.loads(
        (bench.MODEL_PATH.parent / "equipment-ai-flow-detection.json").read_bytes()
    )
    validation = json.loads(bench.VALIDATION_PATH.read_bytes())
    assert report["promotionEligible"] is False and report["mode"] == "SHADOW"
    assert report["inputs"] == {k: validation[k] for k in report["inputs"]}

    def identities(runs):
        return [(r["deviceId"], r["runId"]) for r in runs]

    assert identities(report["runs"]) == identities(
        validation["splits"]["holdout"]["runs"]
    )
    assert report["summary"] == bench.summarize(report["runs"])
    assert sum(r["labeledFrames"] for r in report["runs"]) == 468
    assert report["summary"]["versus"]["persistence"]["receivedGainsSeconds"] == [
        0.0,
        0.0,
    ]
