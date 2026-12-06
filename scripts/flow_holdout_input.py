"""Admission for an approved, immutable offline flow-holdout export."""

import json
import re
from collections.abc import Iterator
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, BinaryIO
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from aegis.collector import SIGNAL_UNITS, RawSignal
from aegis.contracts import VERSION, ModeId, Observation, UtcTimestamp
from aegis.flow_risk_model import MAX_MODEL_BYTES, MODEL_VERSION, FlowRiskModel
from aegis.raw_history import (
    IDENTIFIER,
    MAX_PAYLOAD_BYTES,
    _constant,
    _object,
    _timestamp,
)

from .replay_flow_early_warning import ArchiveBatch, Labels, RunKey, parse_labels

APPROVAL_SCHEMA = "flow-holdout-approval-1"
FRAMES_SCHEMA = "flow-holdout-frames-1"
REFERENCES = ("exportRef", "approvalRef", "approvedBy", "labelRef", "labelledBy")
TIME_FIELDS = ("approvedAtUtc", "labelsLockedAtUtc")
DIGEST_FIELDS = (
    "framesSha256",
    "labelsSha256",
    "modelSha256",
    "validationReportSha256",
)
MAX_METADATA_BYTES = 16 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024


class FrameRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    deviceId: Annotated[str, Field(strict=True)]
    runId: UUID
    sequence: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
    observedAtUtc: UtcTimestamp
    receivedAtUtc: UtcTimestamp
    modeId: ModeId
    deviceStateVersion: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
    signals: Annotated[list[RawSignal], Field(max_length=512)]


def _decode(payload: bytes) -> dict:
    value = json.loads(
        payload.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_constant
    )
    if not isinstance(value, dict):
        raise TypeError("Expected a JSON object.")
    return value


def _read(path: Path, maximum: int) -> bytes:
    if not path.is_file():
        raise ValueError(f"Expected a regular input file: {path.name}")
    with path.open("rb") as file:
        payload = file.read(maximum + 1)
    if len(payload) > maximum:
        raise ValueError(f"Input exceeds its size limit: {path.name}")
    return payload


def _check_digest(digest: str, expected: str, name: str) -> None:
    if digest != expected:
        raise ValueError(f"{name} SHA-256 does not match the approved bytes.")


def _approved_bytes(
    path: Path, expected: str, maximum: int = MAX_METADATA_BYTES
) -> bytes:
    payload = _read(path, maximum)
    _check_digest(sha256(payload).hexdigest(), expected, path.name)
    return payload


def read_approval(path: Path, *, rehearsal: bool) -> dict:
    approval = _decode(_read(path, 16 * 1024))
    expected_fields = {
        "schemaVersion",
        "sourceKind",
        *REFERENCES,
        *TIME_FIELDS,
        *DIGEST_FIELDS,
    }
    if (
        approval.keys() != expected_fields
        or approval["schemaVersion"] != APPROVAL_SCHEMA
    ):
        raise ValueError("Expected a complete flow-holdout-approval-1 manifest.")
    if approval["sourceKind"] != ("SIMULATOR" if rehearsal else "FIELD"):
        raise ValueError(
            "The approval sourceKind must match FIELD evaluation or --rehearsal."
        )
    for field in REFERENCES:
        value = approval[field]
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 256
            or not value.isprintable()
        ):
            raise ValueError(f"Approval field {field} must contain a short reference.")
    for field in DIGEST_FIELDS:
        value = approval[field]
        if not isinstance(value, str) or re.fullmatch("[a-f0-9]{64}", value) is None:
            raise ValueError(
                f"Approval field {field} must contain a lowercase SHA-256."
            )
    if _timestamp(approval["labelsLockedAtUtc"]) > _timestamp(
        approval["approvedAtUtc"]
    ):
        raise ValueError("Labels must be locked by the approval time.")
    return approval


def _identity(device: object, run: object) -> RunKey:
    if (
        not isinstance(device, str)
        or not IDENTIFIER.fullmatch(device)
        or not isinstance(run, str)
        or len(run) != 36
        or str(UUID(run)) != run
    ):
        raise ValueError("Expected a device ID and canonical run UUID.")
    return device, run


