"""Compare fixed flow candidates on the same independently labeled archive run."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID

from aegis.evaluation import Evaluator
from aegis.flow_early_warning import MAX_GAP_SECONDS, SETPOINT_STEP_LPM
from aegis.flow_forecast import FORECAST_STALE_SECONDS, ShadowFlowForecast
from aegis.flow_risk_model import FlowRiskModel

if __package__:
    from .flow_persistence_baseline import SustainedExceedance
    from .replay_flow_early_warning import (
        Alarm,
        ArchiveBatch,
        Episode,
        Labels,
        RunKey,
        _covered_seconds,
        _interval_index,
    )
else:
    from flow_persistence_baseline import SustainedExceedance
    from replay_flow_early_warning import (
        Alarm,
        ArchiveBatch,
        Episode,
        Labels,
        RunKey,
        _covered_seconds,
        _interval_index,
    )

METHODS = ("shadow", "v1", "persistence")


@dataclass
class _Method:
    states: Counter[str] = field(default_factory=Counter)
    ready_frames: int = 0
    normal_ready_frames: int = 0
    normal_ready_seconds: float = 0.0
    false_starts: int = 0
    common_normal_false_starts: int = 0
    unlabeled_starts: int = 0
    starts: list[Alarm] = field(default_factory=list)
    first_by_episode: dict[int, Alarm] = field(default_factory=dict)
    pre_action_ready: Counter[int] = field(default_factory=Counter)


class _Comparators:
    methods = METHODS

    def __init__(self, key: RunKey, model: FlowRiskModel):
        self.evaluator = Evaluator(key[0])
        self.shadow = ShadowFlowForecast(model, None)
        self.persistence = SustainedExceedance()
        self.run_id = UUID(key[1])
        self.previous_context = None

    def accept(
        self, batch: ArchiveBatch, *, continuous: bool, fresh: bool
    ) -> dict[str, tuple[str, bool]]:
        if not fresh or not batch.rows:
            self.evaluator.unavailable()
            self.shadow.unavailable()
            self.persistence.accept(batch.observed_at, None, continuous=False)
            self.previous_context = None
            return dict.fromkeys(METHODS, ("UNAVAILABLE", False))

        rows = list(batch.rows)
        self.evaluator.accept(rows, continuous=continuous)
        diagnostics = self.evaluator.diagnostics()
        v1 = diagnostics["earlyWarning"]

        # Use the same frame validation and regime boundaries as the stage 1 replay.
        residual = context = None
        if all(issue["reasonCode"] == "GAP" for issue in diagnostics["issues"]):
            by_key = {row.signalKey: row for row in rows}
            actual, target = by_key["actualFlowLpm"], by_key["setpointFlowLpm"]
            if actual.value is not None and target.value is not None:
                residual = actual.value - target.value
                context = (target.modeId, target.deviceStateVersion, target.value)
        previous = self.previous_context
        same_context = context is not None and (
            previous is None
            or (
                context[:2] == previous[:2]
                and abs(context[2] - previous[2]) < SETPOINT_STEP_LPM
            )
        )
        persistence_active = self.persistence.accept(
            batch.observed_at, residual, continuous=continuous and same_context
        )
        self.previous_context = context

        self.shadow.accept(rows, self.run_id, batch.observed_at, continuous=continuous)
        shadow = self.shadow.diagnostics(current=True, now=batch.received_at)
        shadow_active = (
            shadow["state"] == "READY" and shadow["riskScore"] >= shadow["threshold"]
        )
        return {
            "shadow": (shadow["state"], shadow_active),
            "v1": (v1["state"], v1["warning"]),
            "persistence": (
                "READY" if residual is not None else "UNAVAILABLE",
                persistence_active,
            ),
        }


def _event_report(episode: Episode, alarm: Alarm | None, ready_frames: int):
    action = episode.action_at
    observed_lead = received_lead = None
    if action is None:
        status = "NO_ACTION_LABEL"
    elif alarm is None:
        status = "MISSED" if ready_frames else "INOPERABLE"
    else:
        observed_lead = (action - alarm.observed_at).total_seconds()
        received_lead = (action - alarm.received_at).total_seconds()
        status = "TIMELY" if observed_lead > 0 and received_lead > 0 else "LATE"
    return {
        "onsetAtUtc": episode.start.isoformat(),
        "actionAtUtc": action.isoformat() if action is not None else None,
        "recoveryAtUtc": episode.end.isoformat(),
        "status": status,
        "preActionReadyFrames": ready_frames,
        "firstAlert": alarm.as_json() if alarm is not None else None,
        "observedDetectionDelaySeconds": (
            alarm.observed_at - episode.start
        ).total_seconds()
        if alarm is not None
        else None,
        "receivedDetectionDelaySeconds": (
            alarm.received_at - episode.start
        ).total_seconds()
        if alarm is not None
        else None,
        "observedLeadSeconds": observed_lead,
        "receivedLeadSeconds": received_lead,
    }


def replay_run(
    key: RunKey, batches: Iterable[ArchiveBatch], labels: Labels, model: FlowRiskModel
) -> dict:
    """Score first warning onsets, retaining label-blind model state across intervals."""
    return _score_run(key, batches, labels, _Comparators(key, model))


def _score_run(
    key: RunKey,
    batches: Iterable[ArchiveBatch],
    labels: Labels,
    comparators: _Comparators,
) -> dict:
    normals = labels.normal_intervals
    if normals is None:
        raise ValueError(
            "Holdout replay requires explicitly verified normal intervals."
        )
    episodes = labels.episodes
    methods = {name: _Method() for name in comparators.methods}
    previous = first = None
    previous_ready: set[str] = set()
    previous_active: set[str] = set()
    previous_normal_index = None
    frames = labeled_frames = stale_frames = missing_sequences = (
        common_normal_frames
    ) = 0
    common_normal_seconds = 0.0

    for batch in batches:
        if (batch.device_id, batch.run_id) != key:
            raise ValueError(
                "Archive batch identity does not match the selected device and run."
            )
        stamp, receipt = batch.observed_at, batch.received_at
        if stamp.utcoffset() is None or receipt.utcoffset() is None:
            raise ValueError("Observation and receipt clocks must include a timezone.")
        continuous = False
        if previous is not None:
            if batch.sequence <= previous.sequence or stamp <= previous.observed_at:
                raise ValueError(
                    "Source sequences and observation times must strictly increase."
                )
            if receipt < previous.received_at:
                raise ValueError(
                    "Receipt times must not regress within an archive run."
                )
            skipped = batch.sequence - previous.sequence - 1
            missing_sequences += skipped
            continuous = (
                skipped == 0
                and (stamp - previous.observed_at).total_seconds() <= MAX_GAP_SECONDS
            )

        fresh = -1 <= (receipt - stamp).total_seconds() <= FORECAST_STALE_SECONDS
        stale_frames += not fresh
        decisions = comparators.accept(batch, continuous=continuous, fresh=fresh)
        ready = {name for name, (state, _) in decisions.items() if state == "READY"}
        active = {
            name
            for name, (_, warning) in decisions.items()
            if name in ready and warning
        }
        if not continuous:
            previous_active.clear()

        episode_index = _interval_index(episodes, stamp)
        normal_index = _interval_index(normals, stamp)
        normal = normal_index is not None
        # Require two ready endpoints and contiguous source observations. Never fill gaps.
        both_ready = previous_ready & ready
        if continuous and both_ready:
            # Count a verified normal interval only when a ready endpoint was observed in it.
            observed_normals = tuple(
                normals[index]
                for index in sorted(
                    index
                    for index in {previous_normal_index, normal_index}
                    if index is not None
                )
            )
            seconds = _covered_seconds(observed_normals, previous.observed_at, stamp)
            for name in both_ready:
                methods[name].normal_ready_seconds += seconds
            if len(both_ready) == len(methods):
                common_normal_seconds += seconds

        labeled = normal or episode_index is not None
        in_exposure = labels.start <= stamp < labels.end
        common = len(ready) == len(methods)
        labeled_frames += labeled
        common_normal_frames += normal and common

        for name, method in methods.items():
            method.states[decisions[name][0]] += 1
            if name in ready:
                method.ready_frames += labeled
                method.normal_ready_frames += normal
                if episode_index is not None:
                    action = episodes[episode_index].action_at
                    if action is not None and stamp < action and receipt < action:
                        method.pre_action_ready[episode_index] += 1
            if name not in active or name in previous_active:
                continue
            alarm = Alarm(stamp, receipt)
            method.starts.append(alarm)
            if episode_index is not None:
                method.first_by_episode.setdefault(episode_index, alarm)
            elif normal:
                method.false_starts += 1
                method.common_normal_false_starts += common
            elif in_exposure:
                method.unlabeled_starts += 1

        previous_active, previous_ready = active, ready
        previous_normal_index = normal_index
        previous = batch
        first = first or batch
        frames += 1

    if first is None or previous is None:
        raise ValueError("Cannot replay an empty archive run.")
    if (
        not first.observed_at
        <= labels.start
        < labels.end
        <= (previous.observed_at + timedelta(seconds=MAX_GAP_SECONDS))
    ):
        raise ValueError(
            "Labeled exposure must remain inside the archived observation span."
        )

    return {
        "deviceId": key[0],
        "runId": key[1],
        "frames": frames,
        "labeledFrames": labeled_frames,
        "staleFrames": stale_frames,
        "missingSequences": missing_sequences,
        "commonReadyNormalSeconds": common_normal_seconds,
        "commonReadyNormalFrames": common_normal_frames,
        "models": {
            name: {
                "states": dict(method.states),
                "readyFrames": method.ready_frames,
                "readiness": method.ready_frames / labeled_frames
                if labeled_frames
                else None,
                "normalReadySeconds": method.normal_ready_seconds,
                "falseStarts": method.false_starts
                if method.normal_ready_frames
                else None,
                "commonNormalFalseStarts": method.common_normal_false_starts
                if common_normal_frames
                else None,
                "unlabeledStarts": method.unlabeled_starts,
                "alertOnsets": [alarm.as_json() for alarm in method.starts],
                "events": [
                    _event_report(
                        episode,
                        method.first_by_episode.get(index),
                        method.pre_action_ready[index],
                    )
                    for index, episode in enumerate(episodes)
                ],
            }
            for name, method in methods.items()
        },
    }
