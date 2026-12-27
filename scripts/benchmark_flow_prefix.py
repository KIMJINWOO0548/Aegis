"""Synthetic paired replay: how soon can a transient and a fault be told apart?"""

import argparse
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import pairwise, product
from math import ceil
from pathlib import Path
from statistics import median

from aegis.flow_early_warning import SETPOINT_STEP_LPM

from . import benchmark_flow_ablation as study
from . import benchmark_flow_delivery as delivery
from .benchmark_equipment_direction import write_report
from .benchmark_flow_detection import summarize
from .build_flow_risk_training_fixture import (
    ACTION_DWELL_SECONDS,
    ACTION_ERROR_MILLI_LPM,
    RUN_SECONDS,
)
from .flow_holdout_replay import METHODS, _score_run
from .replay_flow_early_warning import ArchiveBatch

ROOT = delivery.ROOT
CONDITIONS = ("base", "limit", "expiry")
OUTCOMES = (
    "shared",
    "sameAfterFork",
    "otherFalseStart",
    "clean",
    "unmeasured",
    "notTimely",
)


def cases():
    schedules = product((-1, 1), study.RATES, range(4))
    for seed, (direction, rate, _) in enumerate(schedules, 12101):
        yield seed, study.Fault(45, rate, direction)


@dataclass(frozen=True)
class Transient(study.Fault):
    """Drive the same physical equations until turn, then unwind toward zero."""

    turn: int

    def error_at(self, second):
        if second <= self.turn:
            return super().error_at(second)
        peak = round(abs(super().error_at(self.turn)) * 1000)
        decay = 2 * self.rate_milli_lpm_per_second * (second - self.turn)
        return self.direction * max(0, peak - decay) / 1000


