import json
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from aegis.api import create_app
from aegis.collector import SIGNAL_UNITS, Collector, RawSnapshot, SourceConfig
from aegis.flow_risk_model import FlowRiskModel
from aegis.module_worker import build_frame
from aegis.processes import ProcessCollector, decode_frame

TOKEN = "a" * 32
DEVICE = "FLOW-TEST"
MODEL = (
    Path(__file__).resolve().parents[1]
    / "docs/evidence/flow-risk-logistic-v1-model.json"
)
SOURCES = [SourceConfig(deviceId=DEVICE, baseUrl="http://127.0.0.1:8761")]


def configured():
    return {
        "AEGIS_FLOW_FORECAST_MODEL": str(MODEL),
        "AEGIS_FLOW_FORECAST_SHA256": sha256(MODEL.read_bytes()).hexdigest(),
    }


def collector(options=None, *, evaluate=False):
    start = datetime.now(UTC) - timedelta(seconds=2)
    now = [start]
    collector = Collector(
        SOURCES,
        {"AEGIS_EMULATOR_TOKEN": TOKEN, **(options or {})},
        utc_now=lambda: now[0],
        # HTTP client startup must not age a sample on the simulated timeline.
        monotonic=lambda: (now[0] - start).total_seconds(),
        evaluate=evaluate,
    )
    return collector, now


def accept(source, now, sequence, *, run=1, quality="GOOD", observed=None):
    at = observed or now[0]
    values = {
        "actualFlowLpm": 9.0 + sequence * 0.1,
        "setpointFlowLpm": 10.0,
        "supplyPressureKpa": 250.0 + sequence,
        "valveCommandPct": 50.0,
        "valveFeedbackPct": 49.0,
        "motorCurrentAmp": 3.0,
        "temperatureC": 26.0,
        "cycleCount": sequence,
    }
    snapshot = RawSnapshot.model_validate(
        {
            "protocolVersion": "1.1",
            "source": "SIMULATOR",
            "deviceId": DEVICE,
            "runId": str(UUID(int=run)),
            "sequence": sequence,
            "observedAtUtc": at,
            "deviceStateVersion": 1,
            "modeId": "PRODUCTION",
            "signals": [
                {
                    "signalKey": key,
                    "value": value,
                    "unit": SIGNAL_UNITS[key],
                    "quality": quality if key == "actualFlowLpm" else "GOOD",
                }
                for key, value in values.items()
            ],
        }
    )
    source._accept(0, snapshot, received=now[0])


def advance(source, now):
    for sequence in range(3):
        if sequence:
            now[0] += timedelta(seconds=1)
        accept(source, now, sequence)


def forecast(source):
    return source.diagnostics(DEVICE)["flowForecast"]


def test_shadow_opt_in_does_not_enable_or_change_existing_alerts(tmp_path):
    plain, plain_now = collector()
    shadow, shadow_now = collector(configured())
    advance(plain, plain_now)
    advance(shadow, shadow_now)

    baseline = plain.diagnostics(DEVICE)
    candidate = shadow.diagnostics(DEVICE)
    result = candidate.pop("flowForecast")
    assert baseline == candidate and not baseline["enabled"]
    assert plain.warnings() == shadow.warnings() == []
    assert result["schemaVersion"] == "flow-forecast-1"
    assert result["mode"] == "SHADOW" and result["state"] == "READY"
    assert result["observedAtUtc"] == shadow_now[0].isoformat()
    assert 0 <= result["riskScore"] <= 1
    assert len(result["evidence"]) == 3
    magnitudes = [abs(item["contribution"]) for item in result["evidence"]]
    assert magnitudes == sorted(magnitudes, reverse=True)

    app = create_app(TOKEN, tmp_path / "runtime.jsonl", collector=shadow)
    client = TestClient(app, base_url="http://localhost")
    response = client.get(
        f"/v1/devices/{DEVICE}/diagnostics", headers={"X-Aegis-Token": TOKEN}
    )
    assert response.status_code == 200
    assert response.json()["flowForecast"] == result
    shadow_now[0] += timedelta(seconds=4)
    expired = client.get(
        f"/v1/devices/{DEVICE}/diagnostics", headers={"X-Aegis-Token": TOKEN}
    )
    assert expired.status_code == 200
    forecast_after_expiry = expired.json()["flowForecast"]
    assert forecast_after_expiry["reason"] == "INACTIVE"
    assert forecast_after_expiry["riskScore"] is None
    assert forecast_after_expiry["evidence"] == []


