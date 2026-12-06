"""Causal production-flow features and a standalone logistic model artifact."""

import json
import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from math import exp, fsum, isfinite
from pathlib import Path

from .contracts import Observation
from .flow_early_warning import (
    MAX_GAP_SECONDS,
    MAX_SAMPLES,
    SAMPLE_BUCKET_MICROSECONDS,
    SETPOINT_STEP_LPM,
    WINDOW_SECONDS,
)

FEATURE_SCHEMA_VERSION = "flow-risk-features-1"
MODEL_SCHEMA_VERSION = "flow-risk-model-1"
MODEL_VERSION = "flow-risk-logistic-v1"
HORIZON_SECONDS = 5
SUPPORTED_MODE_IDS = ("PRODUCTION",)
FEATURES = (
    ("currentErrorLpm", "L/min"),
    ("errorSlopeLpmPerSecond", "L/min/s"),
    ("meanAbsoluteErrorLpm", "L/min"),
    ("pressureDeltaKpa", "kPa"),
    ("valveTrackingErrorPct", "%"),
)

_INPUTS = {
    "actualFlowLpm": ("L/min", 100.0),
    "setpointFlowLpm": ("L/min", 100.0),
    "supplyPressureKpa": ("kPa", 2000.0),
    "valveCommandPct": ("%", 100.0),
    "valveFeedbackPct": ("%", 100.0),
}
REQUIRED_SIGNAL_KEYS = tuple(_INPUTS)
MAX_MODEL_BYTES = 64 * 1024
_REQUIRED_MODEL_FIELDS = {
    "schemaVersion",
    "modelVersion",
    "featureSchemaVersion",
    "horizonSeconds",
    "features",
    "intercept",
    "threshold",
    "trainingFingerprint",
}
_OPTIONAL_MODEL_FIELDS = {
    "sourceDeclaration",
    "validationReportSchemaVersion",
    "supportedModeIds",
}


@dataclass(frozen=True, slots=True)
class _Frame:
    at: datetime
    context: tuple[str, str, int]
    setpoint: float
    residual: float
    pressure: float
    valve_error: float


def _frame(rows: list[Observation], at: datetime) -> _Frame | None:
    relevant = [row for row in rows if row.signalKey in _INPUTS]
    by_key = {row.signalKey: row for row in relevant}
    if len(relevant) != len(_INPUTS) or len(by_key) != len(_INPUTS):
        return None
    target = by_key["setpointFlowLpm"]
    if target.modeId not in SUPPORTED_MODE_IDS:
        return None

    values = {}
    context = target.deviceId, str(target.modeId), target.deviceStateVersion
    for key, (unit, maximum) in _INPUTS.items():
        row = by_key[key]
        value = row.value
        if (
            (row.deviceId, str(row.modeId), row.deviceStateVersion) != context
            or row.observedAtUtc != at
            or row.receivedAtUtc != target.receivedAtUtc
            or row.unit != unit
            or row.quality != "GOOD"
            or value is None
            or not isfinite(value)
            or not 0 <= value <= maximum
        ):
            return None
        values[key] = value

    setpoint = values["setpointFlowLpm"]
    return _Frame(
        at,
        context,
        setpoint,
        values["actualFlowLpm"] - setpoint,
        values["supplyPressureKpa"],
        values["valveFeedbackPct"] - values["valveCommandPct"],
    )


class FlowRiskFeatures:
    """One bounded feature window per chronological source run."""

    def __init__(self):
        self._last_at: datetime | None = None
        self._samples: deque[_Frame] = deque(maxlen=MAX_SAMPLES)

    @property
    def has_samples(self) -> bool:
        return bool(self._samples)

    def accept(
        self, rows: list[Observation], *, continuous: bool = True
    ) -> tuple[float, ...] | None:
        at = max((row.observedAtUtc for row in rows), default=None)
        if at is None:
            self._samples.clear()
            return None
        if self._last_at is not None and at <= self._last_at:
            return None
        self._last_at = at

        frame = _frame(rows, at)
        if frame is None:
            self._samples.clear()
            return None

        previous = self._samples[-1] if self._samples else None
        if not continuous or (
            previous is not None
            and (
                (at - previous.at).total_seconds() > MAX_GAP_SECONDS
                or previous.context != frame.context
                or abs(previous.setpoint - frame.setpoint) >= SETPOINT_STEP_LPM
            )
        ):
            self._samples.clear()

        bucket_start = at.replace(
            microsecond=at.microsecond - at.microsecond % SAMPLE_BUCKET_MICROSECONDS
        )
        if self._samples and self._samples[-1].at >= bucket_start:
            self._samples.pop()
        self._samples.append(frame)
        while (at - self._samples[0].at).total_seconds() > WINDOW_SECONDS:
            self._samples.popleft()
        if len(self._samples) < 3 or (at - self._samples[0].at).total_seconds() < 1.0:
            return None

        points = [
            ((sample.at - at).total_seconds(), sample.residual)
            for sample in self._samples
        ]
        count = len(points)
        mean_t = fsum(t for t, _ in points) / count
        mean_error = fsum(error for _, error in points) / count
        variance = fsum((t - mean_t) ** 2 for t, _ in points)
        slope = (
            fsum((t - mean_t) * (error - mean_error) for t, error in points) / variance
        )
        return (
            frame.residual,
            slope,
            fsum(abs(error) for _, error in points) / count,
            frame.pressure - self._samples[0].pressure,
            frame.valve_error,
        )


