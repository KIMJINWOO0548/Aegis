from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from aegis.contracts import VERSION, Observation
from aegis.equipment_diagnosis import EquipmentDiagnosis

ORIGIN = datetime(2026, 2, 2, 12, tzinfo=UTC)
SIGNALS = {
    "actualFlowLpm": (10.0, "L/min"),
    "setpointFlowLpm": (10.0, "L/min"),
    "supplyPressureKpa": (250.0, "kPa"),
    "valveCommandPct": (50.0, "%"),
    "valveFeedbackPct": (50.0, "%"),
}


def frame(
    sequence,
    at,
    *,
    run=1,
    mode="PRODUCTION",
    version=1,
    quality=None,
    received_delay=0.01,
    **changes,
):
    device = "test-rca"
    stamp = ORIGIN + timedelta(seconds=at)
    run_id = str(UUID(int=run))
    reference = {
        "deviceId": device,
        "runId": run_id,
        "sequence": str(sequence),
        "deviceStateVersion": version,
        "modeId": mode,
        "observedAtUtc": stamp.isoformat(),
    }
    rows = [
        Observation(
            schemaVersion=VERSION,
            observationId=f"{run_id}:{sequence}:{key}",
            deviceId=device,
            signalKey=key,
            value=changes.get(key, original),
            unit=unit,
            observedAtUtc=stamp,
            receivedAtUtc=stamp + timedelta(seconds=received_delay),
            quality=(quality or {}).get(key, "GOOD"),
            deviceStateVersion=version,
            modeId=mode,
        )
        for key, (original, unit) in SIGNALS.items()
    ]
    return rows, reference


def accept(monitor, sequence, at, *, approved=False, **changes):
    rows, reference = frame(sequence, at, **changes)
    result = monitor.accept(
        iter(rows), frame_ref=reference, approved_setpoint_change=approved
    )
    assert result["frameRef"] == reference
    assert result["faultConfidence"] is None
    return result


def warm(monitor, **changes):
    assert accept(monitor, 1, 0, **changes)["state"] == "WARMING"
    assert accept(monitor, 2, 0.5, **changes)["state"] == "WARMING"
    return accept(monitor, 3, 1, **changes)


def test_stable_frame_contract_and_ids_are_reproducible():
    first, second = (warm(EquipmentDiagnosis()) for _ in range(2))

    assert first == second
    assert set(first) == {
        "schemaVersion",
        "diagnosisId",
        "modelVersion",
        "featureSchemaVersion",
        "frameRef",
        "state",
        "faultClass",
        "faultConfidence",
        "evidence",
        "reason",
        "validUntilUtc",
    }
    assert first["schemaVersion"] == "equipment-diagnosis-1"
    assert first["modelVersion"] == "equipment-rca-rules-v1"
    assert first["featureSchemaVersion"] == "equipment-rca-features-1"
    assert first["diagnosisId"]
    assert first["state"] == "READY" and first["faultClass"] == "NORMAL_STEADY"
    assert first["reason"] is None
    assert datetime.fromisoformat(first["validUntilUtc"]) > ORIGIN + timedelta(
        seconds=1
    )
    assert 1 <= len(first["evidence"]) <= 3


def test_returned_frame_reference_cannot_modify_the_monitors_identity():
    monitor = EquipmentDiagnosis()
    result = warm(monitor)
    result["frameRef"]["sequence"] = "999"

    assert monitor.invalidate()["frameRef"]["sequence"] == "3"


def test_static_valve_error_has_no_excitation_and_cannot_identify_a_stuck_valve():
    result = warm(EquipmentDiagnosis(), valveCommandPct=60, valveFeedbackPct=50)

    assert result["state"] == "READY"
    assert result["faultClass"] == "UNRESOLVED"
    assert result["reason"] == "INSUFFICIENT_EXCITATION"


def test_sustained_valve_residual_after_observed_command_is_a_tracking_hypothesis():
    monitor = EquipmentDiagnosis()
    warm(monitor)

    beginning = accept(monitor, 4, 1.5, valveCommandPct=61)
    accept(monitor, 5, 2, valveCommandPct=61)
    result = accept(monitor, 6, 2.5, valveCommandPct=61)

    assert beginning["faultClass"] == "UNRESOLVED"
    assert result["faultClass"] == "VALVE_TRACKING_FAULT"
    assert {item["featureId"] for item in result["evidence"]} >= {
        "valveTrackingErrorPct"
    }


def test_observed_pressure_drop_then_flow_loss_is_distinct_from_unexplained_flow():
    pressure, unexplained = EquipmentDiagnosis(), EquipmentDiagnosis()
    for monitor in (pressure, unexplained):
        warm(monitor)

    first = accept(pressure, 4, 1.5, supplyPressureKpa=215)
    result = accept(pressure, 5, 2, supplyPressureKpa=215, actualFlowLpm=8)
    accept(unexplained, 4, 1.5)
    flow_only = accept(unexplained, 5, 2, actualFlowLpm=8)

    assert first["faultClass"] == "UNRESOLVED"
    assert result["faultClass"] == "SUPPLY_PRESSURE_FAULT"
    assert flow_only["faultClass"] == "UNRESOLVED"


def test_simultaneous_pressure_and_flow_changes_do_not_establish_causal_order():
    monitor = EquipmentDiagnosis()
    warm(monitor)

    result = accept(monitor, 4, 1.5, supplyPressureKpa=215, actualFlowLpm=8)

    assert result["faultClass"] == "UNRESOLVED"
    assert result["reason"] == "AMBIGUOUS"


