"""Supervise independent module collectors and retain only bounded latest summaries."""

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from aegis.collector import SIGNAL_UNITS, SourceConfig, _unique_sources
from aegis.contracts import (DeviceHealth, Observation, ObservationEvaluation, ObservationQuality,
                             UtcTimestamp,
                             VERSION, Warning, WarningTimeline)
from aegis.equipment_projection import equipment_result_current, validate_equipment_results
from aegis.flow_early_warning import FLOW_MODEL_VERSION, inactive_early_warning
from aegis.flow_forecast import FEATURE_UNITS, FORECAST_SCHEMA_VERSION, FORECAST_STALE_SECONDS, inactive_forecast
from aegis.flow_risk_model import MODEL_VERSION as FORECAST_MODEL_VERSION, REQUIRED_SIGNAL_KEYS, SUPPORTED_MODE_IDS
from aegis.signal_review import FlowReview, unavailable_review


MAX_FRAME_BYTES = 1048576
SUMMARY_STALE_SECONDS = 3
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_UTC_TIMESTAMP = TypeAdapter(UtcTimestamp)


def _count(value, maximum=2**63 - 1):
    return type(value) is int and 0 <= value <= maximum


def _finite_nonnegative(value):
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def _valid_early_warning(value):
    if not isinstance(value, dict) or set(value) != {
            "modelVersion", "state", "observedAtUtc", "sampleCount", "score", "warning", "reason", "evidence"}:
        return False
    if (value["modelVersion"] != FLOW_MODEL_VERSION or value["state"] not in ("WARMING", "READY", "UNAVAILABLE")
            or not _count(value["sampleCount"], 64) or type(value["warning"]) is not bool
            or value["reason"] not in (None, "WARMUP", "INVALID_INPUT", "DISCONTINUITY", "INACTIVE")):
        return False
    stamp, score, evidence = value["observedAtUtc"], value["score"], value["evidence"]
    if stamp is not None:
        if not isinstance(stamp, str):
            return False
        try:
            _UTC_TIMESTAMP.validate_python(stamp)
        except ValueError:
            return False
    if value["state"] != "READY":
        return score is None and evidence is None and not value["warning"]
    if (stamp is None or value["reason"] is not None or not _finite_nonnegative(score) or score > 1
            or not isinstance(evidence, dict) or set(evidence) != {
                "currentErrorLpm", "projectedErrorLpm", "slopeLpmPerSecond", "limitLpm", "horizonSeconds"}):
        return False
    return (all(type(number) in (int, float) and -sys.float_info.max <= number <= sys.float_info.max
                for number in evidence.values())
            and evidence["limitLpm"] > 0 and evidence["horizonSeconds"] > 0)


def _valid_flow_forecast(value):
    if not isinstance(value, dict) or set(value) != {
        "schemaVersion", "modelVersion", "mode", "state", "observedAtUtc", "riskScore",
        "threshold", "evidence", "reason",
    }:
        return False
    stamp, threshold, score, evidence = (value[key] for key in ("observedAtUtc", "threshold", "riskScore", "evidence"))
    if (
        value["schemaVersion"] != FORECAST_SCHEMA_VERSION
        or value["modelVersion"] != FORECAST_MODEL_VERSION
        or value["mode"] != "SHADOW"
        or value["state"] not in ("WARMING", "READY", "UNAVAILABLE")
        or (threshold is not None and (not _finite_nonnegative(threshold) or threshold > 1))
        or not isinstance(evidence, list)
    ):
        return False
    if stamp is not None:
        if not isinstance(stamp, str):
            return False
        try:
            _UTC_TIMESTAMP.validate_python(stamp)
        except (ValueError, OverflowError):
            return False
    if value["state"] != "READY":
        return score is None and not evidence and value["reason"] is not None and _valid_reason(value["reason"])
    if (stamp is None or threshold is None or value["reason"] is not None
            or not _finite_nonnegative(score) or score > 1 or not 1 <= len(evidence) <= 3):
        return False

    seen = set()
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"featureId", "value", "unit", "contribution"}:
            return False
        feature = item["featureId"]
        if (not isinstance(feature, str) or feature in seen or feature not in FEATURE_UNITS
                or item["unit"] != FEATURE_UNITS[feature]
                or any(type(item[key]) not in (int, float) or not -sys.float_info.max <= item[key] <= sys.float_info.max
                       for key in ("value", "contribution"))):
            return False
        seen.add(feature)
    return True


