"""Bounded, causal diagnostic hypotheses for the development flow profile."""

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from uuid import UUID

from .contracts import ModeId, Observation, iso_timestamp

SCHEMA_VERSION = "equipment-diagnosis-1"
MODEL_VERSION = "equipment-rca-rules-v1"
FEATURE_SCHEMA_VERSION = "equipment-rca-features-1"
WINDOW = timedelta(seconds=3)
VALID_FOR = timedelta(seconds=3)
MAX_GAP = timedelta(seconds=1.5)
MIN_HISTORY = timedelta(seconds=1)
MAX_SAMPLES = 64
BUCKET_US = 50_000
MAX_ROWS = 512
SETPOINT_STEP = 0.25
FLOW_MOVEMENT = 0.6
FLOW_ERROR = 1.0
PRESSURE_MOVEMENT = 15.0
PRESSURE_RECOVERY = PRESSURE_MOVEMENT / 2
COMMAND_EXCITATION = 4.0
TRACKING_ERROR = 4.0
TRACKING_DURATION = timedelta(seconds=0.75)
INPUTS = {
    "actualFlowLpm": ("L/min", 100.0),
    "setpointFlowLpm": ("L/min", 100.0),
    "supplyPressureKpa": ("kPa", 2000.0),
    "valveCommandPct": ("%", 100.0),
    "valveFeedbackPct": ("%", 100.0),
}
MEASUREMENTS = {"actualFlowLpm", "supplyPressureKpa", "valveFeedbackPct"}
FEATURE_UNITS = {
    "flowErrorLpm": "L/min",
    "flowDeltaLpm": "L/min",
    "pressureDeltaKpa": "kPa",
    "valveCommandDeltaPct": "%",
    "valveTrackingErrorPct": "%",
    "setpointDeltaLpm": "L/min",
    "badMeasurementCount": "count",
}
_FRAME_KEYS = {
    "deviceId",
    "runId",
    "sequence",
    "deviceStateVersion",
    "modeId",
    "observedAtUtc",
}
_DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SEQUENCE = re.compile(r"(?:0|[1-9][0-9]{0,18})")


@dataclass(frozen=True, slots=True)
class _FrameRef:
    device: str
    run: str
    sequence: int
    version: int
    mode: str
    at: datetime
    wire: dict

    @property
    def context(self):
        return self.run, self.mode, self.version


def _frame_ref(value: dict) -> _FrameRef:
    if not isinstance(value, dict) or value.keys() != _FRAME_KEYS:
        raise ValueError("Invalid diagnosis frame reference.")
    device, run = value["deviceId"], value["runId"]
    sequence, version = value["sequence"], value["deviceStateVersion"]
    mode, timestamp = value["modeId"], value["observedAtUtc"]
    if (
        not isinstance(device, str)
        or not _DEVICE_ID.fullmatch(device)
        or not isinstance(run, str)
        or str(UUID(run)) != run
        or not isinstance(sequence, str)
        or not _SEQUENCE.fullmatch(sequence)
        or int(sequence) >= 2**63
        or type(version) is not int
        or not 0 <= version <= 2**31 - 1
        or not isinstance(mode, str)
        or mode not in tuple(ModeId)
        or not isinstance(timestamp, str)
        or len(timestamp) > 64
    ):
        raise ValueError("Invalid diagnosis frame identity.")
    at = datetime.fromisoformat(iso_timestamp(timestamp))
    if (
        at.utcoffset() != timedelta(0)
        or at > datetime.max.replace(tzinfo=at.tzinfo) - VALID_FOR
    ):
        raise ValueError("Invalid diagnosis frame time.")
    return _FrameRef(device, run, int(sequence), version, mode, at, dict(value))


@dataclass(frozen=True, slots=True)
class _Sample:
    at: datetime
    flow: float
    target: float
    pressure: float
    command: float
    feedback: float

    @property
    def flow_error(self):
        return self.flow - self.target

    @property
    def tracking_error(self):
        return self.command - self.feedback


@dataclass(frozen=True, slots=True)
class _Transition:
    at: datetime
    target_delta: float
    initial_error: float
    approved: bool


def _observations(
    rows: Iterable[Observation], ref: _FrameRef
) -> dict[str, Observation]:
    found = {}
    received = None
    for index, row in enumerate(rows):
        if index >= MAX_ROWS or not isinstance(row, Observation):
            raise ValueError("Invalid diagnosis batch.")
        key = row.signalKey
        if key not in INPUTS:
            continue
        if (
            key in found
            or row.deviceId != ref.device
            or row.observationId != f"{ref.run}:{ref.sequence}:{key}"
            or row.observedAtUtc != ref.at
            or row.receivedAtUtc < ref.at
            or (received is not None and row.receivedAtUtc != received)
            or row.modeId != ref.mode
            or row.deviceStateVersion != ref.version
            or row.unit != INPUTS[key][0]
        ):
            raise ValueError("Diagnosis inputs do not bind to the frame.")
        if row.quality == "GOOD" and (
            row.value is None
            or not isfinite(row.value)
            or not 0 <= row.value <= INPUTS[key][1]
        ):
            raise ValueError("Invalid diagnosis reading.")
        found[key] = row
        received = row.receivedAtUtc
    return found


