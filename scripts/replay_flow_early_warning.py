"""Compare flow advisories on closed Aegis raw archives. Optional independent UTC labels are scored after replay."""

import argparse
import json
import shutil
import sqlite3
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby, pairwise
from operator import attrgetter
from pathlib import Path
from tempfile import TemporaryDirectory

from aegis.archive_backup import MAX_DATABASE_BYTES, MAX_RAW_ROWS
from aegis.collector import SIGNAL_UNITS
from aegis.contracts import VERSION, Observation
from aegis.evaluation import MODEL_VERSION, Evaluator
from aegis.flow_early_warning import (
    FLOW_MODEL_VERSION,
    LIMIT_LPM,
    MAX_GAP_SECONDS,
    SETPOINT_STEP_LPM,
)
from aegis.raw_history import (
    MAX_PAYLOAD_BYTES,
    RawQueryError,
    _batch,
    _schema,
    _timestamp,
)

if __package__:
    from .flow_persistence_baseline import PERSISTENCE_SECONDS, SustainedExceedance
else:
    from flow_persistence_baseline import PERSISTENCE_SECONDS, SustainedExceedance

type RunKey = tuple[str, str]


@dataclass(frozen=True)
class ArchiveBatch:
    device_id: str
    run_id: str
    sequence: int
    observed_at: datetime
    received_at: datetime
    rows: tuple[Observation, ...]


@dataclass(frozen=True)
class Alarm:
    observed_at: datetime
    received_at: datetime

    def as_json(self):
        return {
            "observedAtUtc": self.observed_at.isoformat(),
            "receivedAtUtc": self.received_at.isoformat(),
        }


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Episode(Interval):
    action_at: datetime | None = None


@dataclass(frozen=True)
class Labels:
    start: datetime
    end: datetime
    episodes: tuple[Episode, ...]
    normal_intervals: tuple[Interval, ...] | None = None


def _normal_intervals(labels: Labels) -> tuple[Interval, ...]:
    if labels.normal_intervals is not None:
        return labels.normal_intervals
    # The legacy label format declares the whole exposure outside events normal.
    intervals = []
    start = labels.start
    for event in labels.episodes:
        if start < event.start:
            intervals.append(Interval(start, event.start))
        start = event.end
    if start < labels.end:
        intervals.append(Interval(start, labels.end))
    return tuple(intervals)


def _interval_index(intervals: tuple[Interval, ...], stamp: datetime) -> int | None:
    index = bisect_right(intervals, stamp, key=attrgetter("start")) - 1
    return index if index >= 0 and stamp < intervals[index].end else None


def _covered_seconds(intervals: tuple[Interval, ...], start: datetime, end: datetime):
    first = bisect_right(intervals, start, key=attrgetter("end"))
    seconds = 0.0
    for index in range(first, len(intervals)):
        interval = intervals[index]
        if interval.start >= end:
            break
        seconds += (min(interval.end, end) - max(interval.start, start)).total_seconds()
    return seconds


def _false_alarm_rate(alarms: int | None, ready_seconds: float) -> float | None:
    return (
        alarms * 3600 / ready_seconds
        if alarms is not None and ready_seconds > 0
        else None
    )


