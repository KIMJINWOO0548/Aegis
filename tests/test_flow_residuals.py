from dataclasses import replace
from math import expm1

import pytest

from aegis.flow_direction import FlowFrame, Reading
from aegis.flow_residuals import FlowResidualMonitor


def observe(
    monitor,
    tick,
    *,
    primary=10,
    reference=10,
    downstream=110,
    supply=250,
    command=50,
    feedback=50,
    transition="STEADY",
    group="supply",
    quality="GOOD",
    certified=True,
    time_shift=0,
):
    def reading(value, unit, source):
        return Reading(value, unit, source, tick, "GOOD", True)

    frame = FlowFrame(
        tick,
        10,
        reading(primary, "L/min", "main"),
        reading(reference, "L/min", "ref"),
        reading(downstream, "kPa", "down"),
        transition,
        certified,
    )
    head = replace(
        reading(supply, "kPa", group), quality=quality, tick=tick + time_shift
    )
    return monitor.accept(
        frame,
        supply=head,
        command=reading(command, "%", "cmd"),
        feedback=reading(feedback, "%", "pos"),
    )


def test_persistent_pressure_and_meter_evidence_survive_approved_transition():
    monitor = FlowResidualMonitor()
    results = [
        observe(monitor, tick, primary=9, supply=205, transition="APPROVED")
        for tick in range(6)
    ]
    assert all(not r.candidates for r in results[:-1])
    result = results[-1]
    assert result.state == "MULTIPLE"
    assert set(result.candidates) == {"SUPPLY_PRESSURE_CHANGE", "METER_DISAGREEMENT"}
    evidence = {e.feature: e for e in result.evidence}
    assert evidence["r_meter"].value == -1
    assert evidence["r_supply"].value == -45
    assert evidence["r_load"].value == 0
    assert evidence["r_meter"].consecutive == 6
    assert "VALVE_TRACKING" not in result.candidates


def test_load_and_sensor_conflict_are_distinct_and_no_faulty_meter_is_named():
    monitor = FlowResidualMonitor()
    for tick in range(6):
        result = observe(monitor, tick, downstream=160)
    assert result.candidates == ("DOWNSTREAM_LOAD_CHANGE",)
    assert result.state == "SUPPORTED"
    for tick in range(6, 15):
        result = observe(monitor, tick, primary=9, downstream=160)
    assert result.state == "COMPETING"
    assert result.candidates == ()
    assert result.reason == "CONFLICTING_EVIDENCE"


@pytest.mark.parametrize(
    "bad",
    [
        {"time_shift": -1},
        {"group": " REF "},
        {"quality": "STALE"},
        {"certified": False},
        {"transition": "UNVERIFIED"},
        {"feedback": float("nan")},
        {"command": 110},
        {"supply": None},
    ],
)
def test_invalid_data_erases_accumulation(bad):
    monitor = FlowResidualMonitor()
    for tick in range(5):
        observe(monitor, tick, primary=9)
    invalid = observe(monitor, 5, **bad)
    assert invalid.state == "UNKNOWN"
    assert not invalid.candidates
    assert not observe(monitor, 6, primary=9).candidates


def test_gap_new_provenance_and_sign_change_do_not_extend_a_run():
    monitor = FlowResidualMonitor()
    for tick in range(5):
        observe(monitor, tick, primary=9)
    assert not observe(monitor, 6, primary=9).candidates
    for tick in range(7, 11):
        observe(monitor, tick, primary=9)
    assert not observe(monitor, 11, primary=9, group="other").candidates
    for tick in range(12, 16):
        observe(monitor, tick, primary=9, group="other")
    assert not observe(monitor, 16, primary=11, group="other").candidates
    for tick in range(17, 22):
        result = observe(monitor, tick, primary=11, group="other")
    assert result.candidates == ("METER_DISAGREEMENT",)
    monitor.reset()
    assert not observe(monitor, 22, primary=11, group="other").candidates


def test_valve_tracking_requires_motion_and_compares_with_dynamic_response():
    normal, stuck, quiet = (
        FlowResidualMonitor(),
        FlowResidualMonitor(),
        FlowResidualMonitor(),
    )
    feedback = 50
    for tick in range(30):
        command = 50 + tick / 2
        feedback += (command - feedback) * -expm1(-1 / 60 / 0.25)
        normal_result = observe(normal, tick, command=command, feedback=feedback)
        stuck_result = observe(stuck, tick, command=command, feedback=50)
        quiet_result = observe(quiet, tick)
        assert not normal_result.candidates
        assert not quiet_result.candidates
    assert normal_result.state == "NO_RESIDUAL"
    assert quiet_result.state == "UNEXCITED"
    assert stuck_result.candidates == ("VALVE_TRACKING",)


@pytest.mark.parametrize("restart", ["initial", "gap", "bad-quality", "jump"])
def test_normal_response_after_reanchoring_does_not_imply_tracking_fault(restart):
    monitor = FlowResidualMonitor()
    if restart != "initial":
        observe(monitor, 0, command=50 if restart == "jump" else 60)
    if restart == "bad-quality":
        observe(monitor, 1, command=60, quality="STALE")
    start = 1 if restart == "jump" else 2
    feedback = 50.0
    for offset in range(7):
        command = 60 + offset * 0.7
        if offset:
            feedback += (command - feedback) * -expm1(-1 / 60 / 0.25)
        result = observe(monitor, start + offset, command=command, feedback=feedback)
    assert "VALVE_TRACKING" not in result.candidates
    assert result.state == "NO_RESIDUAL"
    assert result.evidence[-1].value == pytest.approx(0)


def test_abrupt_command_outside_pid_envelope_does_not_imply_valve_fault():
    monitor = FlowResidualMonitor()
    for tick in range(15):
        result = observe(monitor, tick, command=50 if tick < 7 else 0)
    assert not result.candidates
    assert result.state == "UNEXCITED"