def _unique_json_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"Duplicate JSON member: {key}.")
        result[key] = value
    return result


def _reject_json_constant(value: str):
    raise ValueError(f"Invalid JSON number: {value}.")


def _finite_number(value: object, field: str) -> float:
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            pass
        else:
            if isfinite(number):
                return number
    raise ValueError(f"{field} must be a finite number.")


@dataclass(frozen=True, slots=True)
class _Parameters:
    mean: float
    scale: float
    weight: float


@dataclass(frozen=True, slots=True)
class FlowRiskModel:
    intercept: float
    threshold: float
    training_fingerprint: str
    _parameters: tuple[_Parameters, ...]

    @classmethod
    def from_json(cls, data: dict | str | bytes) -> "FlowRiskModel":
        if isinstance(data, (str, bytes)):
            if len(data) > MAX_MODEL_BYTES:
                raise ValueError("Risk model JSON exceeds its size limit.")
            data = json.loads(
                data,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        if (
            not isinstance(data, dict)
            or not _REQUIRED_MODEL_FIELDS <= data.keys()
            or data.keys() - _REQUIRED_MODEL_FIELDS - _OPTIONAL_MODEL_FIELDS
        ):
            raise ValueError("Risk model JSON has invalid fields.")
        if (
            data["schemaVersion"] != MODEL_SCHEMA_VERSION
            or data["modelVersion"] != MODEL_VERSION
            or data["featureSchemaVersion"] != FEATURE_SCHEMA_VERSION
            or type(data["horizonSeconds"]) is not int
            or data["horizonSeconds"] != HORIZON_SECONDS
        ):
            raise ValueError("Unsupported risk model contract.")
        fingerprint = data["trainingFingerprint"]
        if (
            not isinstance(fingerprint, str)
            or re.fullmatch(r"[a-f0-9]{64}", fingerprint) is None
        ):
            raise ValueError("Invalid risk model training fingerprint.")

        source = data.get("sourceDeclaration", "UNSPECIFIED")
        if (
            not isinstance(source, str)
            or not 1 <= len(source) <= 128
            or not source.strip()
            or not source.isprintable()
            or data.get("validationReportSchemaVersion", "flow-risk-validation-1")
            != "flow-risk-validation-1"
            or data.get("supportedModeIds", list(SUPPORTED_MODE_IDS))
            != list(SUPPORTED_MODE_IDS)
        ):
            raise ValueError("Invalid risk model report metadata or mode scope.")

        rows = data["features"]
        if not isinstance(rows, list) or len(rows) != len(FEATURES):
            raise ValueError("Incorrect number of risk model features.")
        parameters = []
        for row, (identifier, unit) in zip(rows, FEATURES, strict=True):
            if (
                not isinstance(row, dict)
                or row.keys() != {"id", "unit", "mean", "scale", "weight"}
                or row["id"] != identifier
                or row["unit"] != unit
            ):
                raise ValueError(
                    f"Invalid risk model feature: expected {identifier} in {unit}."
                )
            scale = _finite_number(row["scale"], f"{identifier}.scale")
            if scale <= 0:
                raise ValueError(f"{identifier}.scale must be positive.")
            parameters.append(
                _Parameters(
                    _finite_number(row["mean"], f"{identifier}.mean"),
                    scale,
                    _finite_number(row["weight"], f"{identifier}.weight"),
                )
            )

        threshold = _finite_number(data["threshold"], "threshold")
        if not 0 <= threshold <= 1:
            raise ValueError("Risk model threshold must be in [0, 1].")
        return cls(
            _finite_number(data["intercept"], "intercept"),
            threshold,
            fingerprint,
            tuple(parameters),
        )

    @classmethod
    def load(cls, path: Path | str) -> "FlowRiskModel":
        with Path(path).open("rb") as model:
            return cls.from_json(model.read(MAX_MODEL_BYTES + 1))

    def score(self, raw_tuple: tuple[float, ...]) -> float:
        return self.score_with_contributions(raw_tuple)[0]

    def score_with_contributions(
        self, raw_tuple: tuple[float, ...]
    ) -> tuple[float, tuple[float, ...]]:
        if not isinstance(raw_tuple, tuple) or len(raw_tuple) != len(FEATURES):
            raise ValueError("Risk score requires a complete feature tuple.")
        values = (
            _finite_number(raw, identifier)
            for raw, (identifier, _) in zip(raw_tuple, FEATURES, strict=True)
        )
        terms = tuple(
            (value - item.mean) / item.scale * item.weight
            for value, item in zip(values, self._parameters, strict=True)
        )
        logit = sum((self.intercept, *terms))
        if not isfinite(logit):
            raise ValueError("Risk model arithmetic exceeds its numeric range.")
        if logit >= 0:
            return 1.0 / (1.0 + exp(-logit)), terms
        odds = exp(logit)
        return odds / (1.0 + odds), terms
