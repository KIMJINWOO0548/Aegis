"""Freeze two simulator replays for the offline Stageshow walkthrough."""

import json
from hashlib import sha256

from aegis.flow_risk_model import MODEL_VERSION, FlowRiskFeatures, FlowRiskModel
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_residuals as residuals

EVIDENCE = v3.ROOT / "docs/evidence"
OUTPUT = v3.ROOT / "ui/demo/replay.json"
SEED = 1701
CASE = "pressure-and-sensor"


def _run(report, case=CASE):
    (run,) = (r for r in report["runs"] if r["case"] == case and r["seed"] == SEED)
    return run


def _report(name):
    data = json.loads((EVIDENCE / f"equipment-ai-v4-{name}.json").read_text("utf-8"))
    if (
        data["source"],
        data.get("mode", data.get("fieldMode")),
        data["hz"],
        data["startTick"],
        data["endTickExclusive"],
    ) != ("SIMULATOR", "SHADOW", v3.HERTZ, v3.ONSET, v3.END):
        raise ValueError(f"Unexpected replay contract for {name}")
    return data


def _records(model, detected):
    # Only the compact example payload is hashed. It is not an archive digest.
    case = next(c for c in residuals.CASES if c.name == CASE)
    plant = v3.VirtualPlant(case.scenario, config=v3.PLANT, seed=SEED)
    features = FlowRiskFeatures()
    previous = None
    for tick in range(v3.END):
        at, _, rows = v3.data_frame(plant.current, "demo")
        vector = features.accept(list(rows))
        value = next(row.value for row in rows if row.signalKey == "actualFlowLpm")
        payload = f"MOD02|F={value:.3f}"
        digest = sha256(payload.encode("ascii")).hexdigest()
        if tick in (120, 144, 156, 168, 174, detected, 420, v3.END - 2, v3.END - 1):
            if vector is None:
                raise ValueError(f"No SHADOW features at tick {tick}")
            yield {
                "tick": tick,
                "time": at.strftime("%H:%M:%S.%f")[:-3],
                "value": round(value, 3),
                "score": round(model.score(vector), 8),
                "payload": payload,
                "hash": digest,
                "previousHash": previous,
            }
        previous = digest
        plant.step()


def build_replay():
    residual = _report("residuals")
    binary = _report("flow-checks")
    profiles = _report("flow-profiles")
    run = _run(residual)
    outcome = _run(profiles)
    match = next(
        item for item in profiles["profiles"] if item["id"] == outcome["match"]
    )
    checks = []
    for check in binary["checks"]:
        key = check["id"]
        reading = outcome["findings"][key]
        finding = _run(binary)["findings"][key]
        if (
            reading["signature"] != match["requires"][key]
            or finding["outcome"] == "UNKNOWN"
        ):
            raise ValueError(f"Incomplete demonstration evidence for {key}")
        checks.append(
            {
                "id": key,
                "label": check["label"],
                "unit": check["unit"],
                "peak": round(finding["peakValue"], 3),
                "present": finding["outcome"] == "PRESENT",
                "description": profiles["labels"][reading["signature"]],
                "ticks": max(reading["negativeTicks"], reading["positiveTicks"]),
            }
        )
    detected = run["snapshot"]["tick"]
    model = FlowRiskModel.load(EVIDENCE / f"{MODEL_VERSION}-model.json")
    return {
        "mode": profiles["mode"],
        "model": MODEL_VERSION,
        "seed": SEED,
        "case": CASE,
        "hz": v3.HERTZ,
        "start": run["preview"]["startTick"],
        "step": run["preview"]["stepTicks"],
        "onset": v3.ONSET,
        "detected": detected,
        "series": [
            {
                "id": "MOD-01",
                "values": _run(residual, "normal-steady")["preview"]["primary"],
            },
            {"id": "MOD-02", "values": run["preview"]["primary"]},
        ],
        "records": list(_records(model, detected)),
        "match": match["id"],
        "checks": checks,
    }


if __name__ == "__main__":
    OUTPUT.write_text(
        json.dumps(build_replay(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
