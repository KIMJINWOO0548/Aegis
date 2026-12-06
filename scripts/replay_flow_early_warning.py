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
from pathlib import Path
from tempfile import TemporaryDirectory

from aegis.archive_backup import MAX_DATABASE_BYTES, MAX_RAW_ROWS
from aegis.collector import SIGNAL_UNITS
from aegis.contracts import VERSION, Observation
from aegis.evaluation import MODEL_VERSION, Evaluator
from aegis.flow_early_warning import FLOW_MODEL_VERSION
from aegis.raw_history import (
    MAX_PAYLOAD_BYTES,
    RawQueryError,
    _batch,
    _schema,
    _timestamp,
)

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
class Episode:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Labels:
    start: datetime
    end: datetime
    episodes: tuple[Episode, ...]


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
    """Read explicit labeled exposure and disjoint positive episodes, all half-open."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("schemaVersion") != "flow-early-warning-labels-1"
    ):
        raise ValueError("Expected flow-early-warning-labels-1 labels.")
    result = {}
    for run in data["runs"]:
        key = run["deviceId"], run["runId"]
        start, end = _timestamp(run["fromUtc"]), _timestamp(run["toUtc"])
        episodes = tuple(
            Episode(_timestamp(event["startAtUtc"]), _timestamp(event["endAtUtc"]))
            for event in run["episodes"]
        )
        if (
            any(not isinstance(part, str) or not part for part in key)
            or key in result
            or start >= end
            or any(
                not start <= episode.start < episode.end <= end for episode in episodes
            )
            or any(first.end > second.start for first, second in pairwise(episodes))
        ):
            raise ValueError(
                "Label runs must be unique, with ordered, nonoverlapping episodes inside their exposure."
            )
        result[key] = Labels(start, end, episodes)
    return result


def score_alarms(
    alarms: Iterable[Alarm], labels: Labels | None, ready_at: Iterable[datetime] = ()
):
    if labels is None:
        return None

    onsets = tuple(episode.start for episode in labels.episodes)

    def episode_index_at(stamp: datetime):
        index = bisect_right(onsets, stamp) - 1
        return index if index >= 0 and stamp < labels.episodes[index].end else None

    groups = [[] for _ in labels.episodes]
    false_alarms = 0
    for alarm in alarms:
        if not labels.start <= alarm.observed_at < labels.end:
            continue
        index = episode_index_at(alarm.observed_at)
        if index is None:
            false_alarms += 1
        else:
            groups[index].append(alarm)

    ready = Counter(
        episode_index_at(stamp)
        for stamp in ready_at
        if labels.start <= stamp < labels.end
    )

    detected = sum(bool(group) for group in groups)
    negative_seconds = (labels.end - labels.start).total_seconds() - sum(
        (episode.end - episode.start).total_seconds() for episode in labels.episodes
    )
    return {
        "fromUtc": labels.start.isoformat(),
        "toUtc": labels.end.isoformat(),
        "labeledNegativeSeconds": negative_seconds,
        "labeledNegativeReadyBatches": ready[None],
        "falseAlarms": false_alarms if ready[None] else None,
        "episodesDetected": detected,
        "episodesMissed": len(groups) - detected,
        "duplicateAlarmsDuringEpisodes": sum(
            max(0, len(group) - 1) for group in groups
        ),
        "episodes": [
            {
                "startAtUtc": episode.start.isoformat(),
                "endAtUtc": episode.end.isoformat(),
                "readyBatches": ready[index],
                "firstAlarm": group[0].as_json() if group else None,
                "detectionDelaySeconds": (
                    group[0].observed_at - episode.start
                ).total_seconds()
                if group
                else None,
            }
            for index, (episode, group) in enumerate(
                zip(labels.episodes, groups, strict=True)
            )
        ],
    }


def compare_run(key: RunKey, batches: Iterable[ArchiveBatch], labels: Labels | None):
    evaluator = Evaluator(key[0])
    alarms = {"ewma": [], "earlyWarning": []}
    states = {name: Counter() for name in alarms}
    ready = {name: [] for name in alarms}
    last_warning_id = None
    early_active = False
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
        first = first or batch
        previous = batch
        batch_count += 1

        evaluator.accept(list(batch.rows), continuous=continuous)
        diagnostics = evaluator.diagnostics()
        alarm = Alarm(batch.observed_at, batch.received_at)
        state = diagnostics["evaluation"]
        states["ewma"][state] += 1
        if labels is not None and state in {"NORMAL", "ANOMALOUS"}:
            ready["ewma"].append(batch.observed_at)
        if state == "ANOMALOUS":
            warning = evaluator.warnings()[-1]
            if warning.id != last_warning_id:
                alarms["ewma"].append(alarm)
                last_warning_id = warning.id

        early = diagnostics["earlyWarning"]
        states["earlyWarning"][early["state"]] += 1
        if labels is not None and early["state"] == "READY":
            ready["earlyWarning"].append(batch.observed_at)
        if early["warning"] and not early_active:
            alarms["earlyWarning"].append(alarm)
        early_active = bool(early["warning"])

    if first is None or previous is None:
        raise ValueError("Cannot evaluate an empty run.")

    # A label outside acquired coverage cannot support either a miss or normal exposure.
    if (
        labels is not None
        and not first.observed_at <= labels.start < labels.end <= previous.observed_at
    ):
        raise ValueError(
            "The labeled exposure must lie within the observed span of its archive run."
        )

    metrics = {
        name: score_alarms(alerts, labels, ready[name])
        for name, alerts in alarms.items()
    }
    baseline, candidate = metrics["ewma"], metrics["earlyWarning"]
    if baseline is not None and candidate is not None:
        for before, after in zip(
            baseline["episodes"], candidate["episodes"], strict=True
        ):
            baseline_delay = before["detectionDelaySeconds"]
            candidate_delay = after["detectionDelaySeconds"]
            after["leadVsEwmaSeconds"] = (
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
        "models": {
            name: {
                "states": dict(states[name]),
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
        "schemaVersion": "flow-early-warning-replay-1",
        "archiveFormat": "RAW_V1",
        "sourceDeclaration": "SIMULATOR",
        "baseline": MODEL_VERSION,
        "candidate": FLOW_MODEL_VERSION,
        "ordering": "Source sequence within each independent device/run; no fitting across runs.",
        "scoring": "First new alert onset inside each half-open episode. Delays use observation time.",
        "coverage": "False alarms are unknown without evaluated batches in labeled negative exposure.",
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
        help="Independent flow-early-warning-labels-1 JSON. Without it label metrics are null.",
    )
    args = parser.parse_args()
    try:
        report = compare(args.archive, read_labels(args.labels) if args.labels else {})
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
