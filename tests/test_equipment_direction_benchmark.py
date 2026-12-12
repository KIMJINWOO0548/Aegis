import json

import pytest

from scripts import benchmark_equipment_direction as bench


def test_event_needs_a_continuous_half_second_outside_tolerance():
    trace = [0.26] * 30 + [0.25] + [-0.26] * 151
    result = bench.score_event(trace, ["BELOW"] * len(trace))
    assert result["confirmedIndex"] == 61
    assert result["expected"] == "BELOW"
    assert result["outcome"] == "CORRECT"
    assert result["delayTicks"] == 0
    assert bench.score_event([0.26] * 30, ["ABOVE"] * 30)["outcome"] == "NO_EVENT"
    assert bench.score_event([0.26] * 150, ["ABOVE"] * 150)["outcome"] == "INCOMPLETE"


@pytest.mark.parametrize(("delay", "outcome"), [(120, "CORRECT"), (121, "MISSED")])
def test_two_second_deadline_is_inclusive(delay, outcome):
    guesses = ["UNKNOWN"] * 152
    guesses[30 + delay] = "ABOVE"
    score = bench.score_event([0.3] * 152, guesses)
    assert score["outcome"] == outcome
    assert score["delayTicks"] == (delay if delay <= 120 else None)


def test_opposite_even_after_a_correct_call_blocks_success():
    guesses = ["ABOVE"] * 151
    guesses[-1] = "BELOW"
    assert bench.score_event([0.4] * 151, guesses)["outcome"] == "OPPOSITE"
    assert bench.score_event([0.4] * 151, ["UNKNOWN"] * 151)["outcome"] == "MISSED"
    assert bench.score_event([0.4] * 150 + [-0.4], guesses)["outcome"] == "TRANSITION"


def test_in_band_does_not_count_as_success_or_connect_separate_events():
    errors = [-0.3] * 31 + [0.0] + [-0.3] * 119
    guesses = ["IN_BAND"] * 32 + ["BELOW"] * 119
    assert bench.score_event(errors, guesses)["outcome"] == "MISSED"
    with pytest.raises(ValueError):
        bench.score_event(errors, guesses[:-1])


def case(name):
    return next(c for c in bench.CASES if c.name == name)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), True])
def test_invalid_truth_cannot_be_scored(invalid):
    with pytest.raises(ValueError):
        bench.score_event([invalid] * 151, ["BELOW"] * 151)


def test_missing_or_delayed_approval_cannot_be_inferred_from_setpoint():
    change = case("normal-setpoint-up")
    _, absent = bench._replay(change, 1701, approvals=())
    assert {x.reason for x in absent["all"]} == {"UNVERIFIED_CONTEXT"}
    onset = bench.v3.ONSET
    approved = bench.Approval(onset, 11, known_tick=onset + 10)
    _, late = bench._replay(change, 1701, approvals=(approved,))
    assert all(x.direction == "UNKNOWN" for x in late["all"][:10])
    assert late["all"][10].reason == "APPROVED_TRANSITION"
    assert late["all"][180].reason == "CONSISTENT"


def test_drift_is_decidable_only_with_both_new_channels():
    report = bench.build_report((case("sensor-drift"),), (1701,))
    assert report["fieldMode"] == "SHADOW"
    assert report["promotionEligible"] is False
    assert report["gate"] == "INCONCLUSIVE"
    arms = report["cases"]["sensor-drift"]
    assert set(arms) == {"primary", "primary+downstream", "primary+reference", "all"}
    for key, results in arms.items():
        assert results["eligible"] == 1
        assert results["oppositeTicks"] == 0
        assert results["correct"] == int(key == "all")
        assert results["tailCorrectDeviationTicks"] == (60 if key == "all" else 0)
    assert arms["all"]["falseInBandTicks"] == 0
    assert arms["all"]["reasons"]["REFERENCE_CORROBORATED"] > 0


def test_missing_is_not_normal_and_normal_transition_is_not_a_fault():
    cases = (case("sensor-missing"), case("normal-steady"), case("normal-setpoint-up"))
    report = bench.build_report(cases, (1701,))["cases"]
    missing = report["sensor-missing"]["all"]
    assert missing["decidedTicks"] == 0
    assert missing["reasons"] == {"INVALID_READING": 420}
    normal = report["normal-steady"]["all"]
    assert normal["decidedTicks"] == normal["ticks"] == 420
    assert normal["falseDeviationTicks"] == 0
    transition = report["normal-setpoint-up"]["all"]
    assert transition["eligible"] == 0
    assert transition["outcomes"] == {"NORMAL": 1}
    assert transition["reasons"]["APPROVED_TRANSITION"] > 0


def test_same_report_replays_and_output_is_exclusive(tmp_path):
    cases = (case("downstream-load"),)
    report = bench.build_report(cases, (2897,))
    assert report == bench.build_report(cases, (2897,))
    assert report["cases"]["downstream-load"]["all"]["reasons"]["LOAD_RESIDUAL"] > 0
    path = tmp_path / "results.json"
    bench.write_report(path, report)
    with pytest.raises(FileExistsError):
        bench.write_report(path, {})
    assert json.loads(path.read_bytes()) == report
