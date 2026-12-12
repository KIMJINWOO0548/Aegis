"""Reproduce the frozen v3 simulator results and its sensor drift counterexample."""

import json
from hashlib import sha256
from statistics import mean
from uuid import NAMESPACE_URL, uuid5

from scripts import benchmark_equipment_ai_v3 as v3

REFERENCE = v3.ROOT / "docs/evidence/equipment-ai-v3-closed-loop.json"
# Freeze independently of both the checkout's report and the replayed model.
REPORT_SHA256 = "cb56c34ce656ea91396bf43175c6f6ae05afa878c65ae5966b05d79b64b4a8ad"


def verify_report(report: dict) -> str:
    """Include every run, trace digest, comparison, configuration and source hash."""
    digest = sha256(v3.canonical(report)).hexdigest()
    if digest != REPORT_SHA256:
        raise ValueError(f"Unexpected v3 baseline SHA-256: {digest}")
    return digest


def drift_probe(seed: int) -> dict:
    """Reproduce the PID-only trace. The scorer alone may read plant truth."""
    case = next(c for c in v3.CASES if c.name == "sensor-drift")
    plant = v3.VirtualPlant(case.scenario, config=v3.PLANT, seed=seed)
    diagnosis = v3.EquipmentDiagnosis()
    run = str(uuid5(NAMESPACE_URL, f"aegis-v3:{case.name}:{seed}"))
    steady = steady_above = 0
    tail = []
    for tick in range(v3.END):
        frame = plant.current
        _, ref, rows = v3.data_frame(frame, run)
        result = diagnosis.accept(rows, frame_ref=ref)
        if tick >= v3.ONSET:
            target = frame.signal("setpointFlowLpm").value
            actual = plant.truth.actual_flow_lpm - target
            if result["faultClass"] == "NORMAL_STEADY":
                steady += 1
                steady_above += actual > v3.TOLERANCE_LPM
            if tick >= v3.END - v3.HERTZ:
                tail.append((frame.signal("actualFlowLpm").value - target, actual))
        plant.step()
    return {
        "seed": seed,
        "episodeTicks": v3.END - v3.ONSET,
        "steadyTicks": steady,
        "steadyAboveToleranceTicks": steady_above,
        "reversedLastSecondTicks": sum(e < 0 < t for e, t in tail),
        "measuredMeanErrorLpm": round(mean(e for e, _ in tail), 4),
        "actualMeanErrorLpm": round(mean(t for _, t in tail), 4),
    }


def verify_baseline() -> dict:
    """Check the reference before spending time replaying the entire experiment."""
    verify_report(json.loads(REFERENCE.read_bytes()))
    replay = v3.build_report()
    digest = verify_report(replay)
    return {
        "runCount": len(replay["runs"]),
        "reportSha256": digest,
        "fieldMode": replay["fieldMode"],
        "drift": [drift_probe(seed) for seed in v3.SEEDS],
    }


if __name__ == "__main__":
    print(json.dumps(verify_baseline(), indent=2, allow_nan=False))
