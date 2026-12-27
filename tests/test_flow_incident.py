"""An unrelated but healthy signal must never clear a different incident."""

from dataclasses import replace

import pytest

from aegis.flow_incident import FollowUp, Incident, Intervention, assess_incident
from aegis.flow_recovery import (
    DEADLINE_TICKS,
    STABLE_TICKS,
    Context,
    Evidence,
    Window,
    assess_recovery,
)

CONTEXT = Context("AUTO", "R1", "NOMINAL", 10.0)
EVENT = Incident("unit-1", "run-1", "event-1", "a" * 64, 600, CONTEXT)
WORK = Intervention(EVENT, "visit-1", 600, confirmed=True)


def observation(**changes):
    windows = tuple(
        Window(str(i), i * 6000, CONTEXT, (10.0,) * STABLE_TICKS) for i in range(4)
    )
    evidence = Evidence(
        CONTEXT,
        windows[0],
        windows[1:],
        observed_until_tick=DEADLINE_TICKS,
        action_confirmed=True,
        measurement_independent=True,
        control_normal=True,
        cause_cleared=True,
        product_ok=True,
        neighbors_ok=True,
    )
    return FollowUp(EVENT, "visit-1", 600, replace(evidence, **changes))


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, "VERIFIED"),
        ({"recurrence_ticks": (75600,)}, "RECURRENT"),
        ({"observed_until_tick": DEADLINE_TICKS - 1}, "INCONCLUSIVE"),
        ({"measurement_independent": False}, "INCONCLUSIVE"),
        ({"action_confirmed": False}, "INCONCLUSIVE"),
    ],
)
def test_link_is_distinct_from_recovery(changes, state):
    after = observation(**changes)
    result = assess_incident(EVENT, (WORK,), (after,))
    assert result.blocked_reason is None
    assert result.assessment == assess_recovery(after.evidence)
    assert result.assessment.state == state


@pytest.mark.parametrize("side", ["work", "observation"])
@pytest.mark.parametrize(
    "change",
    [
        {"asset_id": "unit-2"},
        {"run_id": "run-2"},
        {"incident_id": "event-2"},
        {"window_sha256": "b" * 64},
        {"end_tick_exclusive": 599},
        {"context": replace(CONTEXT, load_band="HIGH")},
    ],
)
def test_a_verified_trace_does_not_transfer_to_another_incident(side, change):
    after = observation()
    assert assess_recovery(after.evidence).state == "VERIFIED"
    other = replace(EVENT, **change)
    work = replace(WORK, incident=other) if side == "work" else WORK
    if side == "observation":
        after = replace(after, incident=other)
    result = assess_incident(EVENT, (work,), (after,))
    assert result.blocked_reason == "INCIDENT_MISMATCH"
    assert result.assessment is None


@pytest.mark.parametrize(
    ("work", "after", "reason"),
    [
        ((), (observation(),), "WORK_COUNT"),
        ((WORK, WORK), (observation(),), "WORK_COUNT"),
        ((WORK,), (), "FOLLOWUP_COUNT"),
        (
            (WORK,),
            (observation(), observation(recurrence_ticks=(1,))),
            "FOLLOWUP_COUNT",
        ),
        ((replace(WORK, confirmed=False),), (observation(),), "UNCONFIRMED_WORK"),
        ((replace(WORK, confirmed=1),), (observation(),), "UNCONFIRMED_WORK"),
        (
            (replace(WORK, completed_tick=599),),
            (replace(observation(), origin_tick=599),),
            "WORK_TIME",
        ),
        ((WORK,), (replace(observation(), origin_tick=601),), "WORK_MISMATCH"),
        ((WORK,), (replace(observation(), origin_tick=600.0),), "WORK_MISMATCH"),
        ((WORK,), (replace(observation(), work_id="visit-2"),), "WORK_MISMATCH"),
        (
            (WORK,),
            (observation(context=replace(CONTEXT, recipe="R2")),),
            "CONTEXT_MISMATCH",
        ),
    ],
)
def test_missing_duplicate_or_conflicting_sources_cannot_be_selected(
    work, after, reason
):
    result = assess_incident(EVENT, work, after)
    assert result.blocked_reason == reason
    assert result.assessment is None


@pytest.mark.parametrize(
    "change",
    [
        {"asset_id": " "},
        {"run_id": "run-1 "},
        {"incident_id": ""},
        {"window_sha256": "g" * 64},
        {"end_tick_exclusive": True},
        {"end_tick_exclusive": 0},
    ],
)
def test_consistently_invalid_identifiers_still_block_review(change):
    event = replace(EVENT, **change)
    result = assess_incident(
        event,
        (replace(WORK, incident=event),),
        (replace(observation(), incident=event),),
    )
    assert result.blocked_reason == "INVALID_INCIDENT"
    assert result.assessment is None
