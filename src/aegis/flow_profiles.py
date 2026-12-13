"""Offline, read-only interpretation of signed residuals for one review window."""

from dataclasses import dataclass
from itertools import pairwise, product

from .flow_checks import ORDER, PATTERNS
from .flow_residuals import DWELL_SAMPLES, HERTZ
from .residual_window import summarize

LABELS = {
    "UNKNOWN": "판별 근거 부족",
    "ABSENT": "지속 이탈 없음",
    "OFFSET_HIGH": "주계가 기준계보다 일정하게 높음",
    "OFFSET_LOW": "주계가 기준계보다 일정하게 낮음",
    "RAMP_UP": "주계와 기준계 차이가 양의 방향으로 증가",
    "RAMP_DOWN": "주계와 기준계 차이가 음의 방향으로 증가",
    "DROP": "공급압 저하",
    "ALTERNATING": "공급압 양방향 반복 이탈",
    "LOAD_HIGH": "하류 부하 증가",
    "LOAD_LOW": "하류 부하 감소",
    "TRACKING": "밸브 추종 편차",
}

# Preserve cross-channel ambiguity. Every admitted sign/shape of an
# individual signal is also possible when that symptom co-occurs.
SIGNATURES = {
    "meter": ("OFFSET_HIGH", "OFFSET_LOW", "RAMP_UP", "RAMP_DOWN"),
    "supply": ("DROP", "ALTERNATING"),
    "load": ("LOAD_HIGH", "LOAD_LOW"),
    "valve": ("TRACKING",),
}
PROFILES = {
    "+".join(parts) or "NONE": {
        **dict.fromkeys(ORDER, "ABSENT"),
        **dict(zip(keys, parts, strict=True)),
    }
    for keys in PATTERNS.values()
    for parts in product(*(SIGNATURES[k] for k in keys))
}


@dataclass(frozen=True, slots=True)
class Profile:
    signature: str
    positive_ticks: int
    negative_ticks: int
    delta: float | None


def _samples(key, trace):
    unit = {"meter": "L/min", "supply": "kPa", "load": "kPa", "valve": "%"}[key]
    for tick, evidence in trace:
        items = [row for row in evidence if row.feature == f"r_{key}"]
        if (
            len(items) != 1
            or items[0].unit != unit
            or (key != "valve" and not items[0].observable)
        ):
            yield tick, None, None, False
        else:
            row = items[0]
            yield tick, row.value, row.bound, row.observable


def _signature(key, window, runs):
    if not window.complete or window.longest_opportunity < DWELL_SAMPLES:
        return "UNKNOWN"
    if not runs:
        return "ABSENT"
    if key == "valve":
        # Motion alone does not distinguish sticking from a slow actuator.
        return "TRACKING"
    if key == "supply":
        reversals = sum(a.sign != b.sign for a, b in pairwise(runs))
        if reversals >= 2:
            return "ALTERNATING"
    if len(runs) != 1:
        return "UNKNOWN"
    run = runs[0]
    if key == "load":
        return "LOAD_HIGH" if run.sign > 0 else "LOAD_LOW"
    shape = run.shape(HERTZ)
    if key == "supply":
        return "DROP" if shape == "FLAT" and run.sign < 0 else "UNKNOWN"
    if shape == "FLAT":
        # A weak ramp entering the band can look flat within measurement error.
        if min(map(abs, run.values)) <= 2 * run.bound:
            return "UNKNOWN"
        return "OFFSET_HIGH" if run.sign > 0 else "OFFSET_LOW"
    if shape == "RAMP":
        return "RAMP_UP" if run.sign > 0 else "RAMP_DOWN"
    return "UNKNOWN"


def describe(key, trace):
    """Never use warmup counts to increase support inside this frozen window."""
    window = summarize(_samples(key, trace))
    runs = [run for run in window.excursions if run.length >= DWELL_SAMPLES]
    signature = _signature(key, window, runs)
    delta = (
        max(runs, key=lambda run: run.length).delta if key == "meter" and runs else None
    )
    return Profile(signature, window.longest(1), window.longest(-1), delta)


def _projection(signature, mode):
    if mode == "binary" and signature != "ABSENT":
        return "PRESENT"
    if mode == "direction":
        return {
            "OFFSET_HIGH": "UP",
            "RAMP_UP": "UP",
            "OFFSET_LOW": "DOWN",
            "RAMP_DOWN": "DOWN",
        }.get(signature, signature)
    return signature


def resolve(signatures, mode):
    """Resolve keys projected at the requested resolution, without finer evidence."""
    if mode not in ("binary", "direction", "temporal"):
        raise ValueError("Unsupported evidence mode")
    if set(signatures) != set(ORDER) or "UNKNOWN" in signatures.values():
        return None
    matches = [
        name
        for name, expected in PROFILES.items()
        if all(signatures[k] == _projection(expected[k], mode) for k in ORDER)
    ]
    return matches[0] if len(matches) == 1 else None