def test_unapproved_artifact_and_scoring_failure_are_local_to_shadow(monkeypatch):
    source, now = collector(
        {**configured(), "AEGIS_FLOW_FORECAST_SHA256": "0" * 64}, evaluate=True
    )
    advance(source, now)
    assert forecast(source)["reason"] == "MODEL_HASH_MISMATCH"
    assert source.diagnostics(DEVICE)["earlyWarning"]["state"] == "READY"
    assert source.connections()[0]["acceptedBatches"] == 3

    def broken(_self, _raw):
        raise RuntimeError("internal candidate runner error")

    monkeypatch.setattr(FlowRiskModel, "score_with_contributions", broken)
    source, now = collector(configured(), evaluate=True)
    advance(source, now)
    result = forecast(source)
    assert result["state"] == "UNAVAILABLE" and result["reason"] == "SCORING_FAILED"
    assert result["riskScore"] is None and result["evidence"] == []
    assert source.diagnostics(DEVICE)["earlyWarning"]["state"] == "READY"
    assert source.connections()[0]["acceptedBatches"] == 3


@pytest.mark.parametrize("failure", ["partial", "missing", "invalid"])
def test_invalid_local_model_configuration_never_exposes_score(tmp_path, failure):
    model = tmp_path / "invalid-model.json"
    payload = b'{"schemaVersion":"unsupported"}'
    options = {"AEGIS_FLOW_FORECAST_MODEL": str(model)}
    if failure != "partial":
        options["AEGIS_FLOW_FORECAST_SHA256"] = sha256(payload).hexdigest()
    if failure == "invalid":
        model.write_bytes(payload)
    source, _ = collector(options)
    result = forecast(source)
    assert result["state"] == "UNAVAILABLE"
    assert result["riskScore"] is None and result["threshold"] is None
    assert result["evidence"] == []
    assert (
        result["reason"]
        == {
            "partial": "CONFIGURATION_INVALID",
            "missing": "MODEL_UNAVAILABLE",
            "invalid": "MODEL_INVALID",
        }[failure]
    )


def test_source_run_bad_quality_and_expiry_clear_old_shadow_evidence():
    source, now = collector(configured())
    advance(source, now)
    assert forecast(source)["state"] == "READY"

    # A replacement source can restart on an older clock without preserving the old window.
    accept(source, now, 0, run=2, observed=now[0] - timedelta(seconds=0.5))
    assert forecast(source)["state"] == "WARMING"
    for sequence in (1, 2):
        now[0] += timedelta(seconds=1)
        accept(source, now, sequence, run=2)
    assert forecast(source)["state"] == "READY"

    now[0] += timedelta(seconds=1)
    accept(source, now, 3, run=2, quality="BAD")
    result = forecast(source)
    assert result["state"] == "UNAVAILABLE" and result["reason"] == "INVALID_INPUT"
    assert result["riskScore"] is None and result["evidence"] == []
    for sequence in (4, 5, 6):
        now[0] += timedelta(seconds=1)
        accept(source, now, sequence, run=2)
    assert forecast(source)["state"] == "READY"

    now[0] += timedelta(seconds=4)
    result = forecast(source)
    assert result["state"] == "UNAVAILABLE" and result["reason"] == "INACTIVE"
    assert result["riskScore"] is None and result["evidence"] == []


def test_worker_drops_only_malformed_optional_forecast_and_masks_stale_ipc(tmp_path):
    source, now = collector(configured())
    advance(source, now)
    payload = build_frame(source)
    decoded = decode_frame(json.dumps(payload).encode() + b"\n", DEVICE)
    result = decoded.diagnostics["flowForecast"]

    supervisor = ProcessCollector(SOURCES, tmp_path)
    worker = supervisor._workers[0]
    worker.process = SimpleNamespace(poll=lambda: None)
    worker.state = "RUNNING"
    worker.summary = (decoded, time.monotonic())
    assert supervisor.diagnostics(DEVICE)["flowForecast"] == result
    worker.summary = (decoded, time.monotonic() - 4)
    stale = supervisor.diagnostics(DEVICE)["flowForecast"]
    assert stale["state"] == "UNAVAILABLE" and stale["riskScore"] is None
    assert stale["evidence"] == [] and result["state"] == "READY"

    payload["diagnostics"]["flowForecast"]["riskScore"] = 5
    decoded = decode_frame(json.dumps(payload).encode() + b"\n", DEVICE)
    assert "flowForecast" not in decoded.diagnostics
    assert len(decoded.observations) == 8
    assert decoded.connection["acceptedBatches"] == 3


@pytest.mark.parametrize("mismatch", ["forecastTime", "receipt", "inputRun", "tagUnit"])
def test_ipc_discards_forecast_bound_to_different_source_frame(mismatch):
    source, now = collector(configured())
    advance(source, now)
    payload = build_frame(source)
    past = (now[0] - timedelta(seconds=1)).isoformat()
    if mismatch == "forecastTime":
        payload["diagnostics"]["flowForecast"]["observedAtUtc"] = past
    elif mismatch == "receipt":
        payload["observations"][0]["receivedAtUtc"] = past
    elif mismatch == "inputRun":
        payload["observations"][0]["observationId"] = f"{UUID(int=7)}:2:setpointFlowLpm"
    else:
        payload["observations"][0]["unit"] = "kPa"
    decoded = decode_frame(json.dumps(payload).encode() + b"\n", DEVICE)
    assert "flowForecast" not in decoded.diagnostics
    assert len(decoded.observations) == 8
