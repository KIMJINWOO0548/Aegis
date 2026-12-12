"""Bounded-error direction evidence for offline Aegis metrology experiments."""

from dataclasses import dataclass
from itertools import combinations

from .flow_direction import (
    EPSILON,
    PRIMARY_BOUND_LPM,
    REFERENCE_BOUND_LPM,
    TOLERANCE_LPM,
    FlowFrame,
    Reading,
    _valid,
    _valid_number,
)

WITNESS_BOUND_LPM = 0.025
# The plant rounds its published primary measurement to six decimal places.
PRIMARY_ROUNDING_LPM = 0.5e-6


@dataclass(frozen=True, slots=True)
class Consensus:
    direction: str
    reason: str
    next_check: str | None
    lower_lpm: float | None = None
    upper_lpm: float | None = None


def assess_consensus(
    frame: FlowFrame, witness: Reading | None = None, *, max_faults: int = 1
) -> Consensus:
    """Use all possible healthy subsets, without identifying the faulty sensor.

    A healthy meter's bounded interval contains the actual flow. With n meters
    and at most f latent faults, at least one subset of n-f is entirely healthy.
    Its intersection contains the truth. The hull of the union of ALL such
    intersections suffices for checking containment in a single direction
    region. It does not imply that every point in the hull is possible.
    """
    if type(max_faults) is not int or max_faults not in (1, 2):
        raise ValueError("Expected one or two possible latent flow meter faults")
    if (
        type(frame.tick) is not int
        or frame.tick < 0
        or not _valid_number(frame.target_lpm)
        or frame.target_lpm == 0
        or frame.transition not in ("APPROVED", "STEADY")
    ):
        return Consensus("UNKNOWN", "UNVERIFIED_CONTEXT", "VERIFY_TARGET")
    if frame.reference is None or frame.reference_bound_verified is not True:
        return Consensus("UNKNOWN", "UNVERIFIED_REFERENCE_BOUND", "VERIFY_REFERENCE")

    # A pressure channel can share provenance, but variable load prevents
    # interpreting pressure as another independent flow meter.
    groups = set()
    intervals = []
    for reading, bound, check in (
        (frame.primary, PRIMARY_BOUND_LPM + PRIMARY_ROUNDING_LPM, "VERIFY_PRIMARY"),
        (frame.reference, REFERENCE_BOUND_LPM, "VERIFY_REFERENCE"),
        (witness, WITNESS_BOUND_LPM, "VERIFY_WITNESS"),
        (frame.downstream, None, "CHECK_DOWNSTREAM"),
    ):
        if reading is None and check in ("VERIFY_WITNESS", "CHECK_DOWNSTREAM"):
            continue
        if not _valid(reading, frame.tick, "kPa" if bound is None else "L/min"):
            return Consensus("UNKNOWN", "INVALID_READING", check)
        source = (
            reading.source.strip().casefold() if isinstance(reading.source, str) else ""
        )
        if not source or source in groups:
            return Consensus("UNKNOWN", "UNVERIFIED_INDEPENDENCE", "VERIFY_PROVENANCE")
        groups.add(source)
        if bound is not None:
            intervals.append(
                (
                    max(0.0, reading.value - bound - EPSILON),
                    reading.value + bound + EPSILON,
                )
            )

    required = len(intervals) - max_faults
    if required < 1:
        return Consensus("UNKNOWN", "INSUFFICIENT_METERS", "CHECK_INDEPENDENT_FLOW")
    lower, upper = float("inf"), -float("inf")
    for subset in combinations(intervals, required):
        left = max(lo for lo, _ in subset)
        right = min(hi for _, hi in subset)
        if left <= right:
            lower, upper = min(lower, left), max(upper, right)
    if lower > upper:
        return Consensus("UNKNOWN", "NO_FEASIBLE_INTERVAL", "VERIFY_METERS")

    low_limit = frame.target_lpm - TOLERANCE_LPM
    high_limit = frame.target_lpm + TOLERANCE_LPM
    if lower > high_limit:
        direction = "ABOVE"
    elif upper < low_limit:
        direction = "BELOW"
    elif lower > low_limit and upper < high_limit:
        direction = "IN_BAND"
    else:
        return Consensus(
            "UNKNOWN", "AMBIGUOUS_DIRECTION", "CHECK_INDEPENDENT_FLOW", lower, upper
        )

    conflict = max(lo for lo, _ in intervals) > min(hi for _, hi in intervals)
    return Consensus(
        direction,
        "METER_DISAGREEMENT" if conflict else "CONSISTENT_INTERVALS",
        "VERIFY_METERS" if conflict else None,
        lower,
        upper,
    )
