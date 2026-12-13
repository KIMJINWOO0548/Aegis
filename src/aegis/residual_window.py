"""Signed excursions in an already measured, uniformly sampled signal.

No knowledge of equipment, simulated fault names, or control actions.
"""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class Excursion:
    sign: int
    values: tuple[float, ...]
    bound: float

    @property
    def length(self):
        return len(self.values)

    @property
    def delta(self):
        return self.values[-1] - self.values[0]

    def shape(self, min_ticks: int) -> str:
        """Accept only a bounded plateau or an outward, near-linear excursion."""
        if self.length < max(2, min_ticks):
            return "UNKNOWN"
        # A difference between two readings can carry two measurement errors.
        if max(self.values) - min(self.values) <= 2 * self.bound:
            return "FLAT"
        if self.delta * self.sign < 8 * self.bound:
            return "UNKNOWN"
        slope = self.delta / (self.length - 1)
        if all(
            abs(value - (self.values[0] + i * slope)) <= 2 * self.bound
            for i, value in enumerate(self.values)
        ):
            return "RAMP"
        return "UNKNOWN"


@dataclass(frozen=True, slots=True)
class Window:
    complete: bool
    longest_opportunity: int
    excursions: tuple[Excursion, ...]

    def longest(self, sign):
        return max((s.length for s in self.excursions if s.sign == sign), default=0)


def summarize(samples) -> Window:
    """Each record is (tick, signed residual, bound, observable).

    A missing or invalid measurement invalidates the window. Lack of natural
    excitation interrupts an opportunity but is not a measured zero.
    """
    runs = []
    values = []
    previous = None
    complete = True
    sign = length = longest = 0
    limit = 0.0

    def close():
        if values:
            runs.append(Excursion(sign, tuple(values), limit))
            values.clear()

    for tick, value, bound, observable in samples:
        if type(tick) is not int or (previous is not None and tick != previous + 1):
            complete = False
            close()
            length = 0
        previous = tick if type(tick) is int else None
        if (
            type(observable) is not bool
            or type(value) not in (int, float)
            or not isfinite(value)
            or type(bound) not in (int, float)
            or not isfinite(bound)
            or bound <= 0
        ):
            complete = False
            observable = False
        if not observable:
            close()
            length = 0
            continue
        length += 1
        longest = max(longest, length)
        direction = 1 if value > bound else -1 if value < -bound else 0
        if direction != sign:
            close()
        sign = direction
        if sign:
            limit = max(limit, bound) if values else bound
            values.append(value)
    close()
    return Window(complete and previous is not None, longest, tuple(runs))
