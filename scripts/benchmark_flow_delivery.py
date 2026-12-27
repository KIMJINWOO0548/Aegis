"""Replay 1 Hz synthetic flow alarms on the clock when a decision becomes possible.

The wire schedule is synthetic. The queue sees only received frames and time,
not event labels, features or future samples. Nothing is sent to a worker.
"""

import argparse
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from . import benchmark_flow_ablation as study
from .benchmark_equipment_direction import write_report
from .benchmark_flow_detection import summarize, union
from .flow_holdout_replay import _score_run
from .replay_flow_early_warning import ArchiveBatch

ROOT = Path(__file__).resolve().parents[1]
FROZEN = "docs/evidence/equipment-ai-flow-ablation.json"
FOCUS = range(4249, 4255)


@dataclass(frozen=True)
class Condition:
    delay_ms: int = 0
    wait_ms: int = 2000
    compute_ms: int = 0
    omit: bool = False


CONDITIONS = {
    "base": Condition(),
    "limit": Condition(3000),
    "expiry": Condition(3001),
    "waitOne": Condition(3001, 1000),
    "discard": Condition(3001, 0),
    "gap": Condition(omit=True),
    "gapNow": Condition(omit=True, wait_ms=0),
    "processing": Condition(3000, compute_ms=1),
}


@dataclass
class Delivery:
    frames: list[ArchiveBatch] = field(default_factory=list)
    receipts: dict[int, datetime] = field(default_factory=dict)
    late: list[int] = field(default_factory=list)
    duplicates: int = 0


def retime(batch, at):
    """Score a copy on the effective clock, keeping the wire times separately."""
    if at == batch.received_at:
        return batch
    rows = tuple(row.model_copy(update={"receivedAtUtc": at}) for row in batch.rows)
    return replace(batch, received_at=at, rows=rows)


def wire(original, name):
    """The simulator, unlike the consumer, knows the entire delivery schedule."""
    cfg = CONDITIONS[name]
    packets = []
    for batch in original:
        if 45 <= batch.sequence < 52:
            if cfg.omit:
                continue
            if cfg.delay_ms:
                batch = retime(
                    batch, batch.observed_at + timedelta(milliseconds=cfg.delay_ms)
                )
        packets.append(batch)
    return sorted(packets, key=lambda p: (p.received_at, p.sequence))


def _prefix(arrivals, as_of):
    """Validate the simulator's wire ordering, expose only the available prefix."""
    previous = None
    for packet in arrivals:
        now = packet.received_at
        if now.utcoffset() is None or (previous is not None and now < previous):
            raise ValueError("Regressing or naive receipt clock")
        previous = now
        if as_of is None or now <= as_of:
            yield packet


def deliver(arrivals, wait_ms, *, compute_ms=0, as_of=None):
    """One finite synthetic run starting at sequence 0. Simulate gap deadlines.

    At equal times arrivals precede expiry. A prefix does not flush the future:
    pass its cutoff as as_of. With no cutoff, advance through all final timers.
    """
    if any(type(x) is not int or x < 0 for x in (wait_ms, compute_ms)):
        raise ValueError("Expected nonnegative integer milliseconds")
    wait, compute = timedelta(milliseconds=wait_ms), timedelta(milliseconds=compute_ms)
    result = Delivery()
    pending, seen = {}, {}
    next_id = 0
    key = None

    def flush(now):
        nonlocal next_id
        while next_id in pending:
            packet = pending.pop(next_id)
            at = now + compute
            if as_of is None or at <= as_of:
                if (
                    result.frames
                    and packet.observed_at <= result.frames[-1].observed_at
                ):
                    raise ValueError("Observation clock regression")
                result.frames.append(retime(packet, at))
            next_id += 1

    def timers(until, *, inclusive):
        nonlocal next_id
        while pending:
            deadline = min(p.received_at for p in pending.values()) + wait
            if until is not None and (
                deadline > until or (deadline == until and not inclusive)
            ):
                break
            next_id = min(pending)
            flush(deadline)

    for packet in _prefix(arrivals, as_of):
        now = packet.received_at
        if packet.observed_at.utcoffset() is None or now < packet.observed_at:
            raise ValueError("Noncausal receipt clock")
        if any(
            row.observedAtUtc != packet.observed_at
            or row.receivedAtUtc != now
            or row.deviceId != packet.device_id
            for row in packet.rows
        ):
            raise ValueError("Observation identity or clock mismatch")
        key = key or (packet.device_id, packet.run_id)
        if key != (packet.device_id, packet.run_id):
            raise ValueError("Mixed run in a synthetic queue")
        timers(now, inclusive=False)
        n = packet.sequence
        if n in seen:
            if retime(packet, seen[n].received_at) != seen[n]:
                raise ValueError("Duplicate payload conflict")
            result.duplicates += 1
            continue
        seen[n] = packet
        result.receipts[n] = now
        if n < next_id:
            result.late.append(n)
            continue
        pending[n] = packet
        flush(now)
    timers(as_of, inclusive=True)
    return result


