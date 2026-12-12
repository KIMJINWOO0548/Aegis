"""No actuation. One independent latent meter fault unless stated otherwise."""

from dataclasses import replace
from itertools import product

import pytest

from aegis.flow_consensus import assess_consensus
from aegis.flow_direction import FlowFrame, Reading


def meter(value, source="witness"):
    return Reading(value, "L/min", source, 123, "GOOD", True)


def frame(primary, reference):
    return FlowFrame(
        123,
        10.0,
        meter(primary, "main"),
        meter(reference, "ref"),
        downstream=Reading(126.8, "kPa", "pressure", 123, "GOOD", True),
        reference_bound_verified=True,
    )


def test_pressure_cannot_break_a_two_meter_tie_under_variable_load():
    data = frame(9, 11)
    result = assess_consensus(data)
    assert result.direction == "UNKNOWN"
    assert result.reason == "AMBIGUOUS_DIRECTION"
    assert result.next_check == "CHECK_INDEPENDENT_FLOW"
    assert result.lower_lpm == pytest.approx(8.985, abs=1e-6)
    assert result.upper_lpm == pytest.approx(11.02)
    assert result == assess_consensus(replace(data, downstream=None))
    assert assess_consensus(data, meter(11)).direction == "ABOVE"
    assert assess_consensus(data, meter(9)).direction == "BELOW"


@pytest.mark.parametrize(
    "value,expected", [(9, "BELOW"), (10, "IN_BAND"), (11, "ABOVE")]
)
def test_loss_of_third_channel_preserves_agreeing_direction_with_one_possible_fault(
    value, expected
):
    result = assess_consensus(frame(value, value + 0.05))
    assert result.direction == expected
    assert result.lower_lpm <= value <= result.upper_lpm
    assert result.next_check == "VERIFY_METERS"


@pytest.mark.parametrize("sign", [-1, 1])
def test_every_feasible_pair_matters_at_the_tolerance_boundary(sign):
    data = frame(10 + sign * 0.23, 10 + sign * 0.25)
    result = assess_consensus(data, meter(10 + sign * 0.27))
    assert result.direction == "UNKNOWN"
    boundary = 10 + sign * 0.25
    assert result.lower_lpm < boundary < result.upper_lpm


def test_no_matching_pair_means_model_violation_even_if_signs_agree():
    result = assess_consensus(frame(11, 12), meter(13))
    assert result.direction == "UNKNOWN"
    assert result.reason == "NO_FEASIBLE_INTERVAL"
    assert result.lower_lpm is result.upper_lpm is None


def test_relaxing_fault_assumption_reveals_common_mode_ambiguity():
    # Identical inputs can be +0.4 with a bad main or -0.4 with two bad meters.
    data, third = frame(9.6, 10.4), meter(10.4)
    assert assess_consensus(data, third).direction == "ABOVE"
    wider = assess_consensus(data, third, max_faults=2)
    assert wider.direction == "UNKNOWN"
    assert wider.lower_lpm <= 9.6 and wider.upper_lpm >= 10.4
    assert assess_consensus(data, max_faults=2).direction == "UNKNOWN"


@pytest.mark.parametrize(
    "changes",
    [
        {"source": " REF "},
        {"source": "pressure"},
        {"source": ""},
        {"tick": 122},
        {"tick": 124},
        {"quality": "MISSING"},
        {"value": float("nan")},
        {"value": True},
        {"calibrated": False},
        {"unit": "kPa"},
        {"value": -1},
    ],
)
def test_invalid_third_channel_is_never_silently_removed(changes):
    result = assess_consensus(frame(11, 11), replace(meter(11), **changes))
    assert result.direction == "UNKNOWN"
    assert result.lower_lpm is None


@pytest.mark.parametrize(
    "changes",
    [
        {"reference_bound_verified": False},
        {"transition": "UNVERIFIED"},
        {"tick": True},
        {"target_lpm": float("inf")},
        {"reference": None},
        {"primary": meter(11, "ref")},
        {"primary": meter(None, "main")},
    ],
)
def test_bad_context_does_not_use_majority_vote(changes):
    result = assess_consensus(replace(frame(11, 11), **changes), meter(11))
    assert result.direction == "UNKNOWN"


@pytest.mark.parametrize("faults", [True, -1, 0, 1.5, 3])
def test_invalid_model_is_rejected(faults):
    with pytest.raises(ValueError):
        assess_consensus(frame(10, 10), meter(10), max_faults=faults)


def test_extreme_errors_keep_truth_in_bounds_for_any_one_fault_location():
    # Sweep both endpoints of every sensor's error bound, including rounding
    # and crossings of both tolerance edges. Never reward abstention alone.
    for actual, failed, bias, signs in product(
        (0, 8, 9.74, 9.75, 9.76, 10, 10.24, 10.25, 10.26, 12),
        range(3),
        (-1.75, 1.75),
        product((-1, 1), repeat=3),
    ):
        values = [
            max(0.0, actual + sign * bound)
            for sign, bound in zip(signs, (0.015, 0.02, 0.025), strict=True)
        ]
        values[failed] = max(0.0, actual + bias)
        result = assess_consensus(frame(*values[:2]), meter(values[2]))
        assert result.lower_lpm - 1e-9 <= actual <= result.upper_lpm + 1e-9
        expected = (
            "IN_BAND"
            if abs(actual - 10) <= 0.25
            else "BELOW"
            if actual < 10
            else "ABOVE"
        )
        assert result.direction in (expected, "UNKNOWN")
        if actual in (0, 8, 10, 12):
            assert result.direction == expected
