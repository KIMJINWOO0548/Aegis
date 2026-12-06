import json
from datetime import UTC, datetime, timedelta
from math import exp

import pytest

from aegis.contracts import VERSION, Observation
from aegis.flow_risk_model import (
    FEATURE_SCHEMA_VERSION,
    FEATURES,
    HORIZON_SECONDS,
    SUPPORTED_MODE_IDS,
    FlowRiskFeatures,
    FlowRiskModel,
)

START = datetime(2026, 1, 1, tzinfo=UTC)


def batch(
    second, residual=0.0, pressure=250.0, *, setpoint=10.0, mode="PRODUCTION", state=1
):
    at = START + timedelta(seconds=second)
    signals = (
        ("actualFlowLpm", setpoint + residual, "L/min"),
        ("setpointFlowLpm", setpoint, "L/min"),
        ("supplyPressureKpa", pressure, "kPa"),
        ("valveCommandPct", 50.0, "%"),
        ("valveFeedbackPct", 48.5, "%"),
    )
    return [
        Observation(
            schemaVersion=VERSION,
            observationId=f"test:{second}:{key}",
            deviceId="DEV",
            signalKey=key,
            value=value,
            unit=unit,
            observedAtUtc=at,
            receivedAtUtc=at,
            quality="GOOD",
            deviceStateVersion=state,
            modeId=mode,
        )
        for key, value, unit in signals
    ]


def test_extracts_causal_features_in_the_shared_order():
    features = FlowRiskFeatures()
    assert features.accept(batch(0, 0.5, 250)) is None
    assert features.accept(batch(0.5, 1.5, 251)) is None
    current = features.accept(batch(1, 2.5, 254))

    assert current == pytest.approx((2.5, 2.0, 1.5, 4.0, -1.5))
    assert features.accept(batch(0.75, 50, 500)) is None  # Ignore late input.
    assert features.accept(batch(1.5, 3.5, 256)) == pytest.approx(
        (3.5, 2.0, 2.0, 6.0, -1.5)
    )
    assert current == pytest.approx((2.5, 2.0, 1.5, 4.0, -1.5))


def test_latest_frame_replaces_an_earlier_observation_in_same_bucket():
    features = FlowRiskFeatures()
    assert features.accept(batch(0, 25, 200)) is None
    assert features.accept(batch(0.025, 0, 250)) is None
    assert features.accept(batch(0.525, 1, 252)) is None
    assert features.accept(batch(1.025, 2, 255)) == pytest.approx((2, 2, 1, 5, -1.5))


def test_waits_for_one_second_and_discards_observations_older_than_three_seconds():
    features = FlowRiskFeatures()
    assert features.accept(batch(0, -6, 240)) is None
    assert features.accept(batch(0.5, -3, 245)) is None
    assert features.accept(batch(0.99, -1, 248)) is None
    assert features.accept(batch(1, 0, 250)) is not None
    features.accept(batch(2, 1, 251))
    features.accept(batch(3, 2, 252))
    assert features.accept(batch(4, 3, 253)) == pytest.approx((3, 1, 1.5, 3, -1.5))


@pytest.mark.parametrize(
    "issue", ["missing", "duplicate", "quality", "unit", "range", "alignment", "mode"]
)
def test_invalid_required_observation_clears_a_ready_window(issue):
    features = FlowRiskFeatures()
    features.accept(batch(0))
    features.accept(batch(0.5))
    assert features.accept(batch(1)) is not None

    bad = batch(1.5, mode="SETUP" if issue == "mode" else "PRODUCTION")
    pressure = bad[2]
    if issue == "missing":
        del bad[2]
    elif issue == "duplicate":
        bad.append(pressure)
    elif issue in {"quality", "unit", "range", "alignment"}:
        mutation = {
            "quality": {"quality": "BAD"},
            "unit": {"unit": "bar"},
            "range": {"value": 2001.0},
            "alignment": {"observedAtUtc": START},
        }[issue]
        bad[2] = pressure.model_copy(update=mutation)

    assert features.accept(bad) is None
    assert features.accept(batch(2)) is None
    assert features.accept(batch(2.5)) is None
    assert features.accept(batch(3)) is not None


@pytest.mark.parametrize("boundary", ["sequence", "gap", "state", "setpoint"])
def test_discontinuity_starts_the_new_window_with_the_current_batch(boundary):
    features = FlowRiskFeatures()
    features.accept(batch(0))
    features.accept(batch(0.5))
    assert features.accept(batch(1)) is not None

    start = 2.51 if boundary == "gap" else 1.5
    context = {
        "state": 2 if boundary == "state" else 1,
        "setpoint": 10.25 if boundary == "setpoint" else 10.0,
    }
    assert (
        features.accept(batch(start, **context), continuous=boundary != "sequence")
        is None
    )
    assert features.accept(batch(start + 0.5, **context)) is None
    assert features.accept(batch(start + 1, **context)) is not None


def artifact():
    return {
        "schemaVersion": "flow-risk-model-1",
        "modelVersion": "flow-risk-logistic-v1",
        "featureSchemaVersion": FEATURE_SCHEMA_VERSION,
        "horizonSeconds": HORIZON_SECONDS,
        "features": [
            {"id": key, "unit": unit, "mean": 1, "scale": 2, "weight": i + 1}
            for i, (key, unit) in enumerate(FEATURES)
        ],
        "intercept": -0.5,
        "threshold": 0.6,
        "trainingFingerprint": "a1" * 32,
        "sourceDeclaration": "SIMULATOR",
        "validationReportSchemaVersion": "flow-risk-validation-1",
        "supportedModeIds": list(SUPPORTED_MODE_IDS),
    }


def test_loads_and_scores_the_trainer_artifact(tmp_path):
    path = tmp_path / "model.json"
    path.write_text(json.dumps(artifact()), encoding="utf-8")
    model = FlowRiskModel.load(path)

    assert model.threshold == 0.6
    assert model.score((3.0, 1.0, 1.0, 1.0, 1.0)) == pytest.approx(1 / (1 + exp(-0.5)))
    assert model.score((10000.0,) * 5) == 1.0
    assert model.score((-10000.0,) * 5) == 0.0
    with pytest.raises(ValueError):
        model.score((1.0,))
    with pytest.raises(ValueError):
        model.score((float("nan"), 0, 0, 0, 0))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("horizonSeconds", 4),
        ("featureSchemaVersion", "unknown"),
        ("trainingFingerprint", "A" * 64),
        ("intercept", float("nan")),
        ("threshold", 1.1),
        ("threshold", True),
        ("supportedModeIds", ["SETUP"]),
        ("extra", "unknown"),
    ],
)
def test_rejects_invalid_artifact_metadata(key, value):
    with pytest.raises(ValueError):
        FlowRiskModel.from_json({**artifact(), key: value})


def test_rejects_reordered_features_invalid_scaling_and_duplicate_json_members():
    data = artifact()
    data["features"].reverse()
    with pytest.raises(ValueError):
        FlowRiskModel.from_json(data)

    data = artifact()
    data["features"][0]["scale"] = 0
    with pytest.raises(ValueError):
        FlowRiskModel.from_json(data)

    duplicate = json.dumps(artifact()).replace(
        '"threshold": 0.6', '"threshold": 0.6, "threshold": 0.7'
    )
    with pytest.raises(ValueError, match="Duplicate"):
        FlowRiskModel.from_json(duplicate)
