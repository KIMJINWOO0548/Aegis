"""Build a deterministic RAW_V1 corpus with independent synthetic action labels."""

import argparse
import asyncio
import json
import math
import random
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

from aegis.archive import RawArchive
from aegis.collector import SIGNAL_UNITS, RawSnapshot

SOURCE = "Aegis deterministic synthetic flow-risk fixture v1; scripted physics and action schedule"
ANCHOR = datetime(2026, 1, 5, 9, tzinfo=UTC)
RUN_SECONDS = 120
SETPOINT_STEP_SECOND = 12
ACTION_ERROR_MILLI_LPM = 2400
ACTION_DWELL_SECONDS = 2
FAULT_CAP_MILLI_LPM = 3400
RECOVERY_START_OFFSET = 38
RECOVERY_SECONDS = 10
PULSES = {"spike": (28, 29), "pulse2": (28, 30), "pulse3": (28, 31)}
NUISANCES = {**PULSES, "bias": (22, 31), "missing": (24, 27)}


@dataclass(frozen=True)
class Fault:
    onset: int
    rate_milli_lpm_per_second: int
    direction: int

    @property
    def recovery_start(self) -> int:
        return self.onset + RECOVERY_START_OFFSET

    @property
    def end(self) -> int:
        return self.recovery_start + RECOVERY_SECONDS

    @property
    def action_second(self) -> int:
        crossing = math.ceil(ACTION_ERROR_MILLI_LPM / self.rate_milli_lpm_per_second)
        return self.onset + crossing + ACTION_DWELL_SECONDS

    def error_at(self, second: int) -> float:
        age = min(max(second - self.onset, 0), RECOVERY_START_OFFSET)
        magnitude = min(age * self.rate_milli_lpm_per_second, FAULT_CAP_MILLI_LPM)
        remaining = min(1.0, max(0, self.end - second) / RECOVERY_SECONDS)
        return self.direction * magnitude * remaining / 1000


@dataclass(frozen=True)
class Plan:
    nuisance: str | None = None
    fault: Fault | None = None


SPLIT_PLANS = {
    "train": (
        Plan("missing", Fault(38, 120, -1)),
        Plan("spike"),
        Plan(fault=Fault(43, 160, 1)),
        Plan("bias"),
        Plan("spike", Fault(49, 90, -1)),
        Plan("missing"),
    ),
    "validation": (
        Plan("bias", Fault(41, 135, -1)),
        Plan("spike"),
        Plan("missing"),
        Plan("spike", Fault(46, 185, 1)),
    ),
    "holdout": (
        Plan("bias"),
        Plan("missing", Fault(38, 105, 1)),
        Plan("spike"),
        Plan(fault=Fault(48, 175, -1)),
    ),
}


def run_labels(
    plan: Plan, start: datetime, identity: dict[str, str], seed: int
) -> dict:
    def stamp(second: int) -> str:
        return (start + timedelta(seconds=second)).isoformat()

    def interval(first: int, last: int) -> dict[str, str]:
        return {"startAtUtc": stamp(first), "endAtUtc": stamp(last)}

    excluded = []
    episodes = []
    details: dict = {"seed": seed, "setpointStepAtUtc": stamp(SETPOINT_STEP_SECOND)}
    if plan.nuisance is not None:
        first, last = NUISANCES[plan.nuisance]
        unknown = plan.nuisance in ("bias", "missing")
        details["nuisance"] = {
            "kind": plan.nuisance,
            **interval(first, last),
            "classification": "UNKNOWN" if unknown else "VERIFIED_NORMAL",
        }
        if unknown:
            excluded.append((first, last))
    if fault := plan.fault:
        excluded.append((fault.onset, fault.end))
        episodes.append(
            {
                **interval(fault.onset, fault.end),
                "actionAtUtc": stamp(fault.action_second),
            }
        )
        details["fault"] = {
            "rateMilliLpmPerSecond": fault.rate_milli_lpm_per_second,
            "direction": fault.direction,
            "recoveryStartsAtUtc": stamp(fault.recovery_start),
        }

    normal = []
    cursor = 0
    for first, last in sorted(excluded):
        if first > cursor:
            normal.append(interval(cursor, first))
        cursor = max(cursor, last)
    if cursor < RUN_SECONDS:
        normal.append(interval(cursor, RUN_SECONDS))
    return {
        **identity,
        "fromUtc": stamp(0),
        "toUtc": stamp(RUN_SECONDS),
        "normalIntervals": normal,
        "episodes": episodes,
        "fixturePlan": details,
    }