class Probe(study.Ablation):
    """Share the frozen detector states and change only the v1 confirmation rule."""

    methods = (*study.Ablation.methods, "singleV1", "firstReady")

    def __init__(self, key, model):
        super().__init__(key, model)
        self.trace_by_sequence = {}
        self.was_ready = False

    def accept(self, batch, *, continuous, fresh):
        self.sequence = batch.sequence
        return super().accept(batch, continuous=continuous, fresh=fresh)

    def combine(self, decisions, trend):
        combined = super().combine(decisions, trend)
        self.trace_by_sequence[self.sequence] = {**decisions, "trend": trend}
        ready = decisions["v1"][0] == "READY"
        first = ready and not self.was_ready
        self.was_ready = ready
        single = union(decisions["persistence"], decisions["v1"])
        return {
            **combined,
            "singleV1": single,
            "firstReady": single if first else combined["withoutML"],
        }


def _inspect(seed, origin, result, detector, run):
    def ms(stamp):
        return round((stamp - origin).total_seconds() * 1000)

    rows = []
    for batch in result.frames:
        n = batch.sequence
        if 49 <= n <= 55:
            trace = detector.trace_by_sequence[n]
            rows.append(
                {
                    "sequence": n,
                    "observedMs": ms(batch.observed_at),
                    "arrivedMs": ms(result.receipts[n]),
                    "availableMs": ms(batch.received_at),
                    "signals": {
                        key: ("POSITIVE" if trace[key][1] else trace[key][0])
                        for key in ("shadow", "persistence", "v1", "trend")
                    },
                }
            )
    return {
        "seed": seed,
        "ticks": rows,
        "leadSeconds": {
            name: item["events"][0]["receivedLeadSeconds"]
            for name, item in run["models"].items()
        },
    }


def _comparison(pair):
    gains = pair["receivedGainsSeconds"]
    return {
        "bothTimely": pair["bothTimely"],
        "gained": pair["gained"],
        "lost": pair["lost"],
        "earlier": sum(x > 0 for x in gains),
        "later": sum(x < 0 for x in gains),
        "equal": sum(x == 0 for x in gains),
        "medianGainSeconds": pair["medianReceivedGainSeconds"],
    }


def coverage(metrics, scheduled):
    """Keep the original label denominator even if a method never got a packet."""
    return {
        **metrics,
        "scheduledFrames": scheduled,
        "unscoredFrames": scheduled - metrics["labeledFrames"],
        "scheduledReadiness": metrics["readyFrames"] / scheduled,
    }


def _metrics(group, base):
    scheduled = sum(run["labeledFrames"] for run in base)
    return {
        name: coverage(stats, scheduled) for name, stats in group["metrics"].items()
    }


def _summarize(events, controls, base_events, base_controls):
    group = summarize(events, "withML")
    normal = summarize(controls, "withML")
    return {
        "events": _metrics(group, base_events),
        "controls": _metrics(normal, base_controls),
        "commonNormalSeconds": normal["commonReadyNormalSeconds"],
        "mlVersus": {name: _comparison(pair) for name, pair in group["versus"].items()},
        "stale": sum(r["staleFrames"] for r in events),
        "missing": sum(r["missingSequences"] for r in events),
        "latePackets": sum(r["latePackets"] for r in events),
    }


def _verify_previous(events, controls, previous):
    for arm, old in (("base", "original"), ("limit", "delayed"), ("expiry", "expired")):
        group = study._event_group(events[arm])
        group["metrics"] = {k: group["metrics"][k] for k in study.Ablation.methods}
        if group != previous["conditions"][old]:
            raise ValueError(f"Cannot reproduce the registered {old} replay")
    normal = summarize(controls["base"], "withML")
    if normal["commonReadyNormalSeconds"] != previous["controls"][
        "commonReadyNormalSeconds"
    ] or any(
        normal["metrics"][m] != previous["controls"]["metrics"][m]
        for m in study.Ablation.methods
    ):
        raise ValueError("The original normal controls have changed")


def _onsets(run, stamp):
    return [
        method
        for method in Probe.methods
        if any(
            alarm["observedAtUtc"] == stamp
            for alarm in run["models"][method]["alertOnsets"]
        )
    ]


