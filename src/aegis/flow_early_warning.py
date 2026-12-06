"""Causal, bounded local regression over the current flow regime."""

from collections import deque
from datetime import datetime
from math import isfinite

from .contracts import Observation

FLOW_MODEL_VERSION = "flow-trend-v1"
WINDOW_SECONDS = 3.0
HORIZON_SECONDS = 2.0
LIMIT_LPM = 1.5
SETPOINT_STEP_LPM = 0.25
MAX_SAMPLES = 64
MAX_GAP_SECONDS = 1.5
SAMPLE_BUCKET_MICROSECONDS = 50_000
FLOW_KEYS = ("actualFlowLpm", "setpointFlowLpm")


def inactive_early_warning(previous):
    """Mask a cached decision when its source is no longer current."""
    return {
        **previous,
        "state": "UNAVAILABLE",
        "sampleCount": 0,
        "score": None,
        "warning": False,
        "reason": "INACTIVE",
        "evidence": None,
    }


class FlowEarlyWarning:
    def __init__(self):
        self._samples: deque[tuple[datetime, float]] = deque(maxlen=MAX_SAMPLES)
        self._observed_at: datetime | None = None
        self._context: tuple[str, str, int, float] | None = None
        self._reason = "WARMUP"
        self._evidence: dict[str, float] | None = None

    def reset(self, reason: str, observed_at: datetime | None = None):
        self._samples.clear()
        self._observed_at = observed_at or self._observed_at
        self._context = None
        self._reason = reason
        self._evidence = None

    def accept(self, rows: list[Observation], *, continuous: bool = True):
        at = max((row.observedAtUtc for row in rows), default=None)
        last = self._observed_at
        if at is not None and last is not None and at <= last:
            return

        flow = [row for row in rows if row.signalKey in FLOW_KEYS]
        by_key = {row.signalKey: row for row in flow}
        if at is None or len(flow) != 2 or len(by_key) != 2:
            self.reset("INVALID_INPUT", at)
            return
        actual, target = (by_key[key] for key in FLOW_KEYS)
        if (
            actual.deviceId != target.deviceId
            or actual.modeId != target.modeId
            or actual.deviceStateVersion != target.deviceStateVersion
            or any(
                row.observedAtUtc != at
                or row.quality != "GOOD"
                or row.unit != "L/min"
                or row.value is None
                or not isfinite(row.value)
                or not 0 <= row.value <= 100
                for row in flow
            )
        ):
            self.reset("INVALID_INPUT", at)
            return

        assert actual.value is not None and target.value is not None
        context = (
            target.deviceId,
            str(target.modeId),
            target.deviceStateVersion,
            target.value,
        )
        previous_context = self._context
        changed = previous_context is not None and (
            previous_context[:3] != context[:3]
            or abs(previous_context[3] - target.value) >= SETPOINT_STEP_LPM
        )
        if (
            not continuous
            or (last is not None and (at - last).total_seconds() > MAX_GAP_SECONDS)
            or changed
        ):
            self.reset("DISCONTINUITY", at)

        self._context = context
        self._observed_at = at
        current_error = actual.value - target.value
        # Retain wall-clock coverage when the source sends many frames per second.
        bucket_start = at.replace(
            microsecond=at.microsecond - at.microsecond % SAMPLE_BUCKET_MICROSECONDS,
        )
        if self._samples and self._samples[-1][0] >= bucket_start:
            self._samples.pop()
        self._samples.append((at, current_error))
        while (at - self._samples[0][0]).total_seconds() > WINDOW_SECONDS:
            self._samples.popleft()
        span = (at - self._samples[0][0]).total_seconds()
        if len(self._samples) < 3 or span < 1.0:
            if self._reason != "DISCONTINUITY":
                self._reason = "WARMUP"
            self._evidence = None
            return

        # Center measured time to keep the fit independent of epoch and sample rate.
        points = [
            ((stamp - at).total_seconds(), error) for stamp, error in self._samples
        ]
        mean_t = sum(t for t, _ in points) / len(points)
        mean_error = sum(error for _, error in points) / len(points)
        variance = sum((t - mean_t) ** 2 for t, _ in points)
        slope = (
            sum((t - mean_t) * (error - mean_error) for t, error in points) / variance
        )
        self._evidence = {
            "currentErrorLpm": current_error,
            "projectedErrorLpm": mean_error + slope * (HORIZON_SECONDS - mean_t),
            "slopeLpmPerSecond": slope,
            "limitLpm": LIMIT_LPM,
            "horizonSeconds": HORIZON_SECONDS,
        }

    def diagnostics(self):
        evidence = self._evidence
        ratio = abs(evidence["projectedErrorLpm"]) / LIMIT_LPM if evidence else None
        state = (
            "READY"
            if evidence
            else (
                "UNAVAILABLE"
                if self._reason in {"INVALID_INPUT", "INACTIVE"}
                else "WARMING"
            )
        )
        return {
            "modelVersion": FLOW_MODEL_VERSION,
            "state": state,
            "observedAtUtc": self._observed_at.isoformat()
            if self._observed_at
            else None,
            "sampleCount": len(self._samples),
            "score": min(1.0, ratio) if ratio is not None else None,
            "warning": ratio is not None and ratio >= 1.0,
            "reason": None if evidence else self._reason,
            "evidence": dict(evidence) if evidence else None,
        }
