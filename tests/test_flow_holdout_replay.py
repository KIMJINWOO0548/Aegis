from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from aegis.collector import SIGNAL_UNITS
from aegis.contracts import VERSION, Observation
from aegis.flow_risk_model import FEATURES, FlowRiskModel
from scripts.flow_holdout_replay import replay_run
from scripts.replay_flow_early_warning import ArchiveBatch, Episode, Interval, Labels

START = datetime(2026, 1, 1, tzinfo=UTC)
RUN = str(UUID(int=1))
KEY = ("dev", RUN)


def at(second):
    return START + timedelta(seconds=second)


def model():
    return FlowRiskModel.from_json(
        {
            "schemaVersion": "flow-risk-model-1",
            "modelVersion": "flow-risk-logistic-v1",
            "featureSchemaVersion": "flow-risk-features-1",
            "horizonSeconds": 5,
            "features": [
                {
                    "id": key,
                    "unit": unit,
                    "mean": 0,
                    "scale": 1,
                    "weight": 2 if index == 0 else 0,
                }
                for index, (key, unit) in enumerate(FEATURES)
            ],
            "intercept": -1,
            "threshold": 0.5,
            "trainingFingerprint": "a" * 64,
        }
    )


def batch(second, error=0.0, *, receipt=None, quality="GOOD", sequence=None):
    observed = at(second)
    received = at(second + 0.25 if receipt is None else receipt)
    sequence = second if sequence is None else sequence
    values = {"actualFlowLpm": 10.0 + error, "setpointFlowLpm": 10.0}
    rows = tuple(
        Observation(
            schemaVersion=VERSION,
            observationId=f"{RUN}:{sequence}:{signal}",
            deviceId=KEY[0],
            signalKey=signal,
            value=values.get(signal, 0.0),
            unit=unit,
            quality=quality if signal == "actualFlowLpm" else "GOOD",
            observedAtUtc=observed,
            receivedAtUtc=received,
            deviceStateVersion=1,
            modeId="PRODUCTION",
        )
        for signal, unit in SIGNAL_UNITS.items()
    )
    return ArchiveBatch(*KEY, sequence, observed, received, rows)


def test_a_warning_held_across_labels_is_only_one_false_start():
    frames = [batch(second, 2.0 if second >= 3 else 0.0) for second in range(15)]
    labels = Labels(
        at(0),
        at(14),
        (Episode(at(4), at(9), at(6)),),
        (Interval(at(0), at(4)), Interval(at(9), at(14))),
    )
    result = replay_run(KEY, frames, labels, model())

    assert result["labeledFrames"] == 14
    assert result["commonReadyNormalSeconds"] == 7
    shadow = result["models"]["shadow"]
    assert shadow["falseStarts"] == shadow["commonNormalFalseStarts"] == 1
    assert shadow["readyFrames"] == 12
    assert len(shadow["alertOnsets"]) == 1
    assert shadow["events"][0]["status"] == "MISSED"
    assert shadow["events"][0]["preActionReadyFrames"] == 2

    persistence = result["models"]["persistence"]
    assert persistence["falseStarts"] == 0
    event = persistence["events"][0]
    assert event["status"] == "TIMELY"
    assert event["firstAlert"]["observedAtUtc"] == at(5).isoformat()
    assert event["observedLeadSeconds"] == 1
    assert event["receivedLeadSeconds"] == 0.75


def test_an_observed_in_window_alarm_can_be_late_at_receipt():
    frames = [
        batch(
            second,
            2.0 if second >= 3 else 0.0,
            receipt=max(second + 0.25, 4.5) if second >= 3 else None,
        )
        for second in range(10)
    ]
    labels = Labels(
        at(0), at(9), (Episode(at(3), at(8), at(4)),), (Interval(at(0), at(3)),)
    )
    event = replay_run(KEY, frames, labels, model())["models"]["shadow"]["events"][0]

    assert event["status"] == "LATE"
    assert event["observedLeadSeconds"] == 1
    assert event["receivedLeadSeconds"] == -0.5
    assert event["observedDetectionDelaySeconds"] == 0
    assert event["receivedDetectionDelaySeconds"] == 1.5
    assert event["preActionReadyFrames"] == 0


def test_unavailable_pre_action_frames_are_inoperable_instead_of_ready_misses():
    frames = [
        batch(second, quality="BAD" if 2 <= second < 7 else "GOOD")
        for second in range(10)
    ]
    labels = Labels(at(0), at(9), (Episode(at(2), at(7), at(5)),), ())
    models = replay_run(KEY, frames, labels, model())["models"]

    for result in models.values():
        event = result["events"][0]
        assert result["readyFrames"] == 0
        assert result["falseStarts"] is None
        assert event["status"] == "INOPERABLE" and event["preActionReadyFrames"] == 0


def test_stale_receipt_and_lost_sequences_exclude_common_ready_time():
    frames = [
        batch(second, receipt=6.1 if second in (3, 4, 5, 6) else None)
        for second in (0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11)
    ]
    labels = Labels(at(0), at(11), (), (Interval(at(0), at(11)),))
    result = replay_run(KEY, frames, labels, model())

    assert result["staleFrames"] == result["missingSequences"] == 1
    assert result["labeledFrames"] == 10
    assert result["commonReadyNormalSeconds"] == 1
    assert result["models"]["persistence"]["normalReadySeconds"] == 7
    assert result["models"]["shadow"]["readyFrames"] == 3


def test_rejects_mixed_run_and_regressing_receipt():
    labels = Labels(at(0), at(1), (), (Interval(at(0), at(1)),))
    with pytest.raises(ValueError, match="identity"):
        replay_run(("other", RUN), [batch(0), batch(1)], labels, model())
    with pytest.raises(ValueError, match="Receipt"):
        replay_run(KEY, [batch(0, receipt=1), batch(1, receipt=0.75)], labels, model())


def test_aux_only_batch_does_not_poison_the_archive_clock_or_credit_tail_time():
    frames = [replace(batch(0), rows=()), batch(1), batch(2), batch(3)]
    labels = Labels(at(0), at(4), (), (Interval(at(0), at(4)),))
    result = replay_run(KEY, frames, labels, model())

    assert result["labeledFrames"] == 4
    assert result["models"]["v1"]["readyFrames"] == 1
    assert result["models"]["shadow"]["readyFrames"] == 1
    assert result["models"]["persistence"]["normalReadySeconds"] == 2


def test_verified_normal_time_without_any_normal_frames_is_not_counted_as_ready():
    frames = [batch(second) for second in range(5)]
    labels = Labels(at(0), at(4), (), (Interval(at(2.25), at(2.75)),))
    result = replay_run(KEY, frames, labels, model())

    assert result["commonReadyNormalSeconds"] == result["commonReadyNormalFrames"] == 0
    assert all(item["falseStarts"] is None for item in result["models"].values())