def _evidence(feature_id: str, value: float) -> dict:
    return {"featureId": feature_id, "value": value, "unit": FEATURE_UNITS[feature_id]}


def _result(ref, state, reason, fault=None, evidence=()):
    diagnosis_id = None
    if ref is not None:
        identity = f"{MODEL_VERSION}:{ref.device}:{ref.run}:{ref.sequence}"
        diagnosis_id = sha256(identity.encode()).hexdigest()
    return {
        "schemaVersion": SCHEMA_VERSION,
        "diagnosisId": diagnosis_id,
        "modelVersion": MODEL_VERSION,
        "featureSchemaVersion": FEATURE_SCHEMA_VERSION,
        "frameRef": ref.wire.copy() if ref is not None else None,
        "state": state,
        "faultClass": fault,
        "faultConfidence": None,
        "evidence": list(evidence),
        "reason": reason,
        "validUntilUtc": (ref.at + VALID_FOR).isoformat() if state == "READY" else None,
    }


class EquipmentDiagnosis:
    """One monitor per module; rules emit evidence, never class probabilities."""

    def __init__(self):
        self._last: _FrameRef | None = None
        self._last_receipt: datetime | None = None
        self._samples: deque[_Sample] = deque(maxlen=MAX_SAMPLES)
        self._transition: _Transition | None = None
        self._pressure_baseline: float | None = None

    def _clear_window(self):
        self._samples.clear()
        self._transition = None
        self._pressure_baseline = None

    def reset(self):
        self._last = None
        self._last_receipt = None
        self._clear_window()

    def invalidate(self):
        ref = self._last
        self._clear_window()
        return _result(ref, "UNAVAILABLE", "INACTIVE")

    def accept(
        self,
        rows: Iterable[Observation],
        *,
        frame_ref: dict,
        approved_setpoint_change: bool = False,
    ) -> dict:
        try:
            ref = _frame_ref(frame_ref)
        except (TypeError, ValueError, OverflowError):
            self._clear_window()
            return _result(None, "UNAVAILABLE", "INVALID_FRAME")

        previous = self._last
        if previous is not None and (
            ref.device != previous.device
            or (
                ref.run == previous.run
                and (ref.sequence <= previous.sequence or ref.at <= previous.at)
            )
        ):
            self._clear_window()
            return _result(ref, "UNAVAILABLE", "DISCONTINUITY")

        discontinuity = previous is not None and (
            ref.context != previous.context
            or ref.sequence != previous.sequence + 1
            or ref.at - previous.at > MAX_GAP
        )
        self._last = ref
        if discontinuity:
            self._clear_window()
        if previous is not None and previous.run != ref.run:
            self._last_receipt = None
        if ref.mode != ModeId.PRODUCTION:
            self._clear_window()
            return _result(ref, "UNAVAILABLE", "INACTIVE")
        try:
            observations = _observations(rows, ref)
        except (TypeError, ValueError, OverflowError):
            self._clear_window()
            return _result(ref, "UNAVAILABLE", "INVALID_FRAME")

        if observations.keys() != INPUTS.keys():
            self._clear_window()
            return _result(ref, "UNAVAILABLE", "MISSING_INPUT")
        receipt = next(iter(observations.values())).receivedAtUtc
        if self._last_receipt is not None and receipt < self._last_receipt:
            self._clear_window()
            return _result(ref, "UNAVAILABLE", "INVALID_FRAME")
        self._last_receipt = receipt
        if receipt - ref.at >= VALID_FOR:
            self._clear_window()
            return _result(ref, "UNAVAILABLE", "SIGNAL_QUALITY")
        degraded = {key for key, row in observations.items() if row.quality != "GOOD"}
        if degraded:
            self._clear_window()
            if (
                len(degraded) == 1
                and degraded <= MEASUREMENTS
                and all(observations[key].quality == "BAD" for key in degraded)
            ):
                # An explicitly bad measurement is evidence about the channel,
                # without identifying the failed hardware or physical cause.
                return _result(
                    ref,
                    "READY",
                    "SIGNAL_QUALITY",
                    "SENSOR_FAULT",
                    (_evidence("badMeasurementCount", len(degraded)),),
                )
            return _result(ref, "UNAVAILABLE", "SIGNAL_QUALITY")

        values = [observations[key].value for key in INPUTS]
        sample = _Sample(ref.at, *values)
        self._record(sample, approved_setpoint_change is True)
        if len(self._samples) < 3 or ref.at - self._samples[0].at < MIN_HISTORY:
            return _result(
                ref, "WARMING", "DISCONTINUITY" if discontinuity else "WARMUP"
            )
        return self._diagnose(ref, sample)

    def _record(self, sample: _Sample, approved: bool):
        if self._samples:
            last = self._samples[-1]
            delta = sample.target - last.target
            if abs(delta) >= SETPOINT_STEP:
                self._transition = _Transition(
                    sample.at, delta, abs(sample.flow_error), approved
                )
            bucket_start = sample.at.replace(
                microsecond=sample.at.microsecond // BUCKET_US * BUCKET_US
            )
            if last.at >= bucket_start:
                self._samples.pop()
        if self._transition is not None and sample.at - self._transition.at > WINDOW:
            self._transition = None
        self._samples.append(sample)
        while sample.at - self._samples[0].at > WINDOW:
            self._samples.popleft()

    def _diagnose(self, ref: _FrameRef, sample: _Sample):
        start = self._samples[0]
        flow_delta = sample.flow - start.flow
        baseline = self._pressure_baseline
        if baseline is not None and sample.pressure >= baseline - PRESSURE_RECOVERY:
            self._pressure_baseline = baseline = None
        pressure_delta = sample.pressure - (
            start.pressure if baseline is None else baseline
        )
        command_delta = sample.command - start.command
        tracking_error = sample.tracking_error
        flow = _evidence("flowErrorLpm", sample.flow_error)
        pressure = _evidence("pressureDeltaKpa", pressure_delta)
        tracking = _evidence("valveTrackingErrorPct", tracking_error)
        pressure_moving = (
            baseline is not None or abs(pressure_delta) >= PRESSURE_MOVEMENT
        )
        tracking_large = abs(tracking_error) >= TRACKING_ERROR

        if self._transition is not None:
            transition = self._transition
            target = _evidence("setpointDeltaLpm", transition.target_delta)
            if not transition.approved:
                return _result(
                    ref, "READY", "UNAPPROVED_SETPOINT", "UNRESOLVED", (target, flow)
                )
            progressing = abs(sample.flow_error) < transition.initial_error - 0.15
            settled = abs(sample.flow_error) < FLOW_MOVEMENT
            if not pressure_moving and not tracking_large and (progressing or settled):
                return _result(
                    ref,
                    "READY",
                    None,
                    "NORMAL_SETPOINT_TRANSIENT",
                    (target, flow, tracking),
                )
            return _result(
                ref, "READY", "AMBIGUOUS", "UNRESOLVED", (target, flow, tracking)
            )

        if pressure_moving and tracking_large:
            return _result(
                ref, "READY", "AMBIGUOUS", "UNRESOLVED", (pressure, tracking, flow)
            )
        if tracking_large:
            command = _evidence("valveCommandDeltaPct", command_delta)
            if abs(command_delta) < COMMAND_EXCITATION:
                return _result(
                    ref,
                    "READY",
                    "INSUFFICIENT_EXCITATION",
                    "UNRESOLVED",
                    (command, tracking),
                )
            if command_delta * tracking_error > 0 and self._tracking_persisted(sample):
                return _result(
                    ref,
                    "READY",
                    None,
                    "VALVE_TRACKING_FAULT",
                    (tracking, command, flow),
                )
            return _result(
                ref, "READY", "AMBIGUOUS", "UNRESOLVED", (tracking, command, flow)
            )
        if pressure_moving:
            flow_change = _evidence("flowDeltaLpm", flow_delta)
            if baseline is not None or (
                pressure_delta < 0
                and flow_delta <= -FLOW_MOVEMENT
                and self._pressure_led(start)
            ):
                if baseline is None:
                    self._pressure_baseline = start.pressure
                return _result(
                    ref,
                    "READY",
                    None,
                    "SUPPLY_PRESSURE_FAULT",
                    (pressure, flow_change, tracking),
                )
            return _result(
                ref,
                "READY",
                "AMBIGUOUS",
                "UNRESOLVED",
                (pressure, flow_change, tracking),
            )
        if abs(sample.flow_error) >= FLOW_ERROR or abs(flow_delta) >= FLOW_MOVEMENT:
            # The five observed channels cannot separate a downstream disturbance
            # from an observationally equivalent measurement error.
            return _result(
                ref, "READY", "AMBIGUOUS", "UNRESOLVED", (flow, pressure, tracking)
            )
        return _result(ref, "READY", None, "NORMAL_STEADY", (flow, tracking, pressure))

    def _tracking_persisted(self, sample: _Sample) -> bool:
        direction = 1 if sample.tracking_error > 0 else -1
        for reading in reversed(self._samples):
            if reading.tracking_error * direction < TRACKING_ERROR:
                return False
            if sample.at - reading.at >= TRACKING_DURATION:
                return True
        return False

    def _pressure_led(self, start: _Sample) -> bool:
        for reading in self._samples:
            if reading.flow - start.flow <= -FLOW_MOVEMENT:
                return False
            if reading.pressure - start.pressure <= -PRESSURE_MOVEMENT:
                return True
        return False
