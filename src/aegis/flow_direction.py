"""Offline direction assessment for the v4 virtual flow loop. No actuation."""

from dataclasses import dataclass
from math import isfinite

TOLERANCE_LPM = 0.25
PRIMARY_BOUND_LPM = 0.015
REFERENCE_BOUND_LPM = 0.02
PRESSURE_BOUND_KPA = 0.12
NOMINAL_BACK_PRESSURE_KPA = 30.0
NOMINAL_LOAD = 0.8
EPSILON = 1e-9


@dataclass(frozen=True, slots=True)
class Reading:
    value: float | None
    unit: str
    source: str  # Independent acquisition group, not a tag alias.
    tick: int
    quality: str
    calibrated: bool


@dataclass(frozen=True, slots=True)
class FlowFrame:
    tick: int
    target_lpm: float
    primary: Reading
    reference: Reading | None = None
    downstream: Reading | None = None
    transition: str = "STEADY"
    # An independently qualified error envelope, never inferred from pressure.
    reference_bound_verified: bool = False


@dataclass(frozen=True, slots=True)
class DirectionAssessment:
    direction: str
    reason: str
    next_check: str | None
    primary_error_lpm: float | None = None
    reference_error_lpm: float | None = None
    load_residual_kpa: float | None = None


def _valid_number(value):
    # Keep the quadratic pressure calculation finite even for malformed inputs.
    return type(value) in (float, int) and 0 <= value < 1e150 and isfinite(value)


def _valid(reading, tick, unit):
    return (
        isinstance(reading, Reading)
        and type(reading.tick) is int
        and reading.tick == tick
        and reading.quality == "GOOD"
        and reading.calibrated is True
        and reading.unit == unit
        and _valid_number(reading.value)
    )


def _pressure_check(pressure, flow, bound):
    residual = pressure - (NOMINAL_BACK_PRESSURE_KPA + NOMINAL_LOAD * flow**2)
    uncertainty = PRESSURE_BOUND_KPA + NOMINAL_LOAD * (2 * flow * bound + bound**2)
    return residual, abs(residual) <= uncertainty + EPSILON


def assess_direction(frame: FlowFrame) -> DirectionAssessment:
    """Describe the measured deviation, never a command or a fault identity."""
    if (
        type(frame.tick) is not int
        or frame.tick < 0
        or not _valid_number(frame.target_lpm)
        or frame.target_lpm == 0
        or frame.transition not in ("STEADY", "APPROVED")
    ):
        return DirectionAssessment("UNKNOWN", "UNVERIFIED_CONTEXT", "VERIFY_TARGET")

    primary, reference, pressure = frame.primary, frame.reference, frame.downstream
    groups = set()
    for reading, unit, check in (
        (primary, "L/min", "VERIFY_PRIMARY"),
        (reference, "L/min", "VERIFY_REFERENCE"),
        (pressure, "kPa", "CHECK_DOWNSTREAM"),
    ):
        if reading is None and check != "VERIFY_PRIMARY":
            continue
        if not _valid(reading, frame.tick, unit):
            return DirectionAssessment("UNKNOWN", "INVALID_READING", check)
        group = (
            reading.source.strip().casefold() if isinstance(reading.source, str) else ""
        )
        if not group or group in groups:
            return DirectionAssessment("UNKNOWN", "UNVERIFIED_INDEPENDENCE", check)
        groups.add(group)

    measured = primary.value - frame.target_lpm
    if reference is None:
        return DirectionAssessment(
            "UNKNOWN", "NEED_REFERENCE", "VERIFY_REFERENCE", measured
        )

    error = reference.value - frame.target_lpm
    if frame.reference_bound_verified is not True:
        return DirectionAssessment(
            "UNKNOWN", "UNVERIFIED_REFERENCE_BOUND", "VERIFY_REFERENCE", measured, error
        )
    conflict = (
        abs(primary.value - reference.value)
        > PRIMARY_BOUND_LPM + REFERENCE_BOUND_LPM + EPSILON
    )
    residual = None
    reason = "APPROVED_TRANSITION" if frame.transition == "APPROVED" else "CONSISTENT"
    next_check = None
    if pressure is None:
        if conflict:
            return DirectionAssessment(
                "UNKNOWN", "METER_CONFLICT", "CHECK_DOWNSTREAM", measured, error
            )
    else:
        residual, fits_reference = _pressure_check(
            pressure.value, reference.value, REFERENCE_BOUND_LPM
        )
        if conflict:
            _, fits_primary = _pressure_check(
                pressure.value, primary.value, PRIMARY_BOUND_LPM
            )
            if not fits_reference or fits_primary:
                return DirectionAssessment(
                    "UNKNOWN",
                    "CONFLICTING_EVIDENCE",
                    "VERIFY_METERS",
                    measured,
                    error,
                    residual,
                )
            reason, next_check = "REFERENCE_CORROBORATED", "VERIFY_METERS"
        elif not fits_reference:
            reason, next_check = "LOAD_RESIDUAL", "REVIEW_LOAD"

    if abs(error) > TOLERANCE_LPM + REFERENCE_BOUND_LPM + EPSILON:
        direction = "ABOVE" if error > 0 else "BELOW"
    elif abs(error) < TOLERANCE_LPM - REFERENCE_BOUND_LPM - EPSILON:
        direction = "IN_BAND"
    else:
        return DirectionAssessment(
            "UNKNOWN",
            "UNCERTAIN_BOUNDARY",
            "VERIFY_REFERENCE",
            measured,
            error,
            residual,
        )
    return DirectionAssessment(direction, reason, next_check, measured, error, residual)
