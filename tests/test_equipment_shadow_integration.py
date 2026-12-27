import json
from datetime import timedelta

import pytest
from test_flow_forecast_shadow import DEVICE, accept, advance, collector, configured

import aegis.module_worker as worker
from aegis.equipment_advisory import shadow_advisory
from aegis.equipment_diagnosis import EquipmentDiagnosis
from aegis.processes import decode_frame

V3 = {"AEGIS_EQUIPMENT_AI_V3": "1"}


def test_optional_shadow_reaches_module_ipc_without_changing_existing_diagnostics():
    plain, plain_now = collector(configured(), evaluate=True)
    active, active_now = collector({**configured(), **V3}, evaluate=True)
    active_now[0] = plain_now[0]
    advance(plain, plain_now)
    advance(active, active_now)
    assert active.warnings() == plain.warnings()
    assert active.connections()[0]["acceptedBatches"] == 3

    both = active.diagnostics(DEVICE)
    diagnosis = both.pop("equipmentDiagnosis")
    advisory = both.pop("controlAdvisory")
    assert both == plain.diagnostics(DEVICE)
    assert diagnosis["frameRef"]["sequence"] == "2"
    assert advisory["diagnosisRef"] == diagnosis["diagnosisId"]
    assert advisory["mode"] == "SHADOW" and advisory["expectedEffect"] is None
    frame = decode_frame(worker.encode_frame(worker.build_frame(active)), DEVICE)
    assert frame.diagnostics["equipmentDiagnosis"] == diagnosis
    assert frame.diagnostics["controlAdvisory"] == advisory


@pytest.mark.parametrize(
    "fault,kind,procedure",
    [
        ("VALVE_TRACKING_FAULT", "INSPECT_VALVE", "review-valve-travel"),
        ("SUPPLY_PRESSURE_FAULT", "INSPECT_SUPPLY", "review-supply-pressure"),
        ("SENSOR_FAULT", "VERIFY_SENSOR", "verify-instrument-reading"),
        ("DOWNSTREAM_LOAD_CHANGE", "CHECK_LOAD", "review-downstream-load"),
        ("NORMAL_STEADY", None, None),
        ("NORMAL_SETPOINT_TRANSIENT", None, None),
        ("UNRESOLVED", None, None),
    ],
)
def test_ipc_binds_shadow_inspection_to_the_diagnosed_fault(fault, kind, procedure):
    active, now = collector({**configured(), **V3}, evaluate=True)
    advance(active, now)
    frame = worker.build_frame(active)
    diagnostics = frame["diagnostics"]
    diagnosis = diagnostics["equipmentDiagnosis"]
    diagnosis["faultClass"] = fault
    diagnosis["reason"] = {
        "SENSOR_FAULT": "SIGNAL_QUALITY",
        "UNRESOLVED": "AMBIGUOUS",
    }.get(fault)
    assert "flowForecast" in diagnostics and "earlyWarning" in diagnostics

    def project(advisory):
        diagnostics["controlAdvisory"] = advisory
        return decode_frame(worker.encode_frame(frame), DEVICE).diagnostics

    valid = shadow_advisory(diagnosis)
    if kind:
        assert valid["action"] == {"kind": kind, "procedureId": procedure}
        valid["proposalId"] = "review-42"
    else:
        assert valid["state"] == ("BLOCKED" if fault == "UNRESOLVED" else "NO_ACTION")
    assert project(valid) == diagnostics

    # Keep frame, diagnosis ID, expiry and all unrelated diagnostics identical.
    expected = {k: v for k, v in diagnostics.items() if k != "controlAdvisory"}
    for other in (
        "VALVE_TRACKING_FAULT",
        "SENSOR_FAULT",
        "NORMAL_STEADY",
        "UNRESOLVED",
    ):
        swapped = shadow_advisory({**diagnosis, "faultClass": other})
        if swapped["action"] != valid["action"] or swapped["state"] != valid["state"]:
            assert project(swapped) == expected
    if kind:
        other_kind, other_procedure = (
            ("VERIFY_SENSOR", "verify-instrument-reading")
            if kind == "INSPECT_VALVE"
            else ("INSPECT_VALVE", "review-valve-travel")
        )
        for change in ({"kind": other_kind}, {"procedureId": other_procedure}):
            assert (
                project({**valid, "action": {**valid["action"], **change}}) == expected
            )


def test_expired_or_failed_scoring_cannot_reuse_previous_advice(monkeypatch):
    active, now = collector(V3, evaluate=True)
    advance(active, now)
    assert "equipmentDiagnosis" in active.diagnostics(DEVICE)
    now[0] += timedelta(seconds=3)
    assert "equipmentDiagnosis" not in active.diagnostics(DEVICE)

    def broken(*args, **kwargs):
        raise RuntimeError("benchmark failure injection")

    monkeypatch.setattr(EquipmentDiagnosis, "accept", broken)
    accept(active, now, 3)
    assert "controlAdvisory" not in active.diagnostics(DEVICE)
    assert active.connections()[0]["acceptedBatches"] == 4
    assert "earlyWarning" in active.diagnostics(DEVICE)


def test_ipc_size_fallback_discards_only_optional_v3(monkeypatch):
    monkeypatch.setattr(worker, "MAX_FRAME_BYTES", 100)
    existing = {"flowForecast": {"state": "READY"}}
    frame = {
        "diagnostics": {
            **existing,
            "equipmentDiagnosis": "a" * 100,
            "controlAdvisory": {},
        }
    }
    assert json.loads(worker.encode_frame(frame))["diagnostics"] == existing
    assert "equipmentDiagnosis" in frame["diagnostics"]
    with pytest.raises(ValueError, match="bounded protocol"):
        worker.encode_frame({"diagnostics": {"earlyWarning": "a" * 100}})


def test_current_degraded_frame_carries_reason_without_previous_advisory():
    active, now = collector(V3)
    accept(active, now, 0)
    assert active.diagnostics(DEVICE)["equipmentDiagnosis"]["state"] == "WARMING"
    for sequence in range(1, 3):
        now[0] += timedelta(seconds=1)
        accept(active, now, sequence)
    assert "controlAdvisory" in active.diagnostics(DEVICE)
    now[0] += timedelta(seconds=1)
    accept(active, now, 3, quality="MISSING")
    frame = decode_frame(worker.encode_frame(worker.build_frame(active)), DEVICE)
    assert frame.diagnostics["equipmentDiagnosis"]["reason"] == "SIGNAL_QUALITY"
    assert frame.diagnostics["equipmentDiagnosis"]["validUntilUtc"] is None
    assert "controlAdvisory" not in frame.diagnostics
