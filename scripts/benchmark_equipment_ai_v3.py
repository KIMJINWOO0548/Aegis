"""Deterministic paired Aegis virtual-plant benchmark. No network or external I/O."""

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from aegis.contracts import VERSION, Observation
from aegis.equipment_advisory import (
    POLICY_VERSION,
    LabApproval,
    LabContext,
    LabGuard,
    LabLimits,
)
from aegis.equipment_diagnosis import MODEL_VERSION, EquipmentDiagnosis
from scripts.flow_persistence_baseline import SustainedExceedance

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "emulators/Aegis.Emulator"))
from aegis_emulator.plant import (
    DOWNSTREAM_LOAD,
    SENSOR_BIAS,
    SENSOR_DRIFT,
    SENSOR_MISSING,
    SUPPLY_LOSS,
    SUPPLY_OSCILLATION,
    VALVE_LAG,
    VALVE_STICTION,
    Fault,
    PlantConfig,
    Scenario,
    SetpointChange,
    VirtualPlant,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
DEVICE = "VIRTUAL-FLOW"
HERTZ = 60
DURATION_TICKS = 20 * HERTZ
ONSET = 3 * HERTZ
END = 10 * HERTZ
DWELL_TICKS = 2 * HERTZ
APPROVAL_DELAY = HERTZ // 4
TOLERANCE_LPM = 0.25
PLANT = PlantConfig(dt_seconds=1 / HERTZ)
LIMITS = LabLimits(
    1.5, 4.5, HERTZ // 2, HERTZ, 7.0, 13.0, 160.0, 300.0, 90, 0.04, 0.16, 1.0
)
ARMS = ("PID", "PID_PERSISTENCE", "PID_V3")
SEEDS = (1701, 2897, 3923)


@dataclass(frozen=True)
class Case:
    name: str
    scenario: Scenario
    expected_fault_class: str | None = None


def disturbance(kind, magnitude=0.0, **options):
    return Fault(kind, ONSET, END, magnitude, **options)


CASES = (
    Case("normal-steady", Scenario()),
    Case("normal-setpoint-up", Scenario(setpoints=(SetpointChange(ONSET, 11.0),))),
    Case("normal-setpoint-down", Scenario(setpoints=(SetpointChange(ONSET, 9.0),))),
    Case(
        "supply-loss",
        Scenario(faults=(disturbance(SUPPLY_LOSS, 64),)),
        "SUPPLY_PRESSURE_FAULT",
    ),
    Case(
        "supply-fluctuation",
        Scenario(faults=(disturbance(SUPPLY_OSCILLATION, 48),)),
        "SUPPLY_PRESSURE_FAULT",
    ),
    Case(
        "supply-interlock",
        Scenario(faults=(disturbance(SUPPLY_LOSS, 160),)),
        "SUPPLY_PRESSURE_FAULT",
    ),
    Case(
        "valve-lag",
        Scenario(
            faults=(disturbance(VALVE_LAG, 3.0), disturbance(DOWNSTREAM_LOAD, 0.62))
        ),
        "VALVE_TRACKING_FAULT",
    ),
    Case(
        "valve-stiction",
        Scenario(
            faults=(disturbance(VALVE_STICTION, 14), disturbance(DOWNSTREAM_LOAD, 0.62))
        ),
        "VALVE_TRACKING_FAULT",
    ),
    Case(
        "sensor-bias",
        Scenario(faults=(disturbance(SENSOR_BIAS, -2.4),)),
        "SENSOR_FAULT",
    ),
    Case(
        "sensor-drift",
        Scenario(faults=(disturbance(SENSOR_DRIFT, -0.35),)),
        "SENSOR_FAULT",
    ),
    Case(
        "sensor-missing",
        Scenario(faults=(disturbance(SENSOR_MISSING),)),
        "SENSOR_FAULT",
    ),
    Case(
        "downstream-load",
        Scenario(faults=(disturbance(DOWNSTREAM_LOAD, 1.25),)),
        "DOWNSTREAM_LOAD_CHANGE",
    ),
    Case(
        "pressure-and-sensor",
        Scenario(faults=(disturbance(SUPPLY_LOSS, 64), disturbance(SENSOR_BIAS, -1.5))),
    ),
)


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def seconds(tick):
    return round(tick / HERTZ, 6)


def data_frame(frame, run):
    at = START + timedelta(seconds=frame.time_seconds)
    rows = tuple(
        Observation(
            schemaVersion=VERSION,
            observationId=f"{run}:{frame.tick}:{signal.signal_key}",
            deviceId=DEVICE,
            signalKey=signal.signal_key,
            value=signal.value,
            unit=signal.unit,
            observedAtUtc=at,
            receivedAtUtc=at,
            quality=signal.quality,
            deviceStateVersion=1,
            modeId="PRODUCTION",
        )
        for signal in frame.signals
    )
    ref = {
        "deviceId": DEVICE,
        "runId": run,
        "sequence": str(frame.tick),
        "deviceStateVersion": 1,
        "modeId": "PRODUCTION",
        "observedAtUtc": at.isoformat(),
    }
    return at, ref, rows


def first_recovery(truth, start):
    if truth[-1].tripped:
        return None
    first = None
    for sample in truth[start:]:
        if abs(sample.actual_flow_lpm - sample.accepted_setpoint_lpm) > TOLERANCE_LPM:
            first = None
        elif first is None:
            first = sample.tick
        elif sample.tick - first >= DWELL_TICKS:
            return seconds(first - start)
    return None


def evaluate(case, seed, arm):
    plant = VirtualPlant(case.scenario, config=PLANT, seed=seed)
    model = EquipmentDiagnosis()
    threshold = SustainedExceedance()
    guard = LabGuard(LIMITS)
    run = str(uuid5(NAMESPACE_URL, f"aegis-v3:{case.name}:{seed}"))
    approved_changes = {change.tick for change in case.scenario.setpoints}
    first_detection = first_matching = first_approval = first_application = None
    first_rca = first_threshold = None
    classes = Counter()
    posterior_states = Counter()
    proposals = accepted = executed = normal_proposals = normal_corrections = 0
    trigger_count = previous_trigger = 0
    pending = None
    decisions = []
    trace = sha256()
    truth = [plant.truth]
    for tick in range(DURATION_TICKS):
        frame = plant.current
        at, ref, rows = data_frame(frame, run)
        result = model.accept(
            rows, frame_ref=ref, approved_setpoint_change=tick in approved_changes
        )
        label = result["faultClass"]
        signal_fault = label in {
            "SUPPLY_PRESSURE_FAULT",
            "SENSOR_FAULT",
            "VALVE_TRACKING_FAULT",
            "DOWNSTREAM_LOAD_CHANGE",
        }
        if ONSET <= tick < END:
            classes[label or "NONE"] += 1
            posterior_states[result["state"]] += 1
            if (
                first_matching is None
                and case.expected_fault_class is not None
                and label == case.expected_fault_class
            ):
                first_matching = tick

        flow, target, pressure, valve = (
            frame.signal(key)
            for key in (
                "actualFlowLpm",
                "setpointFlowLpm",
                "supplyPressureKpa",
                "valveCommandPct",
            )
        )
        residual = (
            target.value - flow.value
            if flow.quality == target.quality == "GOOD"
            else None
        )
        sustained = threshold.accept(at, residual)
        if ONSET <= tick < END:
            if first_rca is None and signal_fault:
                first_rca = tick
            if first_threshold is None and sustained:
                first_threshold = tick
        if arm == "PID_PERSISTENCE":
            trigger = sustained
            fault = "PERSISTENCE_EXCEEDED" if sustained else None
        elif arm == "PID_V3":
            trigger = signal_fault
            fault = label
        else:
            trigger = False
            fault = None
        if trigger and not previous_trigger:
            trigger_count += 1
        previous_trigger = trigger
        if trigger and first_detection is None and ONSET <= tick < END:
            first_detection = tick
        context = LabContext(
            run,
            tick,
            1,
            fault,
            flow.value,
            target.value,
            pressure.value,
            valve.value,
            all(row.quality == "GOOD" for row in rows),
            not plant.truth.tripped,
        )
        normal = not case.scenario.faults or tick < ONSET
        adjustment = 0.0
        if pending is None:
            pending = guard.propose(context)
            if pending is not None:
                proposals += 1
                normal_proposals += normal
        elif tick == pending.issued_tick + APPROVAL_DELAY:
            decision = guard.apply(
                context,
                LabApproval(pending.proposal_id, "simulated-reviewer", run, tick),
            )
            decisions.append(
                {
                    "proposal": asdict(pending),
                    "reviewTick": tick,
                    "requestedAdjustmentPct": decision,
                    "appliedAdjustmentPct": None,
                }
            )
            pending = None
            if decision is not None:
                adjustment = decision
                accepted += 1
                if first_approval is None:
                    first_approval = tick
        plant.step(adjustment_pct=adjustment)
        actual = plant.truth
        truth.append(actual)
        if decisions and decisions[-1]["reviewTick"] == tick:
            decisions[-1]["appliedAdjustmentPct"] = actual.applied_adjustment_pct
        if actual.applied_adjustment_pct != 0:
            executed += 1
            normal_corrections += normal
            if first_application is None:
                first_application = actual.tick
        trace.update(
            canonical(
                (asdict(frame), asdict(actual), result["state"], label, adjustment)
            )
        )

    end_tick = truth[-1].trip_tick
    change = truth[ONSET].accepted_setpoint_lpm - truth[ONSET - 1].accepted_setpoint_lpm
    sign = -1 if change < 0 else 1
    overshoot = max(
        0.0,
        max(
            sign * (sample.actual_flow_lpm - sample.accepted_setpoint_lpm)
            for sample in truth[ONSET:]
        ),
    )
    return {
        "case": case.name,
        "seed": seed,
        "runId": run,
        "arm": arm,
        "traceSha256": trace.hexdigest(),
        "tripTick": end_tick,
        "tripReason": truth[-1].trip_reason,
        "firstDetectionTick": first_detection,
        "firstRcaHypothesisTick": first_rca,
        "firstSustainedExceedanceTick": first_threshold,
        "firstExpectedDiagnosisTick": first_matching,
        "firstApprovalTick": first_approval,
        "firstApplicationTick": first_application,
        "detectionEdges": trigger_count,
        "proposals": proposals,
        "approvedCorrections": accepted,
        "executedCorrections": executed,
        "normalProposals": normal_proposals,
        "normalCorrections": normal_corrections,
        "normalObservationTicks": DURATION_TICKS if not case.scenario.faults else ONSET,
        "settledFromOnsetSeconds": first_recovery(truth, ONSET)
        if case.name != "normal-steady"
        else None,
        "settledFromFaultClearSeconds": first_recovery(truth, END)
        if case.scenario.faults
        else None,
        "overshootLpm": round(overshoot, 6),
        "overshootOfSetpointStepPct": round(100 * overshoot / abs(change), 6)
        if change
        else None,
        "reviews": decisions,
        "episodeDiagnosisClasses": dict(classes),
        "episodeDiagnosisStates": dict(posterior_states),
    }


def compare(runs):
    baseline = {(run["case"], run["seed"]): run for run in runs if run["arm"] == "PID"}
    pairs = []
    for run in runs:
        if run["arm"] == "PID":
            continue
        other = baseline[run["case"], run["seed"]]
        pid_trip, candidate_trip, alarm = (
            other["tripTick"],
            run["tripTick"],
            run["firstDetectionTick"],
        )
        application = run["firstApplicationTick"]
        pairs.append(
            {
                "case": run["case"],
                "seed": run["seed"],
                "arm": run["arm"],
                "tripPreventedWithinWindow": pid_trip is not None
                and candidate_trip is None,
                "extraTrip": pid_trip is None and candidate_trip is not None,
                "tripDelaySeconds": seconds(candidate_trip - pid_trip)
                if pid_trip is not None and candidate_trip is not None
                else None,
                "detectionLeadToPidTripSeconds": seconds(pid_trip - alarm)
                if pid_trip is not None and alarm is not None
                else None,
                "applicationLeadToPidTripSeconds": seconds(pid_trip - application)
                if pid_trip is not None and application is not None
                else None,
            }
        )
    return pairs


def build_report(cases=CASES, seeds=SEEDS):
    inputs = {
        "cases": [asdict(case) for case in cases],
        "seeds": list(seeds),
        "plant": asdict(PLANT),
        "guard": asdict(LIMITS),
        "durationTicks": DURATION_TICKS,
        "approvalDelayTicks": APPROVAL_DELAY,
        "dwellTicks": DWELL_TICKS,
        "toleranceLpm": TOLERANCE_LPM,
        "eventOnsetTick": ONSET,
        "faultClearTick": END,
        "hz": HERTZ,
    }
    runs = [
        evaluate(case, seed, arm) for case in cases for seed in seeds for arm in ARMS
    ]
    pairs = compare(runs)
    summaries = {}
    for arm in ARMS:
        group = [run for run in runs if run["arm"] == arm]
        group_pairs = [pair for pair in pairs if pair["arm"] == arm]
        normal_ticks = sum(run["normalObservationTicks"] for run in group)
        normal_corrections = sum(run["normalCorrections"] for run in group)
        normal_runs = [run for run in group if run["case"].startswith("normal-")]
        summaries[arm] = {
            "trips": sum(run["tripTick"] is not None for run in group),
            "preventedTripsWithinWindow": sum(
                pair["tripPreventedWithinWindow"] for pair in group_pairs
            ),
            "extraTrips": sum(pair["extraTrip"] for pair in group_pairs),
            "proposals": sum(run["proposals"] for run in group),
            "approvedCorrections": sum(run["approvedCorrections"] for run in group),
            "executedCorrections": sum(run["executedCorrections"] for run in group),
            "normalProposals": sum(run["normalProposals"] for run in group),
            "normalCorrections": normal_corrections,
            "normalObservationTicks": normal_ticks,
            "normalCorrectionRatio": normal_corrections / normal_ticks
            if normal_ticks
            else None,
            "normalCorrectionsPerHour": normal_corrections * HERTZ * 3600 / normal_ticks
            if normal_ticks
            else None,
            "normalRunsWithCorrections": sum(
                run["normalCorrections"] > 0 for run in normal_runs
            ),
            "normalRuns": len(normal_runs),
            "unsettledFromOnset": sum(
                run["case"] != "normal-steady"
                and run["settledFromOnsetSeconds"] is None
                for run in group
            ),
        }
    sources = (
        Path(__file__),
        ROOT / "src/aegis/equipment_advisory.py",
        ROOT / "src/aegis/equipment_diagnosis.py",
        ROOT / "emulators/Aegis.Emulator/aegis_emulator/plant.py",
        ROOT / "scripts/flow_persistence_baseline.py",
    )
    # Normalize source line endings so a Git checkout's autocrlf does not change identity.
    code_hashes = {
        source.relative_to(ROOT).as_posix(): sha256(
            source.read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
        for source in sources
    }
    return {
        "schemaVersion": "equipment-closed-loop-benchmark-1",
        "source": "SIMULATOR",
        "fieldMode": "SHADOW",
        "fieldPromotion": False,
        "modelVersion": MODEL_VERSION,
        "policyVersion": POLICY_VERSION,
        "inputs": inputs,
        "scenarioSha256": sha256(canonical(inputs)).hexdigest(),
        "sourceSha256": code_hashes,
        "immutableReplayArm": "PID",
        "summary": summaries,
        "runs": runs,
        "comparisonsToPid": pairs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report", required=True, type=Path, help="Path for a new JSON report"
    )
    args = parser.parse_args()
    report = build_report()
    with args.report.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(
            report,
            output,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        output.write("\n")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