def returns(fault):
    rate = fault.rate_milli_lpm_per_second
    crossing = ceil(ACTION_ERROR_MILLI_LPM / rate)
    return {
        name: Transient(fault.onset, rate, fault.direction, fault.onset + age)
        for name, age in (
            ("early", 1200 // rate),
            ("crossing", crossing),
            ("last", crossing + 1),
        )
    }


def physical_action(profile):
    """Check the noiseless schedule separately from both labels and detectors."""
    consecutive = 0
    for i in range(RUN_SECONDS):
        value = round(abs(profile.error_at(i)) * 1000)
        consecutive = consecutive + 1 if value >= ACTION_ERROR_MILLI_LPM else 0
        if consecutive > ACTION_DWELL_SECONDS:
            return i
    return None


def _clock(batch):
    return (
        batch.device_id,
        batch.run_id,
        batch.sequence,
        batch.observed_at,
        batch.received_at,
    )


def verify_inputs(event, normal, fork):
    for i, (left, right) in enumerate(zip(event, normal, strict=True)):
        if left.sequence != i or _clock(left) != _clock(right):
            raise ValueError("Paired clock mismatch")
        if i < fork and left != right:
            raise ValueError("Unexpected difference in the shared input prefix")
    if len(event) != RUN_SECONDS + 1 or event[fork] == normal[fork]:
        raise ValueError(
            "Expected a complete run and a difference at the declared turn"
        )


@dataclass(frozen=True)
class Step:
    batch: ArchiveBatch
    fresh: bool
    decisions: dict
    scores: tuple


class Probe(delivery.Probe):
    """The two runs get separate detector instances. No profile or label is passed."""

    methods = (*METHODS, *study.Ablation.methods, "firstReady")

    def __init__(self, key, model):
        super().__init__(key, model)
        self.steps = []

    def accept(self, batch, *, continuous, fresh):
        combined = super().accept(batch, continuous=continuous, fresh=fresh)
        states = self.trace_by_sequence[batch.sequence]
        result = {
            name: states[name] if name in METHODS else combined[name]
            for name in self.methods
        }
        v1 = self.evaluator.diagnostics()["earlyWarning"]["score"]
        ml = self.shadow.diagnostics(current=fresh, now=batch.received_at)["riskScore"]
        self.steps.append(Step(batch, fresh, result, (v1, ml)))
        return result


def first_usable(event, normal):
    """First processed, nonexpired difference, even if the detector is warming."""
    first = None
    for left, right in zip(event, normal, strict=True):
        if _clock(left.batch) != _clock(right.batch) or left.fresh != right.fresh:
            raise ValueError("Mismatched detector clock")
        if first is not None:
            continue
        if left.fresh and left.batch.rows != right.batch.rows:

            def flow(step):
                return next(
                    r.value for r in step.batch.rows if r.signalKey == "actualFlowLpm"
                )

            if flow(left) == flow(right):
                raise ValueError("First difference must reach the shared flow input")
            first = left.batch
        elif left.decisions != right.decisions or left.scores != right.scores:
            raise ValueError("A decision changed without distinguishable evidence")
    return first


def headroom_ms(first, action):
    if first is None:
        return 0
    return max(0, round((action - first.received_at).total_seconds() * 1000))


def classify(event, normal, first, peer):
    if event["status"] != "TIMELY":
        return "notTimely"
    alarm = event["firstAlert"]
    same = alarm in normal["alertOnsets"]
    # Several consecutive frames can be released at exactly the same instant.
    if (
        first is None
        or datetime.fromisoformat(alarm["observedAtUtc"]) < first.observed_at
    ):
        if not same:
            raise ValueError("Shared-prefix alarm onset missing from control")
        return "shared"
    if not normal["normalReadySeconds"] or normal["falseStarts"] is None:
        return "unmeasured"
    if same:
        return "sameAfterFork"
    if peer is None or peer[0] != "READY":
        return "unmeasured"
    if peer[1] and not normal["falseStarts"]:
        raise ValueError("Active control without an onset")
    return "otherFalseStart" if normal["falseStarts"] else "clean"


def _residual(step):
    if not step.fresh or step.decisions["withML"][0] != "READY":
        return None
    by_key = {r.signalKey: r for r in step.batch.rows}
    actual, target = by_key.get("actualFlowLpm"), by_key.get("setpointFlowLpm")
    if any(
        r is None or r.quality != "GOOD" or r.value is None for r in (actual, target)
    ):
        return None
    return (
        (target.modeId, target.deviceStateVersion),
        target.value,
        actual.value - target.value,
    )


def followup(left, right):
    """Evaluate one consecutive observation, never a later retry or a label."""
    a, b = left.batch, right.batch
    if (a.device_id, a.run_id) != (b.device_id, b.run_id) or (
        b.sequence != a.sequence + 1
        or b.observed_at - a.observed_at != timedelta(seconds=1)
        or b.received_at < a.received_at
    ):
        return None
    earlier, later = _residual(left), _residual(right)
    if (
        earlier is None
        or later is None
        or earlier[0] != later[0]
        or abs(earlier[1] - later[1]) >= SETPOINT_STEP_LPM
    ):
        return None
    if not left.decisions["withML"][1] or not right.decisions["withML"][1]:
        return "cleared"
    x, y = earlier[2], later[2]
    return "growing" if x * y > 0 and abs(y) > abs(x) else "held"


def confirmations(steps, alarms):
    onsets = {alarm["observedAtUtc"] for alarm in alarms}
    result = {"held": [], "growing": []}
    for left, right in pairwise(steps):
        if left.batch.observed_at.isoformat() not in onsets:
            continue
        decision = followup(left, right)
        if decision in result:
            pair = left.batch, right.batch
            result["held"].append(pair)
            if decision == "growing":
                result["growing"].append(pair)
    return result


def _check_pair(event, normal, episode, start):
    controls = {step.batch.sequence: step for step in normal.steps}
    alarm = event.report["models"]["withML"]["events"][0]["firstAlert"]
    evidence = {}
    for method, checks in event.checks.items():
        first = next(
            (
                (a, b)
                for a, b in checks
                if episode.start <= a.observed_at < b.observed_at < episode.end
            ),
            None,
        )
        lead = delay = None
        measurable = False
        if first is not None:
            a, b = first
            lead = round((episode.action_at - b.received_at).total_seconds() * 1000)
            alarm_at = datetime.fromisoformat(alarm["receivedAtUtc"])
            delay = round((b.received_at - alarm_at).total_seconds() * 1000)
            if delay < 0:
                raise ValueError("Follow-up preceded the first alarm")
            measurable = (
                followup(controls[a.sequence], controls[b.sequence]) is not None
            )
        false = sum(
            start <= b.observed_at < start + timedelta(seconds=RUN_SECONDS)
            for _, b in normal.checks[method]
        )
        evidence[method] = {
            "leadMs": lead,
            "delayMs": delay,
            "normalConfirmations": false,
            "pairedReady": measurable,
        }
    return evidence


@dataclass
class Trial:
    wire: list
    steps: list[Step]
    report: dict
    checks: dict


def _run(seed, original, labels, model, condition):
    packets = delivery.wire(original, condition)
    cfg = delivery.CONDITIONS[condition]
    replay = delivery.deliver(packets, cfg.wait_ms, compute_ms=cfg.compute_ms)
    key = study.identity(seed)
    probe = Probe(key, model)
    report = _score_run(key, replay.frames, labels, probe)
    checks = confirmations(probe.steps, report["models"]["withML"]["alertOnsets"])
    return Trial(packets, probe.steps, report, checks)


def _compare(event, normal, episode, start):
    raw = next(
        left
        for left, right in zip(event.wire, normal.wire, strict=True)
        if left != right
    )
    first = first_usable(event.steps, normal.steps)
    statuses = {}
    peer = {step.batch.observed_at.isoformat(): step.decisions for step in normal.steps}
    for method in Probe.methods:
        incident = event.report["models"][method]["events"][0]
        first_alert = incident["firstAlert"]
        decision = peer[first_alert["observedAtUtc"]][method] if first_alert else None
        statuses[method] = classify(
            incident, normal.report["models"][method], first, decision
        )

    def elapsed(batch):
        return round((batch.received_at - start).total_seconds() * 1000)

    return {
        "firstWireSequence": raw.sequence,
        "firstWireMs": elapsed(raw),
        "firstUsableSequence": first.sequence if first else None,
        "firstUsableMs": elapsed(first) if first else None,
        "headroomMs": headroom_ms(first, episode.action_at),
        "outcomes": statuses,
        "followup": _check_pair(event, normal, episode, start),
    }


def followup_summary(checks):
    confirmed = [c for c in checks if c["leadMs"] is not None]
    timely = [c for c in confirmed if c["leadMs"] > 0]
    return {
        "timely": len(timely),
        "late": len(confirmed) - len(timely),
        "unconfirmed": len(checks) - len(confirmed),
        "medianTimelyLeadMs": median(c["leadMs"] for c in timely) if timely else None,
        "medianPairedDelayMs": median(c["delayMs"] for c in timely) if timely else None,
        "normalConfirmations": sum(c["normalConfirmations"] for c in checks),
        "timelyWithoutNormalConfirmation": sum(
            c["pairedReady"] and not c["normalConfirmations"] for c in timely
        ),
    }


def _control_summary(rows, trials):
    metrics = summarize(trials, "withML")
    margins = [r["headroomMs"] for r in rows]
    counts = {}
    for method in Probe.methods:
        totals = Counter(row["outcomes"][method] for row in rows)
        counts[method] = {status: totals[status] for status in OUTCOMES}
    return {
        "pairs": len(rows),
        "distinguishableBeforeAction": sum(m > 0 for m in margins),
        "headroomMs": {
            "min": min(margins),
            "median": median(margins),
            "max": max(margins),
        },
        "commonReadyNormalSeconds": metrics["commonReadyNormalSeconds"],
        "normal": metrics["metrics"],
        "outcomes": counts,
        "followup": {
            method: followup_summary([row["followup"][method] for row in rows])
            for method in ("held", "growing")
        },
    }


def _source_digests(model_hash):
    path = "docs/evidence/equipment-ai-flow-delivery.json"
    previous = json.loads((ROOT / path).read_bytes())
    if previous["modelSha256"] != model_hash:
        raise ValueError("Model differs from the delivery replay")
    files = [
        *previous["sourceSha256Lf"],
        path,
        "scripts/benchmark_flow_prefix.py",
        "src/aegis/evaluation.py",
        "scripts/benchmark_equipment_direction.py",
    ]
    digests = {
        name: sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for name in files
    }
    if any(
        digests[name] != value for name, value in previous["sourceSha256Lf"].items()
    ):
        raise ValueError("Delivery replay dependency changed")
    return digests


def build_report():
    model, validation = study.locked_model()
    sources = _source_digests(validation["modelSha256"])
    digest = sha256()
    schedules = sha256()
    events = {name: [] for name in CONDITIONS}
    controls = {name: {} for name in CONDITIONS}
    rows = {name: [] for name in CONDITIONS}
    for seed, fault in cases():
        if physical_action(fault) != fault.action_second:
            raise ValueError("Invalid physical action label")
        plan = study.Plan(fault=fault)
        event_labels = study.labels_for(seed, plan)
        normal_labels = study.labels_for(seed, study.Plan())
        schedule = {
            "seed": seed,
            "fault": asdict(fault),
            "turns": {name: p.turn for name, p in returns(fault).items()},
            "eventLabels": asdict(event_labels),
            "normalLabels": asdict(normal_labels),
        }
        schedules.update(
            json.dumps(schedule, sort_keys=True, default=datetime.isoformat).encode()
            + b"\n"
        )
        original = list(study.frames(seed, plan, "original", digest))
        trials = {}
        for name in CONDITIONS:
            event = trials[name] = _run(seed, original, event_labels, model, name)
            events[name].append(event.report)
            rows[name].append(
                {
                    "seed": seed,
                    "direction": fault.direction,
                    "rateMilliLpmPerSecond": fault.rate_milli_lpm_per_second,
                    "actionSecond": fault.action_second,
                    "returns": {},
                }
            )
        for kind, transient in returns(fault).items():
            if physical_action(transient) is not None:
                raise ValueError("Transient meets the action criterion")
            alternate = list(
                study.frames(seed, study.Plan(fault=transient), "original", digest)
            )
            verify_inputs(original, alternate, transient.turn + 1)
            for name in CONDITIONS:
                normal = _run(seed, alternate, normal_labels, model, name)
                controls[name].setdefault(kind, []).append(normal.report)
                pair = _compare(
                    trials[name], normal, event_labels.episodes[0], event_labels.start
                )
                rows[name][-1]["returns"][kind] = {
                    "firstDifferentSecond": transient.turn + 1,
                    **pair,
                }
    results = {}
    for name, runs in events.items():
        pairs = rows[name]
        results[name] = {
            "delivery": asdict(delivery.CONDITIONS[name]),
            "uniqueEvents": len(runs),
            "events": summarize(runs, "withML")["metrics"],
            "beforeActionAgainstAllReturns": sum(
                all(p["headroomMs"] > 0 for p in row["returns"].values())
                for row in pairs
            ),
            "controls": {
                kind: _control_summary([p["returns"][kind] for p in pairs], trials)
                for kind, trials in controls[name].items()
            },
            "examples": [p for p in pairs if p["seed"] in (12109, 12113, 12133)],
        }
    return {
        "schema": "flow-paired-prefix-1",
        "source": "SYNTHETIC_DEVELOPMENT",
        "promotionEligible": False,
        "mode": "SHADOW",
        "sampleIntervalSeconds": 1,
        "actionErrorMilliLpm": ACTION_ERROR_MILLI_LPM,
        "actionDwellSeconds": ACTION_DWELL_SECONDS,
        "delaySequences": [45, 51],
        "seedRange": [12101, 12148],
        "scheduleAndLabelsSha256": schedules.hexdigest(),
        "modelSha256": validation["modelSha256"],
        "originalFramesSha256": digest.hexdigest(),
        "sourceSha256Lf": sources,
        "conditions": results,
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