def _forecast_matches_frame(forecast, connection, ingestion, observations):
    if forecast["state"] != "READY":
        return True
    if (connection["state"] != "CONNECTED" or connection["lastSequence"] is None
            or connection["lastReceivedAtUtc"] is None or ingestion["lastObservedAtUtc"] is None):
        return False
    observed = _UTC_TIMESTAMP.validate_python(forecast["observedAtUtc"])
    if observed != _UTC_TIMESTAMP.validate_python(ingestion["lastObservedAtUtc"]):
        return False
    received = _UTC_TIMESTAMP.validate_python(connection["lastReceivedAtUtc"])
    rows = [row for row in observations if row.signalKey in REQUIRED_SIGNAL_KEYS]
    if len(rows) != len(REQUIRED_SIGNAL_KEYS):
        return False
    first = rows[0]
    run_id = first.observationId.partition(":")[0]
    sequence = connection["lastSequence"]
    if first.modeId not in SUPPORTED_MODE_IDS or not _valid_uuid(run_id) or (ingestion["lastCommittedRunId"] is not None and (
        run_id != ingestion["lastCommittedRunId"] or sequence != ingestion["lastCommittedSequence"]
    )):
        return False
    return all(
        row.observedAtUtc == observed and row.receivedAtUtc == received and row.quality == "GOOD"
        and row.unit == SIGNAL_UNITS[row.signalKey]
        and row.modeId == first.modeId and row.deviceStateVersion == first.deviceStateVersion
        and row.observationId == f"{run_id}:{sequence}:{row.signalKey}"
        for row in rows
    )


def _valid_identifier(value):
    return value is None or (isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None)


def _valid_reason(value):
    return value is None or (isinstance(value, str) and _CODE.fullmatch(value) is not None)


class CollectionStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collectorMode: Literal["SHARED", "ISOLATED", "FIXTURE"]
    declaredOrigin: Literal["SYNTHETIC"]
    receiptProvenance: Literal["ACCEPTED", "RESTORED", "NONE"]
    lastReceivedAtUtc: UtcTimestamp | None
    receivedAgeMs: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] | None
    freshness: Literal["CURRENT", "STALE", "RESTORED", "NO_RECEIPT", "UNAVAILABLE"]
    validUntilUtc: UtcTimestamp | None
    lastCommittedAtUtc: UtcTimestamp | None
    pendingBatches: Annotated[int, Field(strict=True, ge=0, le=4095)] | None
    workerStatus: Literal["RUNNING", "RESTARTING", "FAILED", "UNAVAILABLE", "NOT_APPLICABLE"]
    workerReason: Literal["ARCHIVE_IDENTITY_MISMATCH", "WORKER_UNAVAILABLE"] | None

    @model_validator(mode="after")
    def coherent_current(self):
        if self.freshness == "CURRENT":
            if (self.receiptProvenance != "ACCEPTED" or self.lastReceivedAtUtc is None
                    or self.receivedAgeMs is None or self.validUntilUtc is None
                    or self.validUntilUtc <= self.lastReceivedAtUtc):
                raise ValueError("Invalid current receipt evidence.")
        elif self.pendingBatches is not None or self.validUntilUtc is not None:
            raise ValueError("Unexpected current receipt evidence.")
        return self


class WorkerFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection: dict
    ingestion: dict
    observations: Annotated[list[Observation], Field(max_length=8)]
    health: DeviceHealth
    diagnostics: dict
    signalReview: FlowReview
    warnings: Annotated[list[Warning], Field(max_length=32)]
    timelines: dict[str, WarningTimeline]
    loggingDegraded: Annotated[bool, Field(strict=True)]

    @model_validator(mode="after")
    def one_module(self):
        device = self.health.deviceId
        if (not isinstance(device, str) or _IDENTIFIER.fullmatch(device) is None
                or self.signalReview.deviceId != device
                or any(row.get("deviceId") != device for row in (self.connection, self.ingestion, self.diagnostics))
                or any(row.deviceId != device for row in [*self.observations, *self.warnings])
                or len({row.signalKey for row in self.observations}) != len(self.observations)
                or len({row.id for row in self.warnings}) != len(self.warnings)
                or len(self.timelines) > 32):
            raise ValueError("A worker summary must describe one module.")
        warning_ids = {row.id for row in self.warnings}
        for key, timeline in self.timelines.items():
            if (key != timeline.warningId or key not in warning_ids or len(timeline.events) > 32
                    or any(event.deviceId != device or event.warningId != key for event in timeline.events)):
                raise ValueError("Invalid module warning timeline.")
        if (set(self.connection) != {"deviceId", "state", "lastReceivedAtUtc", "lastSequence", "acceptedBatches",
                "rejectedBatches", "droppedBatches", "pollLatencyMs", "reasonCode"}
                or set(self.ingestion) - {"collectionStatus"} != {"deviceId", "equipmentId", "moduleId", "transport", "archiveEnabled",
                "signalCount", "acceptedSignalValues", "archiveCommitMs", "observedLagMs", "lastObservedAtUtc",
                "lastCommittedRunId", "lastCommittedSequence", "latestAvailableSequence", "pendingBatches"}
                or set(self.diagnostics) - {"earlyWarning", "flowForecast", "equipmentDiagnosis", "controlAdvisory"} != {"deviceId", "enabled", "modelVersion", "evaluation", "sampleCount",
                "flowErrorEwmaLpm", "issues"}):
            raise ValueError("Unexpected worker summary fields.")
        connection, ingestion, diagnostics = self.connection, self.ingestion, self.diagnostics
        if "collectionStatus" in ingestion:
            status = CollectionStatus.model_validate(ingestion["collectionStatus"])
            if status.pendingBatches != ingestion["pendingBatches"]:
                raise ValueError("Inconsistent worker backlog.")
        if (not isinstance(connection["state"], str) or connection["state"] not in
                {"CONNECTING", "CONNECTED", "STALE", "DISCONNECTED", "REJECTED"}
                or any(not _count(connection[key]) for key in ("acceptedBatches", "rejectedBatches", "droppedBatches"))
                or (connection["lastSequence"] is not None and not _count(connection["lastSequence"]))
                or (connection["lastReceivedAtUtc"] is not None and
                    (not isinstance(connection["lastReceivedAtUtc"], str) or
                     _UTC_TIMESTAMP.validate_python(connection["lastReceivedAtUtc"]) is None))
                or (connection["pollLatencyMs"] is not None and not _finite_nonnegative(connection["pollLatencyMs"]))
                or not _valid_reason(connection["reasonCode"])):
            raise ValueError("Invalid worker connection metadata.")
        run_id, committed_sequence = ingestion["lastCommittedRunId"], ingestion["lastCommittedSequence"]
        if (not isinstance(ingestion["transport"], str) or ingestion["transport"] not in {"snapshot", "replay"}
                or type(ingestion["archiveEnabled"]) is not bool
                or not _count(ingestion["signalCount"], 512)
                or not _count(ingestion["acceptedSignalValues"])
                or any(value is not None and not _finite_nonnegative(value) for value in
                       (ingestion["archiveCommitMs"], ingestion["observedLagMs"]))
                or (ingestion["lastObservedAtUtc"] is None) != (ingestion["observedLagMs"] is None)
                or (ingestion["lastObservedAtUtc"] is not None and
                    (not isinstance(ingestion["lastObservedAtUtc"], str) or
                     _UTC_TIMESTAMP.validate_python(ingestion["lastObservedAtUtc"]) is None))
                or not all(_valid_identifier(ingestion[key]) for key in ("equipmentId", "moduleId"))
                or (ingestion["equipmentId"] is None) != (ingestion["moduleId"] is None)
                or (run_id is None) != (committed_sequence is None)
                or (run_id is not None and (not isinstance(run_id, str) or not _valid_uuid(run_id)))
                or (committed_sequence is not None and not _count(committed_sequence))
                or (ingestion["latestAvailableSequence"] is not None and
                    not _count(ingestion["latestAvailableSequence"]))
                or (ingestion["pendingBatches"] is not None and not _count(ingestion["pendingBatches"]))):
            raise ValueError("Invalid worker ingestion metadata.")
        model_version = diagnostics["modelVersion"]
        if (type(diagnostics["enabled"]) is not bool
                or (model_version is not None and (not isinstance(model_version, str) or
                    not _IDENTIFIER.fullmatch(model_version)))
                or (diagnostics["enabled"] and model_version is None)
                or (not diagnostics["enabled"] and model_version is not None)
                or not isinstance(diagnostics["evaluation"], str)
                or diagnostics["evaluation"] not in {item.value for item in ObservationEvaluation}
                or not _count(diagnostics["sampleCount"], 60)
                or (diagnostics["flowErrorEwmaLpm"] is not None and
                    not _finite_nonnegative(diagnostics["flowErrorEwmaLpm"]))
                or not isinstance(diagnostics["issues"], list) or len(diagnostics["issues"]) > len(SIGNAL_UNITS)
                or any(not isinstance(issue, dict) or set(issue) != {"signalKey", "reasonCode", "message"}
                       or not isinstance(issue["signalKey"], str)
                       or issue["signalKey"] not in SIGNAL_UNITS
                       or not isinstance(issue["reasonCode"], str) or not _CODE.fullmatch(issue["reasonCode"])
                       or not isinstance(issue["message"], str) or not 1 <= len(issue["message"]) <= 512
                       or any(ord(char) < 32 or ord(char) == 127 for char in issue["message"])
                       for issue in diagnostics["issues"])):
            raise ValueError("Invalid worker diagnostics metadata.")
        if "earlyWarning" in diagnostics and not _valid_early_warning(diagnostics["earlyWarning"]):
            raise ValueError("Invalid flow early warning metadata.")
        if "flowForecast" in diagnostics:
            forecast = diagnostics["flowForecast"]
            if not _valid_flow_forecast(forecast) or not _forecast_matches_frame(forecast, connection, ingestion, self.observations):
                diagnostics.pop("flowForecast")
        if "equipmentDiagnosis" in diagnostics or "controlAdvisory" in diagnostics:
            validate_equipment_results(diagnostics, connection, ingestion, self.observations)
        return self


