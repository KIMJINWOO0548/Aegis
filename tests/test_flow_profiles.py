"""Temporal evidence must not create confidence from missing/unrelated samples."""

import math

import pytest

from aegis import flow_profiles as profiles
from aegis.flow_residuals import Residual


def rows(values, *, key="meter", inactive=()):
    return [
        (
            t,
            (
                Residual(
                    "r_" + key,
                    value,
                    "L/min" if key == "meter" else "kPa",
                    0.04,
                    999,
                    t not in inactive,
                ),
            ),
        )
        for t, value in enumerate(values)
    ]


@pytest.mark.parametrize("sign", [-1, 1])
def test_delay_or_duration_alone_cannot_turn_an_offset_into_a_ramp(sign):
    rising = profiles.describe(
        "meter", rows([0.0] * 15 + [sign * i / 60 for i in range(180)])
    )
    flat = profiles.describe("meter", rows([0.0] * 18 + [sign * 0.8] * 177))
    assert rising.signature == ("RAMP_UP" if sign == 1 else "RAMP_DOWN")
    assert flat.signature == ("OFFSET_HIGH" if sign == 1 else "OFFSET_LOW")
    assert rising.positive_ticks == flat.positive_ticks
    assert rising.negative_ticks == flat.negative_ticks
    assert rising.delta == pytest.approx(sign * 176 / 60)
    assert flat.delta == 0


def test_reversals_must_be_sustained_and_repeated():
    profile = profiles.describe(
        "supply", rows([2] * 30 + [-2] * 30 + [2] * 30, key="supply")
    )
    assert (profile.signature, profile.positive_ticks, profile.negative_ticks) == (
        "ALTERNATING",
        30,
        30,
    )
    for values in ([2] * 30 + [-2] * 30, [-2] * 35 + [2] * 5 + [-2] * 35):
        assert (
            profiles.describe("supply", rows(values, key="supply")).signature
            == "UNKNOWN"
        )
    assert profiles.describe("meter", rows([1] * 90 + [-1] * 90)).signature == "UNKNOWN"


@pytest.mark.parametrize("sign", [-1, 1])
def test_low_margin_drift_inside_two_error_bounds_is_not_a_steady_offset(sign):
    values = [sign * (0.041 + i * 0.0005) for i in range(120)]
    assert profiles.describe("meter", rows(values)).signature == "UNKNOWN"


def test_non_linear_step_and_short_transients_do_not_get_a_specific_pattern():
    for values in ([0.5] * 90 + [2] * 90, [2] * 59, [-2] * 60 + [0] * 120 + [-2] * 60):
        assert profiles.describe("meter", rows(values)).signature == "UNKNOWN"


def test_discontinuity_or_absent_feature_never_bridges_a_streak():
    sample = rows([1] * 11)
    profile = profiles.describe("meter", sample[:5] + [(5, ())] + sample[6:])
    assert profile.signature == "UNKNOWN"
    assert profile.positive_ticks == 5
    assert profiles.describe("meter", sample[:5] + sample[6:]).signature == "UNKNOWN"
    assert (
        profiles.describe("meter", rows([1.0] * 180, inactive=(61,))).signature
        == "UNKNOWN"
    )


@pytest.mark.parametrize("bad", [True, math.nan, math.inf, -math.inf])
def test_invalid_or_duplicate_input_is_not_negative_evidence(bad):
    sample = rows([0.0] * 120 + [bad])
    assert profiles.describe("meter", sample).signature == "UNKNOWN"
    trace = rows([0.0] * 120)
    trace[0] = (0, trace[0][1] * 2)
    assert profiles.describe("meter", trace).signature == "UNKNOWN"


def test_binary_overlap_and_no_response_are_preserved():
    reading = {
        "meter": "OFFSET_HIGH",
        "supply": "DROP",
        "valve": "ABSENT",
        "load": "ABSENT",
    }
    assert (
        profiles.resolve(dict(reading, meter="PRESENT", supply="PRESENT"), "binary")
        is None
    )
    assert profiles.resolve(reading, "temporal") == "OFFSET_HIGH+DROP"
    assert profiles.resolve(dict(reading, supply="UNKNOWN"), "temporal") is None
    assert profiles.resolve(dict(reading, load="LOAD_HIGH"), "temporal") is None
    assert profiles.resolve({"meter": "OFFSET_HIGH"}, "temporal") is None
    assert (
        profiles.resolve(dict(reading, meter="UP", supply="ABSENT"), "direction")
        is None
    )
    assert profiles.resolve(dict(reading, meter="ABSENT"), "direction") == "DROP"
    with pytest.raises(ValueError):
        profiles.resolve(reading, "raw")


def test_unexcited_valve_and_sign_disagreement_must_not_be_inferred_from_magnitude():
    no_motion = rows([0.0] * 120, key="valve", inactive=range(120))
    assert profiles.describe("valve", no_motion).signature == "UNKNOWN"
    assert profiles.describe("meter", rows([0.0] * 60)).signature == "ABSENT"
