from types import SimpleNamespace

import pytest

from aegis.flow_residuals import Residual, ResidualAssessment
from scripts import benchmark_equipment_residuals as bench


def sample(*candidates, state="SUPPORTED"):
    return SimpleNamespace(state=state, candidates=candidates)


def test_first_support_is_not_simultaneous_support_or_a_clean_episode():
    trace = [
        sample(state="NO_RESIDUAL"),
        sample(bench.SUPPLY),
        sample(bench.METER),
        sample(bench.SUPPLY, bench.METER, state="MULTIPLE"),
        sample(bench.LOAD),
    ]
    score = bench.score_episode(trace, (bench.SUPPLY, bench.METER))
    assert score["firstCandidates"] == [bench.SUPPLY]
    assert score["firstSupportTicks"] == {
        bench.SUPPLY: 1,
        bench.METER: 2,
        bench.LOAD: 4,
    }
    assert score["firstExactTick"] == 3
    assert score["unexpected"] == [bench.LOAD]
    assert score["missed"] == []
    assert score["states"]["NO_RESIDUAL"] == 1
    assert (
        bench.score_episode(trace[:3], (bench.SUPPLY, bench.METER))["firstExactTick"]
        is None
    )


def test_withholding_is_a_miss_only_for_observable_targets():
    trace = [sample(state="UNKNOWN")]
    assert bench.score_episode(trace, (bench.METER,))["missed"] == [bench.METER]
    unobservable = bench.score_episode(trace, ())
    assert unobservable["firstExactTick"] is None
    assert unobservable["firstCandidates"] == []
    assert unobservable["missed"] == []
    assert unobservable["candidateTicks"] == 0


def test_snapshot_uses_exact_then_first_support_then_last_valid_evidence():
    residual = Residual("r_meter", -1.1, "L/min", 0.035001, 6, True)
    normal = ResidualAssessment(
        "UNEXCITED", "INSUFFICIENT_COMMAND_MOTION", evidence=(residual,)
    )
    conflict = ResidualAssessment("COMPETING", "CONFLICTING_EVIDENCE")
    first = ResidualAssessment(
        "SUPPORTED", "PERSISTENT_RESIDUAL", (bench.METER,), (residual,)
    )
    both = ResidualAssessment(
        "MULTIPLE", "PERSISTENT_RESIDUAL", (bench.SUPPLY, bench.METER), (residual,)
    )
    expected = (bench.METER, bench.SUPPLY)
    for trace, index in [
        ([normal, first, both, conflict], 2),
        ([normal, first, conflict], 1),
        ([normal, normal, conflict], 1),
        ([conflict, conflict], 1),
    ]:
        score = bench.score_episode(trace, expected)
        snapshot = bench._snapshot(trace, score)
        assert snapshot["offsetTick"] == index
        assert snapshot["tick"] == 180 + index
        assert snapshot["state"] == trace[index].state
        assert snapshot["candidates"] == sorted(trace[index].candidates)
        if snapshot["state"] == "COMPETING":
            assert snapshot["evidence"] == []
        else:
            assert snapshot["evidence"][0]["value"] == -1.1


def scenario(name):
    return next(case for case in bench.CASES if case.name == name)


def test_predeclared_labels_include_both_physical_disturbances():
    assert set(bench.EXPECTED) == {c.name for c in bench.CASES}
    for name in ("valve-lag", "valve-stiction"):
        assert set(bench.EXPECTED[name]) == {bench.VALVE, bench.LOAD}
    assert set(bench.EXPECTED["pressure-and-sensor"]) == {bench.SUPPLY, bench.METER}


def test_missing_unexcited_and_approved_change_have_distinct_denominators():
    names = (
        "sensor-missing",
        "valve-lag-unexcited",
        "normal-setpoint-up",
        "setpoint-and-bias",
    )
    cases = tuple(scenario(name) for name in names)
    report = bench.build_report(cases, (1701,))
    assert report == bench.build_report(cases, (1701,))
    assert report["fieldMode"] == "SHADOW" and report["promotionEligible"] is False
    assert report["summary"]["targetRuns"] == 1
    assert report["summary"]["normalRuns"] == 1
    assert report["summary"]["normalCandidateTicks"] == 0
    missing, quiet, normal, mixed = report["runs"]
    assert missing["preview"]["startTick"] == 120
    assert missing["preview"]["stepTicks"] == 6
    assert len(missing["preview"]["primary"]) == 80
    assert missing["preview"]["primary"][10:] == [None] * 70
    assert all(value is not None for value in missing["preview"]["reference"])
    assert mixed["preview"]["target"][9] != mixed["preview"]["target"][10]
    assert all(
        len(mixed["preview"][key]) == 80 for key in ("target", "reference", "primary")
    )
    assert missing["group"] == "MISSING"
    assert missing["states"] == {"UNKNOWN": 420}
    assert missing["snapshot"]["evidence"] == []
    assert missing["snapshot"]["tick"] == 599
    assert quiet["group"] == "UNEXCITED"
    assert quiet["commandSpanPct"] == 0
    assert quiet["candidateTicks"] == 0
    assert normal["candidateTicks"] == 0
    assert mixed["expected"] == [bench.METER]
    assert mixed["firstExactTick"] is not None
    assert mixed["snapshot"]["candidates"] == [bench.METER]
    assert {item["feature"] for item in mixed["snapshot"]["evidence"]} == {
        "r_meter",
        "r_supply",
        "r_load",
        "r_valve",
    }


def test_duplicate_seeds_cannot_inflate_denominator():
    with pytest.raises(ValueError):
        bench.build_report((scenario("sensor-bias"),), (1701, 1701))
