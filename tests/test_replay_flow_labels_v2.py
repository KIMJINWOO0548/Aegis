import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.replay_flow_early_warning import Alarm, read_labels, score_alarms

START = datetime(2026, 1, 1, tzinfo=UTC)
RUN = ("device-a", "run-a")


def at(second: int) -> datetime:
    return START + timedelta(seconds=second)


def interval(start: int, end: int, action: int | None = None) -> dict[str, str]:
    result = {"startAtUtc": at(start).isoformat(), "endAtUtc": at(end).isoformat()}
    if action is not None:
        result["actionAtUtc"] = at(action).isoformat()
    return result


def write_labels(tmp_path: Path, *, version: int = 2, **run_fields) -> Path:
    run = {
        "deviceId": RUN[0],
        "runId": RUN[1],
        "fromUtc": at(0).isoformat(),
        "toUtc": at(60).isoformat(),
        "episodes": [],
        **run_fields,
    }
    path = tmp_path / "labels.json"
    path.write_text(
        json.dumps(
            {"schemaVersion": f"flow-early-warning-labels-{version}", "runs": [run]}
        ),
        encoding="utf-8",
    )
    return path


def test_scores_only_confirmed_normal_and_event_exposure(tmp_path: Path):
    path = write_labels(
        tmp_path,
        normalIntervals=[interval(0, 5), interval(20, 24), interval(40, 45)],
        episodes=[interval(10, 20, action=18), interval(30, 40, action=35)],
    )
    seconds = (-1, 0, 4, 5, 9, 12, 14, 20, 24, 45, 60)
    result = score_alarms(
        [Alarm(at(second), at(second + 1)) for second in seconds],
        read_labels(path)[RUN],
        [at(second) for second in seconds],
    )

    assert result["labeledNegativeSeconds"] == 14
    assert result["labeledNegativeReadyBatches"] == 3
    assert result["falseAlarms"] == 3
    assert result["unlabeledSeconds"] == 26
    assert result["ignoredUnlabeledAlerts"] == 4
    assert result["episodesDetected"] == 1
    assert result["episodesMissed"] == 1
    assert result["duplicateAlarmsDuringEpisodes"] == 1

    detected, missed = result["episodes"]
    assert detected["readyBatches"] == 2
    assert detected["detectionDelaySeconds"] == 2
    assert detected["leadBeforeActionSeconds"] == 6
    assert detected["receiptLeadBeforeActionSeconds"] == 5
    assert missed["firstAlarm"] is None
    assert missed["detectionDelaySeconds"] is None
    assert missed.get("leadBeforeActionSeconds") is None
    assert missed.get("receiptLeadBeforeActionSeconds") is None


def test_receipt_can_follow_an_operator_action_at_event_onset(tmp_path: Path):
    path = write_labels(
        tmp_path, normalIntervals=[], episodes=[interval(10, 20, action=10)]
    )
    result = score_alarms([Alarm(at(10), at(12))], read_labels(path)[RUN], [at(10)])

    assert result["falseAlarms"] is None
    assert result["unlabeledSeconds"] == 50
    event = result["episodes"][0]
    assert event["detectionDelaySeconds"] == 0
    assert event["leadBeforeActionSeconds"] == 0
    assert event["receiptLeadBeforeActionSeconds"] == -2


def test_labels_v1_keeps_the_legacy_negative_exposure(tmp_path: Path):
    path = write_labels(tmp_path, version=1, episodes=[interval(10, 20)])
    result = score_alarms([Alarm(at(5), at(6))], read_labels(path)[RUN], [at(5)])

    assert result["labeledNegativeSeconds"] == 50
    assert result["falseAlarms"] == 1
    assert result["episodesMissed"] == 1


@pytest.mark.parametrize(
    ("normal_intervals", "episodes"),
    [
        ([interval(0, 6), interval(5, 9)], [interval(10, 20)]),
        ([interval(20, 24), interval(0, 5)], [interval(10, 20)]),
        ([interval(0, 12)], [interval(10, 20)]),
        ([interval(40, 61)], [interval(10, 20)]),
        ([interval(0, 5)], [interval(10, 20), interval(19, 25)]),
        ([interval(0, 5)], [interval(50, 61)]),
        ([interval(0, 5)], [interval(10, 20, action=9)]),
        ([interval(0, 5)], [interval(10, 20, action=20)]),
    ],
    ids=[
        "normals-overlap",
        "normals-out-of-order",
        "normal-overlaps-event",
        "normal-outside-exposure",
        "events-overlap",
        "event-outside-exposure",
        "action-before-event",
        "action-at-exclusive-end",
    ],
)
def test_rejects_invalid_normal_and_episode_boundaries(
    tmp_path: Path, normal_intervals, episodes
):
    path = write_labels(tmp_path, normalIntervals=normal_intervals, episodes=episodes)
    with pytest.raises(ValueError):
        read_labels(path)


def test_labels_v2_requires_explicit_normal_intervals(tmp_path: Path):
    path = write_labels(tmp_path)
    with pytest.raises(ValueError):
        read_labels(path)
