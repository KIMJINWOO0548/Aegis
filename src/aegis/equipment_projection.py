"""Validate optional equipment results against the accepted worker observations."""

import re
import sys
from datetime import timedelta
from uuid import UUID

from pydantic import TypeAdapter

from aegis.contracts import ModeId, UtcTimestamp
from aegis.equipment_advisory import INSPECTIONS
from aegis.equipment_diagnosis import (
    FEATURE_SCHEMA_VERSION,
    FEATURE_UNITS,
    MODEL_VERSION,
    SCHEMA_VERSION,
    VALID_FOR,
)

_STAMP = TypeAdapter(UtcTimestamp)
_IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_SEQUENCE = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_FRAME_FIELDS = {
    "deviceId",
    "runId",
    "sequence",
    "deviceStateVersion",
    "modeId",
    "observedAtUtc",
}
_DIAGNOSIS_FIELDS = {
    "schemaVersion",
    "diagnosisId",
    "modelVersion",
    "featureSchemaVersion",
    "frameRef",
    "state",
    "faultClass",
    "faultConfidence",
    "evidence",
    "reason",
    "validUntilUtc",
}
_ADVISORY_FIELDS = {
    "schemaVersion",
    "mode",
    "policyVersion",
    "proposalId",
    "diagnosisRef",
    "frameRef",
    "state",
    "action",
    "expectedEffect",
    "evidence",
    "reason",
    "validUntilUtc",
}
_FAULTS = (
    "VALVE_TRACKING_FAULT",
    "SUPPLY_PRESSURE_FAULT",
    "SENSOR_FAULT",
    "DOWNSTREAM_LOAD_CHANGE",
    "NORMAL_SETPOINT_TRANSIENT",
    "NORMAL_STEADY",
    "UNRESOLVED",
)
_REASONS = (
    "WARMUP",
    "DISCONTINUITY",
    "INACTIVE",
    "INVALID_FRAME",
    "MISSING_INPUT",
    "SIGNAL_QUALITY",
    "UNAPPROVED_SETPOINT",
    "INSUFFICIENT_EXCITATION",
    "AMBIGUOUS",
)


def _identity(value):
    return isinstance(value, str) and _IDENTITY.fullmatch(value) is not None


def _utc(value):
    if (
        not isinstance(value, str)
        or len(value) > 64
        or not value.endswith(("Z", "+00:00", "-00:00"))
    ):
        raise ValueError("Invalid equipment result timestamp.")
    return _STAMP.validate_python(value)


def _matching_observation_time(frame, connection, ingestion, observations):
    if not isinstance(frame, dict) or frame.keys() != _FRAME_FIELDS:
        return None
    sequence, run, version = (
        frame["sequence"],
        frame["runId"],
        frame["deviceStateVersion"],
    )
    mode = frame["modeId"]
    if (
        frame["deviceId"] != connection["deviceId"]
        or not isinstance(run, str)
        or len(run) != 36
        or str(UUID(run)) != run
        or not isinstance(sequence, str)
        or _SEQUENCE.fullmatch(sequence) is None
        or type(version) is not int
        or not 0 <= version <= 2**31 - 1
        or mode not in tuple(ModeId)
        or connection["state"] != "CONNECTED"
        or connection["lastSequence"] != int(sequence)
        or connection["lastReceivedAtUtc"] is None
        or ingestion["lastObservedAtUtc"] is None
        or not observations
    ):
        return None
    if ingestion["lastCommittedRunId"] is not None and (
        ingestion["lastCommittedRunId"] != run
        or ingestion["lastCommittedSequence"] != int(sequence)
    ):
        return None
    at = _utc(frame["observedAtUtc"])
    received = _STAMP.validate_python(connection["lastReceivedAtUtc"])
    if received < at or _STAMP.validate_python(ingestion["lastObservedAtUtc"]) != at:
        return None
    # Sensor quality can be the evidence that produced this result.
    return (
        at
        if all(
            row.observationId == f"{run}:{sequence}:{row.signalKey}"
            and row.observedAtUtc == at
            and row.receivedAtUtc == received
            and row.deviceStateVersion == version
            and row.modeId == mode
            for row in observations
        )
        else None
    )