def _recovery_control(runs, base):
    by_kind = {}
    pairs = []
    for (kind, stamp, run), reference in zip(runs, base, strict=True):
        if any(run[k] != reference[k] for k in ("deviceId", "runId")):
            raise ValueError("Mismatched recovery pair")
        if kind in ("spike", "pulse2", "pulse3"):
            pairs.append(
                {
                    "deviceId": run["deviceId"],
                    "kind": kind,
                    "observedAtUtc": stamp,
                    "baseAt28": _onsets(reference, stamp),
                    "gapAt28": _onsets(run, stamp),
                }
            )
        totals = by_kind.setdefault(kind, dict.fromkeys(Probe.methods, 0))
        for method in totals:
            totals[method] += run["models"][method]["falseStarts"]
    group = summarize([run for _, _, run in runs], "withML")
    return {
        "runs": len(runs),
        "omittedSequences": [19, 25],
        "pulsePairs": pairs,
        "commonNormalSeconds": group["commonReadyNormalSeconds"],
        "controls": _metrics(group, base),
        "falseStartsByKind": by_kind,
    }


def build_report():
    previous = json.loads((ROOT / FROZEN).read_bytes())
    model, validation = study.locked_model()
    if validation["modelSha256"] != previous["modelSha256"]:
        raise ValueError("The previous experiment used a different model")
    digest = sha256()
    events = {name: [] for name in CONDITIONS}
    controls = {name: [] for name in CONDITIONS}
    focus = []
    recovery = []
    old_inputs = {"base": "original", "limit": "delayed", "expiry": "expired"}
    for group in (controls, events):
        for seed, plan in study.plans(controls=group is controls):
            key = study.identity(seed)
            clean = list(study.frames(seed, plan, "original", digest))
            labels = study.labels_for(seed, plan)
            if group is controls:
                # Leave the physical schedule unchanged. The first v1-ready sample
                # after the seven missing frames can coincide with a normal pulse.
                resumed = [b for b in clean if not 19 <= b.sequence <= 25]
                recovery.append(
                    (
                        plan.nuisance or "clean",
                        (labels.start + timedelta(seconds=28)).isoformat(),
                        _score_run(key, resumed, labels, Probe(key, model)),
                    )
                )
            for name, cfg in CONDITIONS.items():
                result = deliver(
                    wire(clean, name), cfg.wait_ms, compute_ms=cfg.compute_ms
                )
                if group is events and name in old_inputs:
                    original = list(study.frames(seed, plan, old_inputs[name]))
                    if original != result.frames:
                        raise ValueError(
                            "Detector input differs from registered replay"
                        )
                detector = Probe(key, model)
                run = _score_run(key, result.frames, labels, detector)
                run["latePackets"] = len(result.late)
                group[name].append(run)
                if name == "expiry" and seed in FOCUS:
                    focus.append(
                        _inspect(seed, clean[0].observed_at, result, detector, run)
                    )
    _verify_previous(events, controls, previous)
    return {
        "schema": "flow-delivery-audit-1",
        "mode": "SHADOW",
        "promotionEligible": False,
        "source": "PAIRED_SYNTHETIC_DEVELOPMENT",
        "modelSha256": validation["modelSha256"],
        "originalFramesSha256": digest.hexdigest(),
        "sampleIntervalSeconds": 1,
        "delaySequences": [45, 51],
        "focus": focus,
        "recoveryControl": _recovery_control(recovery, controls["base"]),
        "sourceSha256Lf": {
            name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in (
                FROZEN,
                "scripts/benchmark_flow_delivery.py",
                "scripts/benchmark_flow_ablation.py",
                "scripts/benchmark_flow_detection.py",
                "scripts/benchmark_flow_confirmation.py",
                "scripts/build_flow_risk_training_fixture.py",
                "scripts/flow_holdout_replay.py",
                "scripts/flow_holdout_input.py",
                "scripts/evaluate_flow_holdout.py",
                "scripts/flow_persistence_baseline.py",
                "scripts/replay_flow_early_warning.py",
                "src/aegis/flow_forecast.py",
                "src/aegis/flow_early_warning.py",
                "src/aegis/flow_risk_model.py",
            )
        },
        "conditions": {
            name: {
                "delayMs": cfg.delay_ms,
                "waitMs": cfg.wait_ms,
                "computeMs": cfg.compute_ms,
                "omit": cfg.omit,
                **_summarize(
                    events[name], controls[name], events["base"], controls["base"]
                ),
            }
            for name, cfg in CONDITIONS.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path.")
    write_report(args.report, build_report())


if __name__ == "__main__":
    main()