def read_inputs(
    approval: dict, paths: tuple[Path, Path, Path]
) -> tuple[FlowRiskModel, dict[RunKey, Labels]]:
    labels_path, model_path, validation_path = paths
    raw = _decode(_approved_bytes(labels_path, approval["labelsSha256"]))
    if raw.get("schemaVersion") != "flow-early-warning-labels-2":
        raise ValueError(
            "Approval requires explicit v2 independent event and normal labels."
        )
    if any(
        field in raw and raw[field] != approval[field]
        for field in ("sourceKind", "exportRef")
    ):
        raise ValueError("Label provenance does not match the approved export.")
    labels = parse_labels(raw)
    lock = _timestamp(approval["labelsLockedAtUtc"])
    for key, configured in labels.items():
        _identity(*key)
        if configured.end > lock or any(
            event.action_at is None for event in configured.episodes
        ):
            raise ValueError(
                "Label exposure must precede its lock and each event must have an independent action time."
            )
    if (
        not labels
        or not any(label.episodes for label in labels.values())
        or not any(label.normal_intervals for label in labels.values())
    ):
        raise ValueError(
            "The holdout needs both independent events and confirmed normal intervals."
        )

    model = FlowRiskModel.from_json(
        _approved_bytes(model_path, approval["modelSha256"], MAX_MODEL_BYTES)
    )
    validation = _decode(
        _approved_bytes(validation_path, approval["validationReportSha256"])
    )
    selection = validation.get("thresholdSelection")
    if (
        validation.get("schemaVersion") != "flow-risk-validation-1"
        or validation.get("modelVersion") != MODEL_VERSION
        or validation.get("modelSha256") != approval["modelSha256"]
        or validation.get("trainingFingerprint") != model.training_fingerprint
        or not isinstance(selection, dict)
        or selection.get("split") != "validation"
        or type(selection.get("threshold")) not in (int, float)
        or selection["threshold"] != model.threshold
    ):
        raise ValueError(
            "The approved validation report does not match the model and threshold."
        )
    prior_ids = []
    for name in ("train", "validation", "holdout"):
        partition = validation["splits"][name]["runs"]
        if not isinstance(partition, list) or not partition:
            raise ValueError(
                "The model validation report must identify its prior runs."
            )
        prior_ids.extend(
            _identity(item["deviceId"], item["runId"])[1] for item in partition
        )
    if approval["sourceKind"] == "FIELD" and {run for _, run in labels}.intersection(
        prior_ids
    ):
        raise ValueError("A field holdout cannot reuse a run from model development.")
    return model, labels


def _frame(payload: bytes) -> ArchiveBatch:
    raw = _decode(payload)
    device, run = _identity(raw.get("deviceId"), raw.get("runId"))
    record = FrameRecord.model_validate(raw)
    if record.receivedAtUtc < record.observedAtUtc:
        raise ValueError("Receipt time precedes observation time.")
    if len({item.signalKey for item in record.signals}) != len(record.signals):
        raise ValueError("Duplicate signal key in a frame.")

    observations = []
    for signal in record.signals:
        if signal.signalKey not in SIGNAL_UNITS:
            continue
        if signal.unit != SIGNAL_UNITS[signal.signalKey]:
            raise ValueError("Unexpected flow signal unit in an export frame.")
        observations.append(
            Observation(
                schemaVersion=VERSION,
                observationId=f"{run}:{record.sequence}:{signal.signalKey}",
                deviceId=device,
                observedAtUtc=record.observedAtUtc,
                receivedAtUtc=record.receivedAtUtc,
                modeId=record.modeId,
                deviceStateVersion=record.deviceStateVersion,
                **signal.model_dump(),
            )
        )
    return ArchiveBatch(
        device,
        run,
        record.sequence,
        record.observedAtUtc,
        record.receivedAtUtc,
        tuple(observations),
    )


def _verified_lines(file: BinaryIO, approval: dict) -> Iterator[bytes]:
    digest = sha256()
    while chunk := file.read(CHUNK_BYTES):
        digest.update(chunk)
    _check_digest(digest.hexdigest(), approval["framesSha256"], "Frames")
    file.seek(0)
    replay_digest = sha256()
    while payload := file.readline(MAX_PAYLOAD_BYTES + 1):
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise ValueError("An export line exceeds the size limit.")
        replay_digest.update(payload)
        yield payload
    _check_digest(replay_digest.hexdigest(), approval["framesSha256"], "Frames replay")


def frames(path: Path, approval: dict, lock: datetime) -> Iterator[ArchiveBatch]:
    if not path.is_file():
        raise ValueError("Expected a regular frames export file.")
    with path.open("rb") as file:
        lines = _verified_lines(file, approval)
        header_line = next(lines, b"")
        try:
            header = _decode(header_line)
        except (ValueError, TypeError) as error:
            raise ValueError("Expected a frames export header.") from error
        if header != {
            "schemaVersion": FRAMES_SCHEMA,
            "sourceKind": approval["sourceKind"],
            "exportRef": approval["exportRef"],
        }:
            raise ValueError("Frames provenance does not match the approved export.")
        for line, payload in enumerate(lines, 2):
            try:
                record = _frame(payload)
                if record.received_at > lock:
                    raise ValueError("Frame is after label lock.")
            except (ValueError, TypeError, OverflowError):
                raise ValueError(f"Invalid export frame at line {line}.") from None
            yield record
