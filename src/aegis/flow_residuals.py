"""Read-only physical residuals for one 60 Hz virtual flow loop per monitor."""

from collections import deque
from dataclasses import dataclass
from math import expm1

from .flow_direction import (
    PRESSURE_BOUND_KPA,
    PRIMARY_BOUND_LPM,
    REFERENCE_BOUND_LPM,
    FlowFrame,
    Reading,
    _valid,
    assess_direction,
)

HERTZ = 60
DWELL_SAMPLES = 6
VALVE_ALPHA = -expm1(-1 / HERTZ / 0.25)
MAX_COMMAND_STEP = 50 / HERTZ + 1e-6
MIN_EXCITATION_PCT = 0.5
# The virtual plant publishes observations rounded to six decimal places.
ROUNDING = 1e-6


@dataclass(frozen=True, slots=True)
class Residual:
    feature: str
    value: float
    unit: str
    bound: float
    consecutive: int
    observable: bool


@dataclass(frozen=True, slots=True)
class ResidualAssessment:
    state: str
    reason: str
    candidates: tuple[str, ...] = ()
    evidence: tuple[Residual, ...] = ()


class FlowResidualMonitor:
    """Track measurement relationships, not a diagnosis of a specific part.

    Call reset at the start of a run. Each candidate requires consecutive
    same-sign evidence outside the virtual channel's measurement envelope.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._tick = None
        self._sources = ()
        self._commands = deque(maxlen=HERTZ // 2 + 1)
        self._predicted = None
        self._streaks = {}

    def _hold(self, reason, state="UNKNOWN"):
        self.reset()
        return ResidualAssessment(state, reason)

    def _track(self, feature, value, unit, bound, observable=True):
        previous = self._streaks.get(feature, 0)
        if not observable or abs(value) <= bound:
            streak = 0
        elif value > 0:
            streak = max(0, previous) + 1
        else:
            streak = min(0, previous) - 1
        self._streaks[feature] = streak
        return Residual(feature, value, unit, bound, abs(streak), observable)

    def _valve(self, command, feedback):
        # After a gap or a discontinuity the current feedback already
        # includes this tick's motion. Predict only subsequent ticks.
        if not self._commands or abs(command - self._commands[-1]) > MAX_COMMAND_STEP:
            self._commands.clear()
            self._predicted = feedback
        else:
            self._predicted += VALVE_ALPHA * (command - self._predicted)
        self._commands.append(command)
        excited = max(self._commands) - min(self._commands) >= MIN_EXCITATION_PCT
        return self._track(
            "r_valve", feedback - self._predicted, "%", 0.12 + 2 * ROUNDING, excited
        )

    def accept(
        self, frame: FlowFrame, *, supply: Reading, command: Reading, feedback: Reading
    ) -> ResidualAssessment:
        direction = assess_direction(frame)
        if direction.reason == "CONFLICTING_EVIDENCE":
            return self._hold(direction.reason, "COMPETING")
        if (
            direction.direction == "UNKNOWN"
            and direction.reason != "UNCERTAIN_BOUNDARY"
        ):
            return self._hold(direction.reason)
        if frame.downstream is None:
            return self._hold("MISSING_DOWNSTREAM")
        if (
            not _valid(supply, frame.tick, "kPa")
            or not _valid(command, frame.tick, "%")
            or not _valid(feedback, frame.tick, "%")
            or command.value > 100
            or feedback.value > 100.06
        ):
            return self._hold("INVALID_READING")
        channels = (
            frame.primary,
            frame.reference,
            frame.downstream,
            supply,
            command,
            feedback,
        )
        sources = tuple(
            r.source.strip().casefold() if isinstance(r.source, str) else ""
            for r in channels
        )
        if not all(sources) or len(set(sources)) != len(sources):
            return self._hold("UNVERIFIED_INDEPENDENCE")
        if self._tick is not None and (
            frame.tick != self._tick + 1 or sources != self._sources
        ):
            self.reset()
        self._tick, self._sources = frame.tick, sources

        flow = frame.reference.value
        square_error = REFERENCE_BOUND_LPM * (2 * flow + REFERENCE_BOUND_LPM)
        evidence = (
            self._track(
                "r_meter",
                frame.primary.value - flow,
                "L/min",
                PRIMARY_BOUND_LPM + REFERENCE_BOUND_LPM + ROUNDING,
            ),
            self._track(
                "r_supply",
                supply.value + 0.25 * flow**2 - 275,
                "kPa",
                PRESSURE_BOUND_KPA + 0.25 * square_error + ROUNDING,
            ),
            self._track(
                "r_load",
                direction.load_residual_kpa,
                "kPa",
                PRESSURE_BOUND_KPA + 0.8 * square_error + ROUNDING,
            ),
            self._valve(command.value, feedback.value),
        )
        candidates = tuple(
            label
            for label, item in zip(
                (
                    "METER_DISAGREEMENT",
                    "SUPPLY_PRESSURE_CHANGE",
                    "DOWNSTREAM_LOAD_CHANGE",
                    "VALVE_TRACKING",
                ),
                evidence,
                strict=True,
            )
            if item.consecutive >= DWELL_SAMPLES
        )
        if candidates:
            state = "MULTIPLE" if len(candidates) > 1 else "SUPPORTED"
            return ResidualAssessment(
                state, "PERSISTENT_RESIDUAL", candidates, evidence
            )
        if any(item.consecutive for item in evidence):
            return ResidualAssessment("OBSERVING", "PENDING_DWELL", evidence=evidence)
        if not evidence[-1].observable:
            return ResidualAssessment(
                "UNEXCITED", "INSUFFICIENT_COMMAND_MOTION", evidence=evidence
            )
        return ResidualAssessment("NO_RESIDUAL", "WITHIN_BOUNDS", evidence=evidence)