def _file_identity(path: Path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not path.is_file():
        raise ValueError("Archive files must be regular files.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def read_archive(path: Path) -> Iterator[ArchiveBatch]:
    """Replay a private copy of a closed raw archive, including any retained WAL."""
    path = path.resolve(strict=True)
    wal = path.with_name(path.name + "-wal")
    journal = path.with_name(path.name + "-journal")
    family = (path, wal, journal)
    identities = tuple(_file_identity(file) for file in family)
    if identities[0] is None or identities[2] is not None:
        raise ValueError(
            "Replay requires a closed Aegis archive without a rollback journal."
        )
    if sum(identity[2] for identity in identities if identity) > MAX_DATABASE_BYTES:
        raise ValueError("Archive exceeds the offline replay size limit.")

    with TemporaryDirectory(prefix="aegis-flow-replay-") as temporary:
        copy = Path(temporary) / "archive.sqlite3"
        shutil.copyfile(path, copy)
        if identities[1] is not None:
            shutil.copyfile(wal, copy.with_name(copy.name + "-wal"))
        if tuple(_file_identity(file) for file in family) != identities:
            raise ValueError(
                "The archive changed while being copied. Stop its writer before replay."
            )

        try:
            with closing(sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                _schema(db)
                records = db.execute(
                    """SELECT device_id,run_id,sequence,observed_at_utc,received_at_utc,
                              equipment_id,module_id,
                              CASE WHEN length(CAST(payload_json AS BLOB)) <= ? THEN payload_json END
                       FROM raw_batches ORDER BY device_id,run_id,sequence LIMIT ?""",
                    (MAX_PAYLOAD_BYTES, MAX_RAW_ROWS + 1),
                )
                for index, record in enumerate(records):
                    if index == MAX_RAW_ROWS or record[-1] is None:
                        raise ValueError(
                            "Archive exceeds the offline replay row or batch size limit."
                        )
                    device_id, run_id, sequence = record[:3]
                    observed, snapshot, receipt, _, _ = _batch(
                        record, device_id, run_id
                    )
                    received = _timestamp(receipt)
                    rows = tuple(
                        Observation(
                            schemaVersion=VERSION,
                            observationId=f"{run_id}:{sequence}:{signal['signalKey']}",
                            deviceId=device_id,
                            observedAtUtc=observed,
                            receivedAtUtc=received,
                            deviceStateVersion=snapshot["deviceStateVersion"],
                            modeId=snapshot["modeId"],
                            **signal,
                        )
                        for signal in snapshot["signals"]
                        if signal["signalKey"] in SIGNAL_UNITS
                    )
                    yield ArchiveBatch(
                        device_id, run_id, sequence, observed, received, rows
                    )
        except RawQueryError as error:
            raise ValueError(error.message) from error


def read_labels(path: Path) -> dict[RunKey, Labels]:
    """Read independent half-open label intervals."""
    return parse_labels(json.loads(path.read_text(encoding="utf-8")))


def parse_labels(data: object) -> dict[RunKey, Labels]:
    """Validate label intervals in an already-decoded document."""
    legacy = "flow-early-warning-labels-1"
    explicit = "flow-early-warning-labels-2"
    if not isinstance(data, dict) or data.get("schemaVersion") not in (
        legacy,
        explicit,
    ):
        raise ValueError(
            "Expected flow-early-warning-labels-1 or flow-early-warning-labels-2 labels."
        )
    if not isinstance(data.get("runs"), list):
        raise TypeError("Label runs must be an array.")

    result = {}
    for run in data["runs"]:
        key = run["deviceId"], run["runId"]
        start, end = _timestamp(run["fromUtc"]), _timestamp(run["toUtc"])
        events = run["episodes"]
        normals = (
            run.get("normalIntervals") if data["schemaVersion"] == explicit else None
        )
        if not isinstance(events, list) or (
            data["schemaVersion"] == explicit and not isinstance(normals, list)
        ):
            raise ValueError("Episodes and v2 normalIntervals must be explicit arrays.")

        episodes = tuple(
            Episode(
                _timestamp(event["startAtUtc"]),
                _timestamp(event["endAtUtc"]),
                _timestamp(action)
                if (action := event.get("actionAtUtc")) is not None
                else None,
            )
            for event in events
        )
        verified_normal = (
            tuple(
                Interval(_timestamp(item["startAtUtc"]), _timestamp(item["endAtUtc"]))
                for item in normals
            )
            if normals is not None
            else None
        )
        intervals = sorted(
            (*episodes, *(verified_normal or ())), key=attrgetter("start")
        )
        if (
            any(not isinstance(part, str) or not part for part in key)
            or key in result
            or start >= end
            or any(not start <= item.start < item.end <= end for item in intervals)
            or any(first.end > second.start for first, second in pairwise(episodes))
            or any(
                first.end > second.start
                for first, second in pairwise(verified_normal or ())
            )
            or any(first.end > second.start for first, second in pairwise(intervals))
        ):
            raise ValueError(
                "Label runs must be unique, with ordered, nonoverlapping intervals inside their exposure."
            )
        if any(
            event.action_at is not None
            and not event.start <= event.action_at < event.end
            for event in episodes
        ):
            raise ValueError("Action time must lie within its event interval.")
        result[key] = Labels(start, end, episodes, verified_normal)
    return result


def score_alarms(
    alarms: Iterable[Alarm], labels: Labels | None, ready_at: Iterable[datetime] = ()
):
    if labels is None:
        return None

    normals = _normal_intervals(labels)
    groups = [[] for _ in labels.episodes]
    false_alarms = ignored_unlabeled = 0
    for alarm in alarms:
        stamp = alarm.observed_at
        if not labels.start <= stamp < labels.end:
            continue
        index = _interval_index(labels.episodes, stamp)
        if index is not None:
            groups[index].append(alarm)
        elif _interval_index(normals, stamp) is not None:
            false_alarms += 1
        else:
            ignored_unlabeled += 1

    ready = Counter()
    ready_normal = 0
    for stamp in ready_at:
        index = _interval_index(labels.episodes, stamp)
        if index is not None:
            ready[index] += 1
        elif _interval_index(normals, stamp) is not None:
            ready_normal += 1

    detected = sum(bool(group) for group in groups)
    negative_seconds = _covered_seconds(normals, labels.start, labels.end)
    positive_seconds = _covered_seconds(labels.episodes, labels.start, labels.end)
    episode_metrics = []
    for index, (episode, group) in enumerate(zip(labels.episodes, groups, strict=True)):
        first = group[0] if group else None
        action = episode.action_at
        episode_metrics.append(
            {
                "startAtUtc": episode.start.isoformat(),
                "endAtUtc": episode.end.isoformat(),
                "actionAtUtc": action.isoformat() if action else None,
                "readyBatches": ready[index],
                "firstAlarm": first.as_json() if first else None,
                "detectionDelaySeconds": (
                    first.observed_at - episode.start
                ).total_seconds()
                if first
                else None,
                "receiptDetectionDelaySeconds": (
                    first.received_at - episode.start
                ).total_seconds()
                if first
                else None,
                "leadBeforeActionSeconds": (action - first.observed_at).total_seconds()
                if action and first
                else None,
                "receiptLeadBeforeActionSeconds": (
                    action - first.received_at
                ).total_seconds()
                if action and first
                else None,
            }
        )
    return {
        "fromUtc": labels.start.isoformat(),
        "toUtc": labels.end.isoformat(),
        "labeledNegativeSeconds": negative_seconds,
        "labeledNegativeReadyBatches": ready_normal,
        "unlabeledSeconds": max(
            0.0,
            (labels.end - labels.start).total_seconds()
            - negative_seconds
            - positive_seconds,
        ),
        "falseAlarms": false_alarms if ready_normal else None,
        "ignoredUnlabeledAlerts": ignored_unlabeled,
        "episodesDetected": detected,
        "episodesMissed": len(groups) - detected,
        "duplicateAlarmsDuringEpisodes": sum(
            max(0, len(group) - 1) for group in groups
        ),
        "episodes": episode_metrics,
    }


def compare_run(key: RunKey, batches: Iterable[ArchiveBatch], labels: Labels | None):
    evaluator = Evaluator(key[0])
    sustained = SustainedExceedance()
    alarms = {"ewma": [], "earlyWarning": [], "sustainedExceedance": []}
    states = {name: Counter() for name in alarms}
    ready = {name: [] for name in alarms}
    ready_counts = Counter()
    normal_intervals = _normal_intervals(labels) if labels else ()
    normal_ready_seconds = dict.fromkeys(alarms, 0.0)
    common_normal_seconds = 0.0
    common_normal_ready = set()
    previous_ready = set()
    last_warning_id = None
    early_active = sustained_active = False
    previous_context = None
    first = previous = None
    batch_count = skipped_sequences = 0

    for batch in batches:
        if previous is not None and batch.observed_at <= previous.observed_at:
            raise ValueError(
                "Archive observation time must increase in source sequence order."
            )
        continuous = previous is None or batch.sequence == previous.sequence + 1
        if not continuous:
            skipped_sequences += batch.sequence - previous.sequence - 1
        if (
            labels is not None
            and previous is not None
            and continuous
            and (batch.observed_at - previous.observed_at).total_seconds()
            <= MAX_GAP_SECONDS
        ):
            normal_seconds = _covered_seconds(
                normal_intervals, previous.observed_at, batch.observed_at
            )
            for name in previous_ready:
                normal_ready_seconds[name] += normal_seconds
            if len(previous_ready) == len(alarms):
                common_normal_seconds += normal_seconds

        first = first or batch
        previous = batch
        batch_count += 1
        evaluator.accept(list(batch.rows), continuous=continuous)
        diagnostics = evaluator.diagnostics()
        alarm = Alarm(batch.observed_at, batch.received_at)
        state = diagnostics["evaluation"]
        states["ewma"][state] += 1
        if state == "ANOMALOUS":
            warning = evaluator.warnings()[-1]
            if warning.id != last_warning_id:
                alarms["ewma"].append(alarm)
                last_warning_id = warning.id

        early = diagnostics["earlyWarning"]
        states["earlyWarning"][early["state"]] += 1
        if early["warning"] and not early_active:
            alarms["earlyWarning"].append(alarm)
        early_active = bool(early["warning"])

        # The EWMA evaluator has already validated the frame. GAP alone means
        # the new frame is valid but must start a new persistence window.
        residual = context = None
        if all(issue["reasonCode"] == "GAP" for issue in diagnostics["issues"]):
            by_key = {row.signalKey: row for row in batch.rows}
            actual, target = by_key["actualFlowLpm"], by_key["setpointFlowLpm"]
            if actual.value is not None and target.value is not None:
                residual = actual.value - target.value
                context = (target.modeId, target.deviceStateVersion, target.value)
        same_context = context is not None and (
            previous_context is None
            or (
                context[:2] == previous_context[:2]
                and abs(context[2] - previous_context[2]) < SETPOINT_STEP_LPM
            )
        )
        active = sustained.accept(
            batch.observed_at, residual, continuous=continuous and same_context
        )
        if active and not sustained_active:
            alarms["sustainedExceedance"].append(alarm)
        sustained_active = active
        previous_context = context
        states["sustainedExceedance"][
            "READY" if residual is not None else "UNAVAILABLE"
        ] += 1

        decisions = {
            "ewma": state in {"NORMAL", "ANOMALOUS"},
            "earlyWarning": early["state"] == "READY",
            "sustainedExceedance": residual is not None,
        }
        previous_ready = {name for name, judgeable in decisions.items() if judgeable}
        ready_counts.update(previous_ready)
        if labels is not None:
            for name in previous_ready:
                ready[name].append(batch.observed_at)
            if (
                len(previous_ready) == len(alarms)
                and _interval_index(normal_intervals, batch.observed_at) is not None
            ):
                common_normal_ready.add(batch.observed_at)

    if first is None or previous is None:
        raise ValueError("Cannot evaluate an empty run.")

    if (
        labels is not None
        and not first.observed_at <= labels.start < labels.end <= previous.observed_at
    ):
        raise ValueError(
            "The labeled exposure must lie within the observed span of its archive run."
        )

    metrics = {}
    common_metrics = {}
    for name, alerts in alarms.items():
        result = score_alarms(alerts, labels, ready[name])
        metrics[name] = result
        if result is not None:
            exposure = normal_ready_seconds[name]
            result["labeledNegativeReadySeconds"] = exposure
            result["falseAlarmsPerReadyHour"] = _false_alarm_rate(
                result["falseAlarms"], exposure
            )
            count = (
                sum(alarm.observed_at in common_normal_ready for alarm in alerts)
                if common_normal_ready
                else None
            )
            common_metrics[name] = {
                "falseAlarms": count,
                "falseAlarmsPerReadyHour": _false_alarm_rate(
                    count, common_normal_seconds
                ),
            }

    candidate = metrics["earlyWarning"]
    if candidate is not None:
        for reference, field in (
            ("ewma", "leadVsEwmaSeconds"),
            ("sustainedExceedance", "leadVsSustainedExceedanceSeconds"),
        ):
            reference_result = metrics[reference]
            for before, after in zip(
                reference_result["episodes"], candidate["episodes"], strict=True
            ):
                baseline_delay = before["detectionDelaySeconds"]
                candidate_delay = after["detectionDelaySeconds"]
                after[field] = (
                    baseline_delay - candidate_delay
                    if baseline_delay is not None and candidate_delay is not None
                    else None
                )

    return {
        "deviceId": key[0],
        "runId": key[1],
        "firstObservedAtUtc": first.observed_at.isoformat(),
        "lastObservedAtUtc": previous.observed_at.isoformat(),
        "firstSequence": first.sequence,
        "lastSequence": previous.sequence,
        "batches": batch_count,
        "missingSequences": skipped_sequences,
        "commonReadyNormal": {
            "seconds": common_normal_seconds,
            "readyBatches": len(common_normal_ready),
            "models": common_metrics,
        }
        if labels is not None
        else None,
        "models": {
            name: {
                "states": dict(states[name]),
                "readyBatches": ready_counts[name],
                "readyFraction": ready_counts[name] / batch_count,
                "alertOnsets": [alarm.as_json() for alarm in alerts],
                "labeledMetrics": metrics[name],
            }
            for name, alerts in alarms.items()
        },
    }


def compare(archives: Iterable[Path], labels: dict[RunKey, Labels]):
    runs = {}
    for path in archives:
        for key, batches in groupby(
            read_archive(path), key=lambda batch: (batch.device_id, batch.run_id)
        ):
            if key in runs:
                raise ValueError(
                    "The same device and run must not be supplied in multiple archives."
                )
            runs[key] = compare_run(key, batches, labels.get(key))
    if not runs:
        raise ValueError("No valid archived runs were found.")
    if labels.keys() - runs.keys():
        raise ValueError("Labels reference device/run pairs absent from the archives.")
    return {
        "schemaVersion": "flow-early-warning-replay-2",
        "archiveFormat": "RAW_V1",
        "sourceDeclaration": "SIMULATOR",
        "baseline": MODEL_VERSION,
        "candidate": FLOW_MODEL_VERSION,
        "sameCadenceBaseline": {
            "modelVersion": "sustained-flow-limit-dev-1",
            "limitLpm": LIMIT_LPM,
            "persistenceSeconds": PERSISTENCE_SECONDS,
        },
        "ordering": "Source sequence within each independent device/run; no fitting across runs.",
        "scoring": "First new alert onset inside each half-open episode. Observation and receipt delays are separate.",
        "coverage": "False alarms count only during labeled normal intervals. Ready exposure excludes gaps and missing sequences.",
        "runs": list(runs.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archive",
        action="append",
        required=True,
        type=Path,
        help="Closed RAW_V1 SQLite archive; repeat for independent archives.",
    )
    parser.add_argument(
        "--labels",
        type=Path,
        help="Independent labels v2 JSON with explicit normal intervals. Legacy v1 labels are accepted.",
    )
    args = parser.parse_args()
    try:
        report = compare(args.archive, read_labels(args.labels) if args.labels else {})
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
