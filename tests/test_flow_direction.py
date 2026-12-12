from dataclasses import replace

import pytest

from aegis.flow_direction import FlowFrame, Reading, assess_direction


def reading(value, source, unit="L/min"):
    return Reading(value, unit, source, tick=100, quality="GOOD", calibrated=True)


def frame(main=9.0, reference=11.0, pressure=126.8):
    return FlowFrame(
        tick=100,
        target_lpm=10.0,
        primary=reading(main, "meter-a"),
        reference=reading(reference, "meter-b"),
        downstream=reading(pressure, "pressure-c", "kPa"),
        reference_bound_verified=True,
    )


def test_same_observation_cannot_distinguish_bias_from_low_flow():
    basic = replace(frame(), reference=None, downstream=None)
    result = assess_direction(basic)
    assert result.direction == "UNKNOWN"
    assert result.reason == "NEED_REFERENCE"
    assert result.next_check == "VERIFY_REFERENCE"
    assert result.primary_error_lpm == -1.0
    assert (
        assess_direction(replace(basic, downstream=frame().downstream)).direction
        == "UNKNOWN"
    )


def test_disagreement_requires_independent_corroboration():
    pair = assess_direction(replace(frame(), downstream=None))
    assert pair.direction == "UNKNOWN"
    assert pair.next_check == "CHECK_DOWNSTREAM"
    assert pair.reason == "METER_CONFLICT"
    result = assess_direction(frame())
    assert result.direction == "ABOVE"
    assert result.reason == "REFERENCE_CORROBORATED"
    assert result.next_check == "VERIFY_METERS"
    assert result.reference_error_lpm == 1.0
    assert result.load_residual_kpa == pytest.approx(0.0)
    assert assess_direction(frame(11.0, 9.0, 94.8)).direction == "BELOW"


def test_conflicting_process_evidence_never_forces_a_direction():
    result = assess_direction(frame(9.0, 11.0, 94.8))
    assert result.direction == "UNKNOWN"
    assert result.reason == "CONFLICTING_EVIDENCE"


def test_pressure_alone_cannot_exclude_a_reference_fault_and_changed_load():
    # The same pressure fits actual 11 at nominal load or actual 9 at a higher load.
    assert 30 + 0.8 * 11**2 == pytest.approx(30 + (96.8 / 81) * 9**2)
    sample = frame()
    unverified = FlowFrame(
        sample.tick, 10, sample.primary, sample.reference, sample.downstream
    )
    result = assess_direction(unverified)
    assert result.direction == "UNKNOWN"
    assert result.reason == "UNVERIFIED_REFERENCE_BOUND"
    assert result.next_check == "VERIFY_REFERENCE"


def test_both_meters_fit_pressure_despite_disagreement():
    result = assess_direction(frame(9.00, 9.04, 30 + 0.8 * 9.02**2))
    assert result.reason == "CONFLICTING_EVIDENCE"
    assert result.direction == "UNKNOWN"


def test_agreed_flow_with_excess_load_is_distinct_from_a_meter_conflict():
    result = assess_direction(frame(9.0, 9.01, 150.0))
    assert result.direction == "BELOW"
    assert result.next_check == "REVIEW_LOAD"
    assert result.reason == "LOAD_RESIDUAL"
    assert result.load_residual_kpa > 50


@pytest.mark.parametrize("measured", [9.75, 9.76, 10.24, 10.25, 10.26])
def test_reference_uncertainty_straddles_tolerance_boundary(measured):
    result = assess_direction(replace(frame(measured, measured), downstream=None))
    assert result.direction == "UNKNOWN"
    assert result.reason == "UNCERTAIN_BOUNDARY"


def test_normal_and_verified_transition_are_separate_from_missing_context():
    base = frame(10, 10, 110)
    result = assess_direction(base)
    assert result.direction == "IN_BAND"
    assert result.reason == "CONSISTENT"
    assert (
        assess_direction(replace(base, transition="APPROVED")).reason
        == "APPROVED_TRANSITION"
    )
    assert (
        assess_direction(replace(base, transition="UNVERIFIED")).direction == "UNKNOWN"
    )


@pytest.mark.parametrize(
    ("field", "changes"),
    [
        ("reference", {"source": "meter-a"}),
        ("reference", {"source": " METER-A "}),
        ("reference", {"source": " "}),
        ("downstream", {"source": "meter-b"}),
        ("downstream", {"source": "meter-a"}),
        ("reference", {"quality": "BAD"}),
        ("reference", {"quality": "STALE"}),
        ("reference", {"calibrated": False}),
        ("downstream", {"calibrated": False}),
        ("reference", {"tick": 99}),
        ("downstream", {"tick": 101}),
        ("primary", {"quality": "MISSING", "value": None}),
        ("primary", {"value": True}),
        ("primary", {"unit": "kPa"}),
        ("reference", {"value": float("nan")}),
        ("reference", {"value": -1}),
        ("downstream", {"value": float("inf")}),
        ("downstream", {"unit": "L/min"}),
    ],
)
def test_invalid_or_dependent_evidence_is_withheld(field, changes):
    base = frame()
    bad = replace(getattr(base, field), **changes)
    assert assess_direction(replace(base, **{field: bad})).direction == "UNKNOWN"


@pytest.mark.parametrize("target", [None, float("inf"), 0, True])
def test_invalid_target_does_not_produce_a_direction(target):
    assert assess_direction(replace(frame(), target_lpm=target)).direction == "UNKNOWN"