def test_witnessed_pressure_deficit_remains_until_recovery_or_invalidation():
    monitor = EquipmentDiagnosis()
    warm(monitor)
    accept(monitor, 4, 1.5, supplyPressureKpa=215)
    for seq in range(5, 13):
        result = accept(
            monitor, seq, (seq - 1) / 2, supplyPressureKpa=215, actualFlowLpm=8
        )

    assert result["faultClass"] == "SUPPLY_PRESSURE_FAULT"
    assert result["evidence"][0]["value"] == -35

    recovered = accept(monitor, 13, 6)
    assert recovered["faultClass"] != "SUPPLY_PRESSURE_FAULT"
    assert monitor.invalidate()["state"] == "UNAVAILABLE"
    restarted = accept(monitor, 14, 6.5, supplyPressureKpa=215, actualFlowLpm=8)
    assert restarted["state"] == "WARMING" and restarted["faultClass"] is None


def test_competing_pressure_and_valve_explanations_remain_unresolved():
    monitor = EquipmentDiagnosis()
    warm(monitor)
    accept(monitor, 4, 1.5, valveCommandPct=61, supplyPressureKpa=215)
    accept(monitor, 5, 2, valveCommandPct=61, supplyPressureKpa=215, actualFlowLpm=8)
    result = accept(
        monitor, 6, 2.5, valveCommandPct=61, supplyPressureKpa=215, actualFlowLpm=8
    )

    assert result["faultClass"] == "UNRESOLVED"
    assert result["reason"] == "AMBIGUOUS"


def test_normal_setpoint_transient_needs_an_approved_change_and_observed_response():
    approved, unapproved = EquipmentDiagnosis(), EquipmentDiagnosis()
    for monitor in (approved, unapproved):
        warm(monitor)
    step = accept(approved, 4, 1.5, approved=True, setpointFlowLpm=12)
    accept(unapproved, 4, 1.5, setpointFlowLpm=12)
    first = accept(approved, 5, 2, setpointFlowLpm=12, actualFlowLpm=10.8)
    second = accept(
        unapproved, 5, 2, approved=True, setpointFlowLpm=12, actualFlowLpm=10.8
    )

    assert step["faultClass"] == "UNRESOLVED"
    assert first["faultClass"] == "NORMAL_SETPOINT_TRANSIENT"
    assert second["faultClass"] == "UNRESOLVED"
    assert second["reason"] == "UNAPPROVED_SETPOINT"


def test_quality_flag_is_measurement_evidence_missing_quality_does_not_name_a_cause():
    monitor = EquipmentDiagnosis()
    warm(monitor)

    bad = accept(monitor, 4, 1.5, quality={"actualFlowLpm": "BAD"})
    missing = accept(
        monitor, 5, 2, quality={"actualFlowLpm": "MISSING"}, actualFlowLpm=None
    )
    recovery = accept(monitor, 6, 2.5)

    assert bad["faultClass"] == "SENSOR_FAULT"
    assert bad["evidence"] == [
        {"featureId": "badMeasurementCount", "value": 1, "unit": "count"}
    ]
    assert missing["state"] == "UNAVAILABLE" and missing["faultClass"] is None
    assert missing["evidence"] == [] and missing["validUntilUtc"] is None
    assert recovery["state"] == "WARMING"


@pytest.mark.parametrize(
    "sequence,at,context,state",
    [
        (5, 1.5, {}, "WARMING"),
        (4, 3.0, {}, "WARMING"),
        (1, 1.5, {"run": 2}, "WARMING"),
        (4, 1.5, {"version": 2}, "WARMING"),
        (4, 1.5, {"mode": "MAINTENANCE"}, "UNAVAILABLE"),
        (3, 1.5, {}, "UNAVAILABLE"),
        (4, 1.0, {}, "UNAVAILABLE"),
    ],
)
def test_source_discontinuities_do_not_reuse_evidence(sequence, at, context, state):
    monitor = EquipmentDiagnosis()
    assert warm(monitor)["state"] == "READY"

    result = accept(monitor, sequence, at, **context)

    assert result["state"] == state
    assert result["faultClass"] is None and not result["evidence"]


def test_mixed_frame_and_duplicate_required_signal_cannot_reuse_prior_result():
    monitor = EquipmentDiagnosis()
    warm(monitor)
    rows, reference = frame(4, 1.5)
    rows[0] = rows[0].model_copy(
        update={"observationId": "unauthenticated-run:4:actualFlowLpm"}
    )

    mixed = monitor.accept(rows, frame_ref=reference)
    rows, reference = frame(5, 2)
    duplicate = monitor.accept([*rows, rows[0]], frame_ref=reference)

    assert mixed["state"] == duplicate["state"] == "UNAVAILABLE"
    assert mixed["evidence"] == duplicate["evidence"] == []


def test_queued_or_regressing_receipts_cannot_emit_a_current_hypothesis():
    queued = EquipmentDiagnosis()
    warm(queued)
    old_on_arrival = accept(queued, 4, 1.5, received_delay=3)

    regressed = EquipmentDiagnosis()
    warm(regressed, received_delay=1.0)
    backward_receipt = accept(regressed, 4, 1.5, received_delay=0.25)

    for result in (old_on_arrival, backward_receipt):
        assert result["state"] == "UNAVAILABLE"
        assert result["faultClass"] is None and result["validUntilUtc"] is None


def test_high_rate_contiguous_samples_warm_over_time_without_unbounded_history():
    monitor = EquipmentDiagnosis()
    for index in range(300):
        result = accept(monitor, index + 1, index / 100)
        if index < 100:
            assert result["state"] == "WARMING"

    assert result["faultClass"] == "NORMAL_STEADY"
