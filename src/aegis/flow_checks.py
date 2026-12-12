"""Read-only inspection order for a single frozen SHADOW replay window.

No observations, incident labels, equipment endpoints or action objects enter
the ranking. A match is only a pattern in the lab catalogue, never a cause.
"""

from dataclasses import dataclass

REVISION = "LAB-FLOW-01/1"


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    label: str
    purpose: str
    source: str
    unit: str
    cost: int
    wait_seconds: int
    revision: str = REVISION


# Synthetic review effort and waiting budgets, not measurements of operators.
CHECKS = (
    Check(
        "meter",
        "유량계 대조",
        "주계와 기준계 차이가 허용 오차를 계속 넘었는지 확인합니다.",
        "주계 · 기준 유량",
        "L/min",
        1,
        2,
    ),
    Check(
        "supply",
        "공급압 대조",
        "기준 유량에서 예상한 공급압과 측정값을 비교합니다.",
        "공급압 · 기준 유량",
        "kPa",
        2,
        3,
    ),
    Check(
        "load",
        "하류 부하 대조",
        "같은 유량에서 하류 압력이 기준 부하식을 벗어났는지 확인합니다.",
        "하류 압력 · 기준 유량",
        "kPa",
        2,
        4,
    ),
    Check(
        "valve",
        "밸브 응답 대조",
        "기록된 자연 명령 변화 뒤 피드백과 예상 위치를 비교합니다.",
        "밸브 명령 · 위치 피드백",
        "%p",
        3,
        5,
    ),
)
ORDER = tuple(check.id for check in CHECKS)
# Meter, supply and load residuals all depend on the same reference.
SOURCES = {
    "meter": {"primary", "reference"},
    "supply": {"supply", "reference"},
    "load": {"downstream", "reference"},
    "valve": {"command", "feedback"},
}
PATTERNS = {
    "NONE": (),
    "M": ("meter",),
    "S": ("supply",),
    "L": ("load",),
    "V": ("valve",),
    "MS": ("meter", "supply"),
    "LV": ("load", "valve"),
}
OUTCOMES = {"PRESENT": "1", "ABSENT": "0", "UNKNOWN": "?"}


@dataclass(frozen=True, slots=True)
class Access:
    revision: str
    readable: bool
    approved: bool
    quality_ok: bool
    expires_tick: int
    source: str
    role: str


@dataclass(frozen=True, slots=True)
class Choice:
    id: str
    present: int
    absent: int


@dataclass(frozen=True, slots=True)
class Review:
    state: str
    candidates: tuple[str, ...]
    choices: tuple[Choice, ...]


def start_review(access: dict[str, Access], *, tick: int, mode="SHADOW") -> str:
    """Freeze eligibility at the replay cutoff. Never open a missing record."""

    def eligible(check):
        grant = access.get(check.id)
        return (
            mode == "SHADOW"
            and isinstance(grant, Access)
            and grant.role == "LAB_REVIEWER"
            and grant.revision == check.revision
            and grant.source == check.source
            and grant.approved is True
            and grant.readable is True
            and grant.quality_ok is True
            and type(tick) is int
            and type(grant.expires_tick) is int
            and 0 <= tick < grant.expires_tick
        )

    return "".join("-" if eligible(check) else "?" for check in CHECKS)


def inspect_state(key: str) -> Review:
    """Use only revealed responses. '?' never serves as negative evidence."""
    if (
        not isinstance(key, str)
        or len(key) != len(ORDER)
        or not set(key) <= set("-?01")
    ):
        raise ValueError("Invalid inspection state")
    answered = {
        check_id: result == "1"
        for check_id, result in zip(ORDER, key, strict=True)
        if result in "01"
    }
    candidates = tuple(
        name
        for name, pattern in PATTERNS.items()
        if all(
            (check_id in pattern) == present for check_id, present in answered.items()
        )
    )
    used = set().union(*(SOURCES[check_id] for check_id in answered))
    ranked = []
    for check, result in zip(CHECKS, key, strict=True):
        if result != "-":
            continue
        present = sum(check.id in PATTERNS[name] for name in candidates)
        absent = len(candidates) - present
        if not present or not absent:
            continue
        priority = (
            max(present, absent),
            bool(used & SOURCES[check.id]),
            check.cost,
            check.wait_seconds,
            check.id,
        )
        ranked.append((priority, Choice(check.id, present, absent)))
    if not candidates:
        state = "CONFLICT"
    elif len(candidates) == 1:
        state = "MATCH"
    elif ranked:
        state = "NEXT"
    else:
        state = "AMBIGUOUS"
    return Review(state, candidates, tuple(choice for _, choice in sorted(ranked)))


def audit(key: str, read) -> str:
    """Try to falsify a stopped review using only unopened, eligible records."""
    if inspect_state(key).state not in ("MATCH", "AMBIGUOUS"):
        return key
    values = list(key)
    for index, name in enumerate(ORDER):
        if values[index] == "-":
            values[index] = OUTCOMES.get(read(name), "?")
    return "".join(values)


def advance(key: str, check_id: str, outcome: str) -> str:
    """Charge one attempt, even on nonresponse. The record cannot be reopened."""
    if not isinstance(outcome, str) or outcome not in OUTCOMES:
        raise ValueError("Invalid inspection outcome")
    if not any(choice.id == check_id for choice in inspect_state(key).choices):
        raise ValueError("Unavailable, repeated or uninformative inspection")
    i = ORDER.index(check_id)
    return key[:i] + OUTCOMES[outcome] + key[i + 1 :]