def iter_run(
    plan: Plan,
    start: datetime,
    identity: dict[str, str],
    seed: int,
) -> Iterator[tuple[RawSnapshot, datetime]]:
    rng = random.Random(seed)
    initial_setpoint = rng.uniform(9.2, 10.8)
    change = rng.choice((-0.55, -0.35, 0.35, 0.55))
    phase = rng.uniform(-math.pi, math.pi)
    window = NUISANCES.get(plan.nuisance) if plan.nuisance is not None else None

    # Store the end frame as the right edge of the half-open label exposure.
    for second in range(RUN_SECONDS + 1):
        at = start + timedelta(seconds=second)
        stepped = second >= SETPOINT_STEP_SECOND
        setpoint = initial_setpoint + (change if stepped else 0.0)
        settling = (
            change * math.exp(-(second - SETPOINT_STEP_SECOND) / 2.0)
            if stepped
            else 0.0
        )
        fault_error = plan.fault.error_at(second) if plan.fault is not None else 0.0
        swing = math.sin(second / 8 + phase)
        current_nuisance = (
            plan.nuisance
            if window is not None and window[0] <= second < window[1]
            else None
        )
        brief_flow_loss = 1.8 if current_nuisance in PULSES else 0.0
        physical_flow = (
            setpoint - settling + fault_error + 0.07 * swing - brief_flow_loss
        )
        sensor_bias = 0.85 if current_nuisance == "bias" else 0.0
        flow = physical_flow + sensor_bias + rng.uniform(-0.025, 0.025)
        valve_command = 50.0 + 1.8 * (setpoint - 10.0) - 0.7 * fault_error + 0.4 * swing
        values = {
            "setpointFlowLpm": setpoint,
            "actualFlowLpm": None if current_nuisance == "missing" else flow,
            "supplyPressureKpa": 250.0 + 3.0 * (physical_flow - setpoint) + 0.9 * swing,
            "valveCommandPct": valve_command,
            "valveFeedbackPct": valve_command
            - 0.4
            + 0.32 * (physical_flow - setpoint)
            + 0.12 * swing,
            "motorCurrentAmp": 2.1 + 0.06 * (physical_flow - 10.0) + 0.04 * swing,
            "temperatureC": 27.0 + 0.3 * swing,
            "cycleCount": 100 + second // 10,
        }
        snapshot = RawSnapshot.model_validate(
            {
                **identity,
                "protocolVersion": "1.1",
                "source": "SIMULATOR",
                "sequence": second,
                "observedAtUtc": at,
                "deviceStateVersion": 2 if stepped else 1,
                "modeId": "PRODUCTION",
                "signals": [
                    {
                        "signalKey": signal,
                        "unit": SIGNAL_UNITS[signal],
                        "value": round(value, 6) if value is not None else None,
                        "quality": "GOOD" if value is not None else "MISSING",
                    }
                    for signal, value in values.items()
                ],
            }
        )
        receipt = at + timedelta(milliseconds=20 + (second * 7 + seed) % 45)
        yield snapshot, receipt


async def write_run(
    archive: RawArchive,
    plan: Plan,
    start: datetime,
    identity: dict[str, str],
    seed: int,
) -> None:
    for snapshot, receipt in iter_run(plan, start, identity, seed):
        await archive.append_validated([snapshot], receipt)


async def write_fixture(directory: Path) -> None:
    archive = RawArchive(directory / "archive.sqlite3")
    labels = {
        "schemaVersion": "flow-early-warning-labels-2",
        "source": SOURCE,
        "actionCriterion": {
            "basis": "Magnitude of scheduled latent fault error before sensor effects",
            "errorLpm": ACTION_ERROR_MILLI_LPM / 1000,
            "dwellSeconds": ACTION_DWELL_SECONDS,
        },
        "sampleIntervalSeconds": 1,
        "runs": [],
    }
    splits = {"schemaVersion": "flow-risk-splits-1", "source": SOURCE}
    await archive.start()
    try:
        ordinal = 0
        for split, plans in SPLIT_PLANS.items():
            split_runs = []
            for plan in plans:
                ordinal += 1
                identity = {
                    "deviceId": f"FLOW-SYNTH-{ordinal:02d}",
                    "runId": str(
                        uuid5(NAMESPACE_URL, f"aegis-flow-risk-fixture-v1/{ordinal}")
                    ),
                }
                start = ANCHOR + timedelta(minutes=5 * (ordinal - 1))
                seed = 2100 + ordinal
                labels["runs"].append(run_labels(plan, start, identity, seed))
                split_runs.append(identity)
                await write_run(archive, plan, start, identity, seed)
            splits[split] = split_runs
    finally:
        await archive.close()

    for filename, document in (("labels.json", labels), ("splits.json", splits)):
        (directory / filename).write_text(
            json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="New directory for the standalone fixture.",
    )
    output = parser.parse_args().output_dir.resolve()
    if output.exists():
        parser.error("Choose a new output directory; existing artifacts are retained.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".flow-risk-training-", dir=output.parent) as path:
        staging = Path(path)
        asyncio.run(write_fixture(staging))
        staging.rename(output)
    print(f"Synthetic RAW_V1 archive, labels, and splits written to {output}")


if __name__ == "__main__":
    main()
