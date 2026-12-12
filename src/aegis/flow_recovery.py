"""Offline evidence review for the synthetic 60 Hz flow loop.

Time is relative to an independently recorded intervention. Window identity
and context come from the run log, never from the outcome of the run.
"""

from dataclasses import dataclass
from math import isfinite

from .flow_direction import TOLERANCE_LPM

HZ = 60
STABLE_TICKS = 60 * HZ
DEADLINE_TICKS = 30 * 60 * HZ
FOLLOWUPS = 3
MIN_QUALITY_PCT = 95


@dataclass(frozen=True, slots=True)
class Context:
    mode: str
    recipe: str
    load_band: str
    target_lpm: float


@dataclass(frozen=True, slots=True)
class Window:
    cycle_id: str
    start_tick: int
    context: Context
    # Each slot is a corroborated reading or None for failed quality.
    samples: tuple[float | None, ...]
    gap_ticks: tuple[int, ...] = ()
    # Independent confirmation of the same fault, never inferred from flow.
    recurrence_tick: int | None = None


@dataclass(frozen=True, slots=True)
class Evidence:
    context: Context
    initial: Window
    cycles: tuple[Window, ...]
    observed_until_tick: int = 0
    action_confirmed: bool = False
    measurement_independent: bool = False
    control_normal: bool = False
    cause_cleared: bool = False
    product_ok: bool = False
    neighbors_ok: bool = False
    # The external event log may also contain evidence between cycles.
    recurrence_ticks: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class WindowReview:
    cycle_id: str
    role: str
    quality_ratio: float
    longest_stable_ticks: int
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Assessment:
    state: str
    reasons: tuple[str, ...]
    selected: tuple[str, ...]
    recurrence_tick: int | None
    windows: tuple[WindowReview, ...]


def _number(value):
    return type(value) in (float, int) and isfinite(value) and value >= 0


def _validate(window, previous_end, seen):
    key = window.cycle_id.strip().casefold()
    start = window.start_tick
    if not key or key in seen:
        raise ValueError("Each exposure must have a distinct cycle ID")
    if type(start) is not int or start < previous_end:
        raise ValueError("Exposure windows must be ordered and disjoint")
    end = start + len(window.samples)
    markers = window.gap_ticks
    if window.recurrence_tick is not None:
        markers = (*markers, window.recurrence_tick)
    for tick in markers:
        if type(tick) is not int or not start <= tick < end:
            raise ValueError("Markers must belong to their exposure window")
    seen.add(key)
    return end


def _review(window, role, cutoff, context):
    count = min(len(window.samples), cutoff - window.start_tick)
    gaps = {tick for tick in window.gap_ticks if tick < cutoff}
    good = longest = streak = 0
    late_deviation = False
    for offset in range(count):
        value = window.samples[offset]
        if window.start_tick + offset in gaps or not _number(value):
            streak = 0
            continue
        good += 1
        if abs(value - context.target_lpm) <= TOLERANCE_LPM:
            streak += 1
            longest = max(longest, streak)
        else:
            if longest >= STABLE_TICKS:
                late_deviation = True
            streak = 0

    reasons = []
    if window.context != context:
        reasons.append("CONTEXT_MISMATCH")
    if count < len(window.samples):
        reasons.append("WINDOW_INCOMPLETE")
    if gaps:
        reasons.append("GAP")
    if not count or 100 * good < MIN_QUALITY_PCT * count:
        reasons.append("LOW_QUALITY")
    if longest < STABLE_TICKS:
        reasons.append("SHORT_STABILITY")
    if late_deviation:
        reasons.append("LATE_DEVIATION")
    if window.recurrence_tick is not None and window.recurrence_tick < cutoff:
        reasons.append("RECURRENCE")
    return WindowReview(
        window.cycle_id, role, good / count if count else 0.0, longest, tuple(reasons)
    )


def assess_recovery(evidence: Evidence) -> Assessment:
    """Review a frozen run manifest. VERIFIED never implies a causal effect."""
    context = evidence.context
    if (
        context.mode != "AUTO"
        or not context.recipe.strip()
        or context.load_band not in ("LOW", "NOMINAL", "HIGH")
        or not _number(context.target_lpm)
        or context.target_lpm == 0
    ):
        raise ValueError("A known automatic operating point is required")
    until = evidence.observed_until_tick
    if type(until) is not int or until < 0:
        raise ValueError("Invalid observation cutoff")
    cutoff = min(until, DEADLINE_TICKS)
    reasons = [
        reason
        for confirmed, reason in (
            (evidence.action_confirmed, "UNCONFIRMED_ACTION"),
            (evidence.measurement_independent, "SHARED_MEASUREMENT"),
            (evidence.control_normal, "CONTROL_NOT_CONFIRMED"),
            (evidence.cause_cleared, "CAUSE_NOT_CLEARED"),
            (evidence.product_ok, "PRODUCT_NOT_CONFIRMED"),
            (evidence.neighbors_ok, "NEIGHBOR_IMPACT"),
        )
        if confirmed is not True
    ]
    if cutoff < DEADLINE_TICKS:
        reasons.append("INCOMPLETE_OBSERVATION")
    seen = set()
    selected = []
    reviews = []
    previous_end = 0
    confirmations = []
    for tick in evidence.recurrence_ticks:
        if type(tick) is not int or tick < 0:
            raise ValueError("Invalid independent recurrence time")
        if tick < cutoff:
            confirmations.append(tick)
    for index, window in enumerate((evidence.initial, *evidence.cycles)):
        previous_end = _validate(window, previous_end, seen)
        if window.start_tick >= cutoff:
            continue
        # Freeze before looking at quality. Never swap in a better later cycle.
        if index == 0:
            role = "INITIAL"
        elif window.context != context:
            role = "EXCLUDED"
        elif len(selected) < FOLLOWUPS:
            role = "SELECTED"
            selected.append(window.cycle_id)
        else:
            role = "EXTRA"
        review = _review(window, role, cutoff, context)
        reviews.append(review)
        if role in ("INITIAL", "SELECTED"):
            reasons.extend(review.reasons)
        # Independent recurrence remains relevant in every observed window.
        if "RECURRENCE" in review.reasons:
            confirmations.append(window.recurrence_tick)
    if len(selected) < FOLLOWUPS:
        reasons.append("INSUFFICIENT_CYCLES")
    state = "VERIFIED"
    recurrence = min(confirmations, default=None)
    if recurrence is not None:
        reasons.append("RECURRENCE")
        state = "RECURRENT"
    elif reasons:
        state = "INCONCLUSIVE"
    return Assessment(
        state,
        tuple(dict.fromkeys(reasons)),
        tuple(selected),
        recurrence,
        tuple(reviews),
    )
