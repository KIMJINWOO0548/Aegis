"""Synthetic stress study of a fixed two-frame confirmation at 1 Hz."""

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

from aegis.archive import RawArchive

from .benchmark_equipment_direction import write_report
from .benchmark_flow_detection import (
    _Comparison,
    compare_run,
    locked_model,
    summarize,
    union,
)
from .build_flow_risk_training_fixture import Fault, Plan, run_labels, write_run
from .replay_flow_early_warning import parse_labels, read_archive


class Confirmation(_Comparison):
    methods = (*_Comparison.methods, "confirmed")

    def __init__(self, key, model):
        super().__init__(key, model)
        self.previous_positive = False

    def accept(self, batch, *, continuous, fresh):
        decisions = super().accept(batch, continuous=continuous, fresh=fresh)
        state, positive = decisions["v1"]
        ready = state == "READY" and fresh
        confirmed = ready and positive and continuous and self.previous_positive
        self.previous_positive = ready and positive
        trend = ("READY" if ready else "UNAVAILABLE", confirmed)
        return self.combine(decisions, trend)

    def combine(self, decisions, trend):
        return {**decisions, "confirmed": union(decisions["union"], trend)}


def plans():
    disturbances = (None, "spike", "bias", "missing")
    for i, kind in enumerate(disturbances):
        yield 3101 + i, Plan(kind)
    for i, rate in enumerate((80, 125, 200, 400, 800, 1200)):
        for j, direction in enumerate((-1, 1)):
            index = 2 * i + j
            yield (
                3105 + index,
                Plan(disturbances[index % 4], Fault(45, rate, direction)),
            )


async def _generate(path):
    archive = RawArchive(path)
    records = []
    await archive.start()
    try:
        for i, (seed, plan) in enumerate(plans()):
            start = datetime(2026, 2, 1, tzinfo=UTC) + timedelta(minutes=5 * i)
            identity = {
                "deviceId": f"LAB-TREND-{seed}",
                "runId": str(uuid5(NAMESPACE_URL, f"aegis-trend-confirmation/{seed}")),
            }
            records.append(run_labels(plan, start, identity, seed))
            await write_run(archive, plan, start, identity, seed)
    finally:
        await archive.close()
    return {"schemaVersion": "flow-early-warning-labels-2", "runs": records}


def build_report():
    model, validation = locked_model()
    runs = []
    with TemporaryDirectory(prefix="flow-confirmation-") as directory:
        path = Path(directory) / "archive.sqlite3"
        manifest = asyncio.run(_generate(path))
        labels = parse_labels(manifest)
        digest = sha256(path.read_bytes()).hexdigest()
        for key, batch in groupby(
            read_archive(path), lambda b: (b.device_id, b.run_id)
        ):
            runs.append(
                compare_run(key, batch, labels[key], model, detector=Confirmation)
            )
        if [(r["deviceId"], r["runId"]) for r in runs] != list(labels):
            raise ValueError("Incomplete synthetic run coverage.")
    summary = summarize(runs, "confirmed")
    return {
        "schema": "flow-confirmation-study-1",
        "mode": "SHADOW",
        "source": "SYNTHETIC_DEVELOPMENT",
        "promotionEligible": False,
        "sampleIntervalSeconds": 1,
        "inputs": {
            "modelSha256": validation["modelSha256"],
            "archiveSha256": digest,
            "labelsSha256": sha256(
                json.dumps(manifest, sort_keys=True).encode()
            ).hexdigest(),
        },
        "summary": summary,
        "runs": [
            {
                "deviceId": run["deviceId"],
                "runId": run["runId"],
                "seed": seed,
                "plan": asdict(plan),
                "commonReadyNormalSeconds": run["commonReadyNormalSeconds"],
                "models": {
                    name: {
                        "receivedLeadSeconds": row["events"][0]["receivedLeadSeconds"]
                        if row["events"]
                        else None,
                        "status": row["events"][0]["status"] if row["events"] else None,
                        "falseStarts": row["falseStarts"],
                        "unlabeledStarts": row["unlabeledStarts"],
                    }
                    for name, row in run["models"].items()
                },
            }
            for run, (seed, plan) in zip(runs, plans(), strict=True)
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path.")
    try:
        write_report(args.report, build_report())
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