def _valid_evidence(evidence):
    if not 1 <= len(evidence) <= 4:
        return False
    seen = set()
    for item in evidence:
        if not isinstance(item, dict) or item.keys() != {"featureId", "value", "unit"}:
            return False
        feature, value = item["featureId"], item["value"]
        if (
            not isinstance(feature, str)
            or feature not in FEATURE_UNITS
            or feature in seen
            or item["unit"] != FEATURE_UNITS[feature]
            or type(value) not in (int, float)
            or not -sys.float_info.max <= value <= sys.float_info.max
        ):
            return False
        seen.add(feature)
    return True


def _valid_diagnosis(diagnosis, connection, ingestion, observations):
    if (
        not isinstance(diagnosis, dict)
        or diagnosis.keys() != _DIAGNOSIS_FIELDS
        or diagnosis["schemaVersion"] != SCHEMA_VERSION
        or diagnosis["modelVersion"] != MODEL_VERSION
        or diagnosis["featureSchemaVersion"] != FEATURE_SCHEMA_VERSION
        or not _identity(diagnosis["diagnosisId"])
        or diagnosis["faultConfidence"] is not None
        or diagnosis["reason"] not in (*_REASONS, None)
        or not isinstance(diagnosis["evidence"], list)
    ):
        return False
    state, frame = diagnosis["state"], diagnosis["frameRef"]
    try:
        at = _matching_observation_time(frame, connection, ingestion, observations)
        if at is None:
            return False
        if state == "READY":
            return (
                frame["modeId"] == "PRODUCTION"
                and diagnosis["faultClass"] in _FAULTS
                and _valid_evidence(diagnosis["evidence"])
                and timedelta(0) < _utc(diagnosis["validUntilUtc"]) - at <= VALID_FOR
            )
        return (
            state in ("WARMING", "UNAVAILABLE")
            and diagnosis["faultClass"] is None
            and not diagnosis["evidence"]
            and diagnosis["reason"] is not None
            and diagnosis["validUntilUtc"] is None
        )
    except (ValueError, OverflowError):
        return False


def _valid_advisory(advisory, diagnosis):
    if (
        diagnosis["state"] != "READY"
        or not isinstance(advisory, dict)
        or advisory.keys() != _ADVISORY_FIELDS
        or advisory["schemaVersion"] != "control-advisory-1"
        or advisory["mode"] != "SHADOW"
        or advisory["policyVersion"] != "equipment-guardrails-v1"
        or advisory["diagnosisRef"] != diagnosis["diagnosisId"]
        or advisory["frameRef"] != diagnosis["frameRef"]
        or advisory["validUntilUtc"] != diagnosis["validUntilUtc"]
        or advisory["expectedEffect"] is not None
        or advisory["evidence"] != []
    ):
        return False
    fault = diagnosis["faultClass"]
    inspection = INSPECTIONS.get(fault)
    state, reason = advisory["state"], advisory["reason"]
    if inspection is not None:
        kind, procedure = inspection
        return (
            state == "EVALUATION_ONLY"
            and reason == "REVIEW_ONLY"
            and _identity(advisory["proposalId"])
            and advisory["action"] == {"kind": kind, "procedureId": procedure}
        )
    if advisory["proposalId"] is not None or advisory["action"] is not None:
        return False
    if fault in ("NORMAL_STEADY", "NORMAL_SETPOINT_TRANSIENT"):
        return state == "NO_ACTION" and reason == "NORMAL_OPERATION"
    return (
        fault == "UNRESOLVED"
        and state == "BLOCKED"
        and reason == "INSUFFICIENT_EVIDENCE"
    )


def validate_equipment_results(diagnostics, connection, ingestion, observations):
    diagnosis = diagnostics.get("equipmentDiagnosis")
    if not _valid_diagnosis(diagnosis, connection, ingestion, observations):
        diagnostics.pop("equipmentDiagnosis", None)
        diagnostics.pop("controlAdvisory", None)
    elif not _valid_advisory(diagnostics.get("controlAdvisory"), diagnosis):
        diagnostics.pop("controlAdvisory", None)


def equipment_result_current(diagnosis, now):
    at = _utc(diagnosis["frameRef"]["observedAtUtc"])
    return -timedelta(seconds=1) <= now - at < VALID_FOR and (
        diagnosis["state"] != "READY" or now < _utc(diagnosis["validUntilUtc"])
    )
