"""Cadence-matched residual threshold comparator for offline evaluation."""

from datetime import UTC, datetime
from math import isfinite

from aegis.flow_early_warning import LIMIT_LPM, MAX_GAP_SECONDS

PERSISTENCE_SECONDS = 2.0


class SustainedExceedance:
    def __init__(self):
        self._last_at: datetime | None = None
        self._start_at: datetime | None = None
        self._active = False

    def accept(
        self,
        observed_at: datetime,
        residual_lpm: float | None,
        *,
        continuous: bool = True,
    ) -> bool:
        """Return the active state after this sample. Callers count rising edges."""
        if observed_at.utcoffset() is None:
            raise ValueError("Replay timestamps must include a timezone.")
        observed_at = observed_at.astimezone(UTC)
        previous = self._last_at
        if previous is not None and observed_at <= previous:
            return self._active

        self._last_at = observed_at
        if not continuous or (
            previous is not None
            and (observed_at - previous).total_seconds() > MAX_GAP_SECONDS
        ):
            self._start_at = None

        if (
            residual_lpm is None
            or not isfinite(residual_lpm)
            or abs(residual_lpm) < LIMIT_LPM
        ):
            self._start_at = None
            self._active = False
        else:
            self._start_at = self._start_at or observed_at
            self._active = (
                observed_at - self._start_at
            ).total_seconds() >= PERSISTENCE_SECONDS
        return self._active
