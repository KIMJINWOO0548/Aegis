"""Pin the known simulator limitations without replaying 117 runs in each test."""

import json
from uuid import NAMESPACE_URL, uuid5

import pytest

from scripts import benchmark_equipment_ai_v3 as v3
from scripts import check_equipment_v3_baseline as baseline


def frozen_report():
    path = v3.ROOT / "docs/evidence/equipment-ai-v3-closed-loop.json"
    return json.loads(path.read_bytes())


def test_full_report_includes_trace_hashes_and_rejects_missing_runs():
    report = frozen_report()
    assert baseline.verify_report(report) == (
        "cb56c34ce656ea91396bf43175c6f6ae05afa878c65ae5966b05d79b64b4a8ad"
    )
    tail = report["runs"].pop()
    with pytest.raises(ValueError):
        baseline.verify_report(report)
    tail["traceSha256"] = "0" * 64
    report["runs"].append(tail)
    with pytest.raises(ValueError):
        baseline.verify_report(report)


@pytest.mark.parametrize(
    "seed,steady,over,measured,actual",
    [
        (1701, 392, 280, -0.9914, 1.2807),
        (2897, 396, 284, -0.9927, 1.2803),
        (3923, 395, 283, -0.9922, 1.2803),
    ],
)
def test_negative_sensor_drift_hides_positive_flow_error(
    seed, steady, over, measured, actual
):
    record = baseline.drift_probe(seed)
    assert record["seed"] == seed
    assert record["episodeTicks"] == 420
    assert record["steadyTicks"] == steady
    assert record["steadyAboveToleranceTicks"] == over
    assert record["reversedLastSecondTicks"] == 60
    assert record["measuredMeanErrorLpm"] == measured
    assert record["actualMeanErrorLpm"] == actual


def test_missing_sensor_cannot_certify_recovery_from_settling_alone():
    case = next(c for c in v3.CASES if c.name == "sensor-missing")
    run = v3.evaluate(case, 1701, "PID")
    assert run["settledFromOnsetSeconds"] == 0
    assert run["episodeDiagnosisStates"] == {"UNAVAILABLE": 420}
    assert run["episodeDiagnosisClasses"] == {"NONE": 420}


def test_without_benchmark_approval_a_setpoint_change_remains_unverified():
    case = next(c for c in v3.CASES if c.name == "normal-setpoint-up")
    plant = v3.VirtualPlant(case.scenario, config=v3.PLANT, seed=1701)
    run_id = str(uuid5(NAMESPACE_URL, "setpoint-approval"))
    default, benchmark = v3.EquipmentDiagnosis(), v3.EquipmentDiagnosis()
    approved_transient = False
    for tick in range(v3.ONSET + v3.HERTZ):
        _, ref, rows = v3.data_frame(plant.current, run_id)
        observed = default.accept(rows, frame_ref=ref)
        approved = benchmark.accept(
            rows, frame_ref=ref, approved_setpoint_change=tick == v3.ONSET
        )
        if approved["faultClass"] == "NORMAL_SETPOINT_TRANSIENT":
            approved_transient = True
            assert observed["faultClass"] == "UNRESOLVED"
            assert observed["reason"] == "UNAPPROVED_SETPOINT"
        plant.step()
    assert approved_transient
