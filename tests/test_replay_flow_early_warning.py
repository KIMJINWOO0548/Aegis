import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aegis.archive import SCHEMA
from aegis.collector import SIGNAL_UNITS
from aegis.contracts import VERSION, Observation
from scripts.replay_flow_early_warning import (
    Alarm,
    ArchiveBatch,
    Episode,
    Labels,
    compare_run,
    read_archive,
    score_alarms,
)

START = datetime(2026, 1, 1, tzinfo=UTC)


def at(second):
    return START + timedelta(seconds=second)


def alarm(second):
    return Alarm(at(second), at(second + 1))


def flow_batch(second, error=0.0):
    values = {"actualFlowLpm": 10.0 + error, "setpointFlowLpm": 10.0}
    rows = tuple(
        Observation(
            schemaVersion=VERSION,
            observationId=f"{second}:{signal}",
            deviceId="dev",
            signalKey=signal,
            value=values.get(signal, 0.0),
            unit=unit,
            quality="GOOD",
            observedAtUtc=at(second),
            receivedAtUtc=at(second + 1),
            deviceStateVersion=1,
            modeId="PRODUCTION",
        )
        for signal, unit in SIGNAL_UNITS.items()
    )
    return ArchiveBatch("dev", "run", second, at(second), at(second + 1), rows)


def test_replay_feeds_three_comparators_and_labels_do_not_change_alerts():
    frames = [flow_batch(second, 2.0 if second >= 2 else 0) for second in range(8)]
    labels = Labels(at(0), at(7), (Episode(at(2), at(7)),))
    result = compare_run(("dev", "run"), frames, labels)
    unlabeled = compare_run(("dev", "run"), frames, None)
    models = result["models"]

    assert set(models) == {"ewma", "earlyWarning", "sustainedExceedance"}
    for name, model in models.items():
        assert model["alertOnsets"] == unlabeled["models"][name]["alertOnsets"]
    sustained = models["sustainedExceedance"]
    assert sustained["alertOnsets"] == [alarm(4).as_json()]
    assert sustained["labeledMetrics"]["episodes"][0]["detectionDelaySeconds"] == 2
    assert models["ewma"]["labeledMetrics"]["episodesMissed"] == 1


def test_ready_normal_time_does_not_bridge_missing_sequences():
    frames = [flow_batch(second) for second in (0, 1, 4, 5)]
    result = compare_run(("dev", "run"), frames, Labels(at(0), at(5), ()))
    metrics = result["models"]["sustainedExceedance"]["labeledMetrics"]
    assert metrics["labeledNegativeSeconds"] == 5
    assert metrics["labeledNegativeReadySeconds"] == 2
    assert metrics["falseAlarmsPerReadyHour"] == 0
    assert result["commonReadyNormal"]["seconds"] == 0


def test_reports_labeled_false_alarms_first_detection_and_misses():
    labels = Labels(at(5), at(60), (Episode(at(10), at(20)), Episode(at(30), at(40))))
    result = score_alarms(
        [alarm(second) for second in (2, 8, 12, 14, 20, 70)],
        labels,
        [at(second) for second in (8, 12, 14, 20)],
    )

    assert result["falseAlarms"] == 2
    assert result["labeledNegativeReadyBatches"] == 2
    assert result["episodesDetected"] == 1
    assert result["episodesMissed"] == 1
    assert result["duplicateAlarmsDuringEpisodes"] == 1
    assert [episode["detectionDelaySeconds"] for episode in result["episodes"]] == [
        2,
        None,
    ]
    assert [episode["readyBatches"] for episode in result["episodes"]] == [2, 0]


def test_unlabeled_run_does_not_report_false_alarm_or_miss_counts():
    assert score_alarms([alarm(6)], None) is None


def test_no_ready_normal_batches_does_not_claim_zero_false_alarms():
    result = score_alarms([], Labels(at(5), at(60), ()))
    assert result["labeledNegativeReadyBatches"] == 0
    assert result["falseAlarms"] is None


def test_archive_reader_rejects_an_invalid_schema_without_changing_source(
    tmp_path: Path,
):
    path = tmp_path / "archive.sqlite3"
    with sqlite3.connect(path) as db:
        for statement in SCHEMA:
            db.execute(statement)
        # A version-zero database with tables is not an Aegis raw archive.
    db.close()
    before = path.read_bytes()

    with pytest.raises(ValueError, match="integrity validation"):
        list(read_archive(path))

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_reader_includes_committed_wal_snapshots_without_touching_input(tmp_path: Path):
    path = tmp_path / "archive.sqlite3"
    run_id = "cde31655-e760-4c08-8c25-3055286047e4"
    observed, received = at(10).isoformat(), at(11).isoformat()
    snapshot = {
        "protocolVersion": "1.1",
        "source": "SIMULATOR",
        "deviceId": "dev",
        "runId": run_id,
        "sequence": 1,
        "observedAtUtc": observed,
        "deviceStateVersion": 1,
        "modeId": "PRODUCTION",
        "signals": [
            {
                "signalKey": "actualFlowLpm",
                "value": 8,
                "unit": "L/min",
                "quality": "GOOD",
            },
            {"signalKey": "aux0001", "value": 1, "unit": "count", "quality": "GOOD"},
        ],
    }
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("PRAGMA user_version=1")
        db.execute(
            "INSERT INTO raw_batches VALUES(?,?,?,?,?,?,?,?)",
            ("dev", run_id, 1, observed, received, None, None, json.dumps(snapshot)),
        )
        db.commit()
        before = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
        (batch,) = list(read_archive(path))

        assert batch.sequence == 1
        assert batch.received_at == at(11)
        assert [reading.signalKey for reading in batch.rows] == ["actualFlowLpm"]
        assert {file.name: file.read_bytes() for file in tmp_path.iterdir()} == before