def _valid_uuid(value):
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def decode_frame(line: bytes, device_id: str) -> WorkerFrame:
    if len(line) > MAX_FRAME_BYTES or not line.endswith(b"\n"):
        raise ValueError("Worker summary exceeds its bounded line protocol.")
    frame = WorkerFrame.model_validate_json(line)
    if frame.health.deviceId != device_id:
        raise ValueError("Worker summary identity does not match its configured module.")
    return frame


def archive_identity_failure_frame(device_id: str) -> bytes:
    return json.dumps({"deviceId": device_id, "startupFailure": "ARCHIVE_IDENTITY_MISMATCH"},
                      separators=(",", ":")).encode() + b"\n"


@dataclass
class ModuleProcess:
    source: SourceConfig
    archive: Path
    process: subprocess.Popen | None = None
    summary: tuple[WorkerFrame, float] | None = None
    restart_count: int = 0
    state: str = "STARTING"
    failure_reason: str | None = None
    startup_identity_failure: bool = False
    publication_lock: object = field(default_factory=threading.Lock, repr=False, compare=False)


class ProcessCollector:
    def __init__(self, sources, archive_directory, *, evaluate=False, log_path=None,
                 worker_timeout=10.0, startup_timeout=None, restart_limit=3, restart_delay=2.0):
        _unique_sources(sources)
        startup_timeout = worker_timeout if startup_timeout is None else startup_timeout
        if (not _finite_nonnegative(worker_timeout) or not .05 <= worker_timeout <= 300
                or not _finite_nonnegative(startup_timeout) or not .05 <= startup_timeout <= 300
                or not _count(restart_limit, 10)
                or not _finite_nonnegative(restart_delay) or not .01 <= restart_delay <= 60):
            raise ValueError("Invalid bounded worker recovery policy.")
        self.sources = tuple(sources)
        self.archive_directory = Path(archive_directory)
        self.archive_paths = {source.deviceId: self.archive_directory /
            f"module-{source.deviceId}-{hashlib.sha256(source.deviceId.encode()).hexdigest()[:12]}.sqlite3"
            for source in self.sources}
        self._workers = [ModuleProcess(source, self.archive_paths[source.deviceId]) for source in self.sources]
        self._evaluate, self._log_path = evaluate, log_path
        self._executor = None
        self._writer_executor = None
        self._tasks = []
        self._stopping = False
        self._stop_event = None
        self._worker_timeout, self._restart_limit, self._restart_delay = worker_timeout, restart_limit, restart_delay
        self._startup_timeout = startup_timeout
        self._readers = set()
        self._writers = set()

    @property
    def logging_degraded(self):
        return any(worker.summary is not None and worker.summary[0].loggingDegraded for worker in self._workers)

    async def start(self):
        if self._executor is not None or self._writer_executor is not None:
            raise RuntimeError("Module collector already started.")
        if (any(worker.process is not None and worker.process.poll() is None for worker in self._workers)
                or any(not reader.done() for reader in self._readers)
                or any(not writer.done() for writer in self._writers)):
            raise RuntimeError("An owned worker or reader has not been reaped.")
        for source in self.sources:
            token = os.environ.get(source.tokenEnvironment, "")
            if len(token) < 32 or not all(33 <= ord(character) <= 126 for character in token):
                raise ValueError("Configure a private emulator token of at least 32 characters.")
        self.archive_directory.mkdir(parents=True, exist_ok=True)
        self._stopping = False
        self._stop_event = asyncio.Event()
        self._readers.clear()
        self._writers.clear()
        for worker in self._workers:
            worker.restart_count = 0
            worker.failure_reason = None
            worker.state = "STARTING"
        self._executor = ThreadPoolExecutor(max_workers=len(self.sources), thread_name_prefix="aegis-module")
        # Long-lived readers cannot consume the slots needed for another module's startup write.
        self._writer_executor = ThreadPoolExecutor(max_workers=len(self.sources), thread_name_prefix="aegis-config")
        self._tasks = [asyncio.create_task(self._monitor(worker)) for worker in self._workers]

    def _launch(self, worker, stderr):
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        # The base interpreter avoids Windows venv redirector children; explicitly retain its packages.
        paths = [str(Path(__file__).resolve().parents[1]), *[path for path in sys.path if path]]
        environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
        process = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-m", "aegis.module_worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        worker.process = process
        return process

    def _write_config(self, worker, process):
        config = {"source": worker.source.model_dump(mode="json"), "archivePath": str(worker.archive.resolve()),
                  "evaluate": self._evaluate,
                  "logPath": str(worker.archive.with_suffix(".events.jsonl").resolve()) if self._log_path is not None else None}
        line = json.dumps(config, separators=(",", ":")).encode() + b"\n"
        if len(line) > MAX_FRAME_BYTES:
            raise ValueError("Module configuration exceeds its bounded line protocol.")
        process.stdin.write(line)
        process.stdin.flush()

    def _read(self, worker, process):
        while True:
            line = process.stdout.readline(MAX_FRAME_BYTES + 1)
            if not line:
                return
            if self._stopping:
                continue
            if line == archive_identity_failure_frame(worker.source.deviceId):
                with worker.publication_lock:
                    if worker.process is process and worker.state == "STARTING":
                        worker.startup_identity_failure = True
                continue
            frame = decode_frame(line, worker.source.deviceId)
            with worker.publication_lock:
                if worker.process is not process or worker.state not in {"STARTING", "RUNNING"}:
                    return
                # Publish receipt and frame together; API readers capture one immutable reference.
                worker.summary = (frame, time.monotonic())
                worker.state = "RUNNING"
                worker.failure_reason = None
                worker.startup_identity_failure = False

    @staticmethod
    def _finish(process):
        if process.stdin is not None and not process.stdin.closed:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait(timeout=5)

    async def _watch(self, worker, process, reader, started):
        while not self._stopping:
            done, _ = await asyncio.wait({reader}, timeout=min(.1, self._worker_timeout, self._startup_timeout))
            if done:
                await reader
                return
            with worker.publication_lock:
                # STARTING may still retain the previous process's last frame for history.
                summary = worker.summary if worker.process is process and worker.state == "RUNNING" else None
            now = time.monotonic()
            if summary is None:
                if now - started > self._startup_timeout:
                    raise TimeoutError("WORKER_STARTUP_TIMEOUT")
            elif now - summary[1] > self._worker_timeout:
                raise TimeoutError("WORKER_SUMMARY_TIMEOUT")

    async def _wait_configuration(self, writer, started):
        while not self._stopping:
            done, _ = await asyncio.wait({writer}, timeout=min(.1, self._startup_timeout))
            if self._stopping:
                return False
            # No frame or partial write renews this fixed startup deadline.
            if time.monotonic() - started > self._startup_timeout:
                raise TimeoutError("WORKER_CONFIG_TIMEOUT")
            if done:
                await writer
                return True
        return False

    @staticmethod
    def _kill(process):
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        process.wait(timeout=5)

    async def _reap(self, process, reader, writer=None):
        if process is None:
            return True
        try:
            configured = (writer is None or (writer.done() and not writer.cancelled()
                                             and writer.exception() is None))
            if not configured:
                # close() may wait on the writer's buffered lock or flush its residual bytes.
                # Kill/wait first to release the pipe, then join the actual uncancelled writer.
                await asyncio.to_thread(self._kill, process)
            if writer is not None:
                done, _ = await asyncio.wait({writer}, timeout=2)
                if not done or writer.cancelled():
                    return False
                writer.exception()
            await asyncio.to_thread(self._finish, process)
            if reader is not None:
                # A timeout must not cancel the future and disguise a still-blocked read thread.
                done, _ = await asyncio.wait({reader}, timeout=2)
                if not done or reader.cancelled():
                    return False
                reader.exception()  # Any protocol/read failure was handled by the monitor.
            if process.stdout is not None:
                process.stdout.close()
            return process.poll() is not None
        except (OSError, subprocess.TimeoutExpired):
            return False

    async def _monitor(self, worker):
        while not self._stopping:
            worker.state = "STARTING"
            worker.failure_reason = None
            process = None
            reader = None
            writer = None
            configured = False
            stderr = None
            try:
                stderr = worker.archive.with_suffix(".stderr.log").open("ab")
                process = self._launch(worker, stderr)
                started = time.monotonic()  # Popen's own OS call is outside this I/O deadline.
                loop = asyncio.get_running_loop()
                writer = loop.run_in_executor(self._writer_executor, self._write_config, worker, process)
                self._writers.add(writer)
                writer.add_done_callback(self._writers.discard)
                configured = await self._wait_configuration(writer, started)
                if configured:
                    reader = loop.run_in_executor(self._executor, self._read, worker, process)
                    self._readers.add(reader)
                    reader.add_done_callback(self._readers.discard)
                    await self._watch(worker, process, reader, started)
                    worker.failure_reason = "WORKER_EXITED"
            except TimeoutError as error:
                if configured and error.args == ("WORKER_STARTUP_TIMEOUT",):
                    worker.failure_reason = "WORKER_STARTUP_TIMEOUT"
                else:
                    worker.failure_reason = "WORKER_SUMMARY_TIMEOUT" if configured else "WORKER_CONFIG_TIMEOUT"
            except Exception as error:
                worker.failure_reason = "WORKER_PROTOCOL_FAILED" if isinstance(error, ValueError) else "WORKER_FAILED"
                if stderr is not None:
                    try:
                        stderr.write(f"Module worker lifecycle failed: {type(error).__name__}\n".encode())
                        stderr.flush()
                    except OSError:
                        pass
            finally:
                with worker.publication_lock:
                    worker.state = "STOPPED" if self._stopping else "RESTARTING"
                reaped = await self._reap(process or worker.process, reader, writer)
                if stderr is not None:
                    try:
                        stderr.close()
                    except OSError:
                        worker.failure_reason = "WORKER_LOG_UNAVAILABLE"
            if not reaped:
                worker.state = "FAILED"
                worker.failure_reason = "WORKER_CLEANUP_FAILED"
                return
            if not self._stopping:
                if worker.restart_count >= self._restart_limit:
                    worker.state = "FAILED"
                    worker.failure_reason = "WORKER_RECOVERY_EXHAUSTED"
                    return
                worker.restart_count += 1
                try:
                    await asyncio.wait_for(self._stop_event.wait(), self._restart_delay)
                except TimeoutError:
                    pass

    async def stop(self):
        if self._executor is None and self._writer_executor is None:
            return
        self._stopping = True
        self._stop_event.set()
        # Each monitor owns its child's teardown; do not race two _finish calls on its pipes.
        await asyncio.gather(*self._tasks, return_exceptions=True)
        pending_readers = any(not reader.done() for reader in self._readers)
        pending_writers = any(not writer.done() for writer in self._writers)
        for executor, pending in ((self._executor, pending_readers), (self._writer_executor, pending_writers)):
            if executor is not None:
                await asyncio.to_thread(executor.shutdown, wait=not pending)
        self._executor = None
        self._writer_executor = None
        self._tasks.clear()
        if (pending_readers or pending_writers or any(worker.process is not None and worker.process.poll() is None
                                   for worker in self._workers)
                or any(worker.failure_reason == "WORKER_CLEANUP_FAILED" for worker in self._workers)):
            raise RuntimeError("An owned worker or reader could not be reaped; automatic recovery is blocked.")

    def _available(self, worker, summary):
        return (summary is not None and worker.state == "RUNNING" and worker.process is not None
                and worker.process.poll() is None and time.monotonic() - summary[1] <= SUMMARY_STALE_SECONDS)

    def _current(self, worker, summary):
        if not self._available(worker, summary) or summary[0].connection["state"] != "CONNECTED":
            return False
        lag = self._observed_lag_ms(summary)
        return lag is not None and lag <= SUMMARY_STALE_SECONDS * 1000

    @staticmethod
    def _observed_lag_ms(summary):
        frame = summary[0]
        observed = [row.observedAtUtc for row in frame.observations]
        if frame.ingestion["lastObservedAtUtc"] is not None:
            observed.append(_UTC_TIMESTAMP.validate_python(frame.ingestion["lastObservedAtUtc"]))
        return max(0, (datetime.now(timezone.utc) - min(observed)).total_seconds() * 1000) if observed else None

    def _worker(self, device_id):
        for worker in self._workers:
            if worker.source.deviceId == device_id:
                return worker
        raise KeyError(device_id)

    def connections(self):
        rows = []
        for worker in self._workers:
            summary = worker.summary
            row = dict(summary[0].connection) if summary is not None else {
                "deviceId": worker.source.deviceId, "state": "CONNECTING", "lastReceivedAtUtc": None,
                "lastSequence": None, "acceptedBatches": 0, "rejectedBatches": 0,
                "droppedBatches": 0, "pollLatencyMs": None, "reasonCode": None}
            if not self._available(worker, summary):
                row.update(state="DISCONNECTED", reasonCode=worker.failure_reason or "WORKER_UNAVAILABLE")
            elif row["state"] == "CONNECTED" and not self._current(worker, summary):
                row.update(state="STALE", reasonCode="NO_NEW_DATA")
            rows.append(row)
        return rows

    def ingestion(self):
        rows = []
        for worker in self._workers:
            source = worker.source
            with worker.publication_lock:
                summary = worker.summary
                available = self._available(worker, summary)
                current = self._current(worker, summary) if available else False
                worker_state = worker.state
                restart_count = worker.restart_count
                identity_failure = worker.startup_identity_failure
                process = worker.process
                worker_pid = process.pid if process is not None and process.poll() is None else None
            row = dict(summary[0].ingestion) if summary is not None else {
                "deviceId": source.deviceId, "equipmentId": source.equipmentId, "moduleId": source.moduleId,
                "transport": source.transport, "archiveEnabled": source.transport == "replay", "signalCount": 0,
                "acceptedSignalValues": 0, "archiveCommitMs": None, "observedLagMs": None,
                "lastObservedAtUtc": None,
                "lastCommittedRunId": None, "lastCommittedSequence": None,
                "latestAvailableSequence": None, "pendingBatches": None}
            if summary is not None and row["observedLagMs"] is not None:
                row["observedLagMs"] = round(self._observed_lag_ms(summary), 3)
            status = dict(row["collectionStatus"]) if "collectionStatus" in row else {
                "declaredOrigin": "SYNTHETIC", "receiptProvenance": "NONE", "lastReceivedAtUtc": None,
                "lastCommittedAtUtc": None, "receivedAgeMs": None, "validUntilUtc": None,
                "freshness": "UNAVAILABLE", "pendingBatches": None}
            status.update(collectorMode="ISOLATED",
                workerStatus=worker_state if worker_state in {"RESTARTING", "FAILED"} else
                    "RUNNING" if available else "UNAVAILABLE",
                workerReason=None if available else
                    "ARCHIVE_IDENTITY_MISMATCH" if identity_failure else "WORKER_UNAVAILABLE")
            if not available:
                status.update(freshness="UNAVAILABLE", validUntilUtc=None, receivedAgeMs=None, pendingBatches=None)
            elif status["freshness"] == "CURRENT":
                elapsed = time.monotonic() - summary[1]
                now = datetime.now(timezone.utc)
                deadline = min(_UTC_TIMESTAMP.validate_python(status["validUntilUtc"]),
                               now + timedelta(seconds=max(0, SUMMARY_STALE_SECONDS - elapsed)))
                status["receivedAgeMs"] += int(max(0, elapsed) * 1000)
                if not current or not _UTC_TIMESTAMP.validate_python(status["lastReceivedAtUtc"]) <= now < deadline:
                    status.update(freshness="STALE", validUntilUtc=None, pendingBatches=None)
                else:
                    status["validUntilUtc"] = deadline.isoformat()
            row.update(collectionStatus=status, pendingBatches=status["pendingBatches"])
            row.update(workerPid=worker_pid, restartCount=restart_count,
                workerState=worker_state if worker_state == "FAILED" or available else "UNAVAILABLE")
            rows.append(row)
        return rows

    def observations(self, device_id):
        worker = self._worker(device_id)
        summary = worker.summary
        rows = summary[0].observations if summary is not None else []
        current = self._current(worker, summary)
        return [row.model_copy(update={"quality": ObservationQuality.STALE}) if not current and row.quality == "GOOD"
                else row.model_copy() for row in rows]

    def device_health(self, device_id):
        worker = self._worker(device_id)
        summary = worker.summary
        result = summary[0].health.model_copy(deep=True) if summary is not None else DeviceHealth(
            schemaVersion=VERSION, deviceId=device_id, modelLifecycle="NO_MODEL",
            observationEvaluation="UNAVAILABLE", modelVersion=None, windowEndUtc=datetime.now(timezone.utc),
            evidenceSignalKeys=[], dataQuality="MISSING", normalReferencePercentile=None)
        if not self._current(worker, summary):
            result = result.model_copy(update={"observationEvaluation": ObservationEvaluation.UNAVAILABLE, "evidenceSignalKeys": [],
                "dataQuality": ObservationQuality.STALE if summary is not None and summary[0].observations else ObservationQuality.MISSING,
                "normalReferencePercentile": None})
        return result

    def diagnostics(self, device_id):
        worker = self._worker(device_id)
        summary = worker.summary
        result = dict(summary[0].diagnostics) if summary is not None else {
            "deviceId": device_id, "enabled": False,
            "modelVersion": None, "evaluation": "UNAVAILABLE", "sampleCount": 0,
            "flowErrorEwmaLpm": None, "issues": []}
        current = self._current(worker, summary)
        if not current:
            result.update(evaluation="UNAVAILABLE", flowErrorEwmaLpm=None)
        if (warning := result.get("earlyWarning")) is not None:
            stamp = warning["observedAtUtc"]
            fresh = stamp is None or -1 <= (
                datetime.now(UTC) - _UTC_TIMESTAMP.validate_python(stamp)
            ).total_seconds() <= SUMMARY_STALE_SECONDS
            if not current or not fresh:
                result["earlyWarning"] = inactive_early_warning(warning)
        if (forecast := result.get("flowForecast")) is not None:
            stamp = forecast["observedAtUtc"]
            fresh = stamp is None or -1 <= (
                datetime.now(UTC) - _UTC_TIMESTAMP.validate_python(stamp)
            ).total_seconds() <= FORECAST_STALE_SECONDS
            result["flowForecast"] = deepcopy(forecast if current and fresh else inactive_forecast(forecast))
        if (diagnosis := result.get("equipmentDiagnosis")) is not None:
            if not current or not equipment_result_current(diagnosis, datetime.now(UTC)):
                result.pop("equipmentDiagnosis")
                result.pop("controlAdvisory", None)
            else:
                result["equipmentDiagnosis"] = deepcopy(diagnosis)
                if "controlAdvisory" in result:
                    result["controlAdvisory"] = deepcopy(result["controlAdvisory"])
        return result

    def warnings(self):
        return [warning.model_copy(deep=True) for worker in self._workers if (summary := worker.summary) is not None
                for warning in summary[0].warnings]

    def signal_review(self, device_id):
        worker = self._worker(device_id)
        summary = worker.summary
        if summary is None:
            return FlowReview(deviceId=device_id, state="UNAVAILABLE").model_dump(mode="json")
        result = summary[0].signalReview.model_dump(mode="json")
        if result["state"] == "DISABLED" or self._current(worker, summary):
            return result
        return unavailable_review(result)

    def timeline(self, warning_id):
        for worker in self._workers:
            summary = worker.summary
            if summary is not None and warning_id in summary[0].timelines:
                return summary[0].timelines[warning_id].model_copy(deep=True)
        return None
