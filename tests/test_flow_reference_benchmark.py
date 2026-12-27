"""Paired, offline sensitivity checks. No control or production inputs."""

import json
from dataclasses import replace

import pytest

from scripts import benchmark_flow_reference as lab


@pytest.fixture(scope="module")
def data():
    case = next(case for case in lab.replay.CASES if case.name == "valve-lag")
    return lab.record(case, 1701)


def test_only_the_reference_changes_and_only_after_warmup(data):
    original, alternate, truth = data
    assert len(alternate) == len(original) == len(truth) == 600
    assert all(
        a.frame.reference.source != b.frame.reference.source
        for a, b in zip(original, alternate)
    )
    assert all(
        abs(s.frame.reference.value - v) <= 0.02 + 1e-9
        for s, v in zip(alternate, truth)
    )
    assert any(
        a.frame.reference.value != b.frame.reference.value
        for a, b in zip(original, alternate)
    )
    for arm in lab.REF_CASES:
        changed = lab.perturb(alternate, arm)
        assert changed[:180] == alternate[:180]
        for s, c in zip(alternate, changed, strict=True):
            assert replace(c, frame=replace(c.frame, reference=s.frame.reference)) == s
    with pytest.raises(ValueError):
        lab.perturb(alternate, "unknown")


def test_one_missing_tick_is_not_an_absent_symptom(data):
    _, alternate, _ = data
    altered = lab.perturb(alternate, "one-bad")
    assert [s.frame.tick for s in altered if s.frame.reference.quality != "GOOD"] == [
        390
    ]
    result = lab.evaluate(altered)
    assert result.raw["valve"].outcome == "PRESENT"
    assert result.features["valve"].signature == "UNKNOWN"
    assert result.profile is None
    assert result.isolated == "TRACKING"
    assert result.available[390 - 180] is None


def test_channel_rename_does_not_change_a_measurement(data):
    _, alternate, _ = data
    renamed = lab.perturb(alternate, "rename")
    assert renamed[:390] == alternate[:390]
    for new, old in zip(renamed[390:], alternate[390:], strict=True):
        assert new.frame.reference.source != old.frame.reference.source
        assert new.frame.reference.value == old.frame.reference.value
    assert lab.evaluate(renamed).available[390 - 180] is False


def test_stuck_is_fresh_and_bias_does_not_mark_the_sensor_bad(data):
    _, alternate, _ = data
    stuck = lab.perturb(alternate, "stuck")
    for sample in stuck[180:]:
        ref = sample.frame.reference
        assert ref.value == alternate[179].frame.reference.value
        assert ref.tick == sample.frame.tick
        assert ref.quality == "GOOD"
    for arm, change in (("high", 0.4), ("low", -0.4)):
        biased = lab.perturb(alternate, arm)
        for old, new in zip(alternate[180:], biased[180:], strict=True):
            ref = new.frame.reference
            assert ref.value == pytest.approx(old.frame.reference.value + change)
            assert ref.quality == "GOOD"


@pytest.mark.parametrize("arm", ["feedback-bad", "feedback-alias"])
def test_independent_valve_check_also_needs_two_valid_sources(data, arm):
    _, alternate, _ = data
    result = lab.evaluate(lab.perturb(alternate, arm))
    assert (
        result.raw["valve"].outcome
        == result.features["valve"].signature
        == result.isolated
        == "UNKNOWN"
    )
    assert result.profile is None


@pytest.mark.parametrize(
    "change",
    [
        {"tick": 389},
        {"quality": "BAD"},
        {"unit": "kPa"},
        {"calibrated": False},
        {"value": 101},
        {"source": " "},
        {"source": "renamed"},
    ],
)
def test_no_valve_conclusion_with_an_untrusted_local_reading(data, change):
    _, alternate, _ = data
    pairs = [(s.command, s.feedback) for s in alternate]
    c, f = pairs[390]
    pairs[390] = c, replace(f, **change)
    assert lab.isolated_valve(pairs) == "UNKNOWN"


def test_negative_offset_saturates_at_zero_after_the_synthetic_trip():
    case = next(c for c in lab.replay.CASES if c.name == "supply-interlock")
    _, alternate, truth = lab.record(case, 1701)
    low = lab.perturb(alternate, "low")
    assert 0 <= truth[-1] < 0.02
    assert low[-1].frame.reference.value == 0
    assert min(s.frame.reference.value for s in low) == 0
    assert lab.evaluate(low).profile is None


def test_transport_controls_have_equal_values_and_different_acquisition_ticks(data):
    _, alternate, _ = data
    stale = lab.perturb(alternate, "stale")
    hidden = lab.perturb(alternate, "restamped")
    assert stale[:180] == hidden[:180] == alternate[:180]
    for tick in range(180, 600):
        assert stale[tick].feedback == alternate[tick - 6].feedback
        assert hidden[tick].feedback.tick == tick
        assert (
            replace(
                hidden[tick], feedback=replace(hidden[tick].feedback, tick=tick - 6)
            )
            == stale[tick]
        )
    stale_review = lab.evaluate(stale)
    assert stale_review.profile is None
    assert stale_review.isolated == "UNKNOWN"


def test_in_bound_instruments_can_change_a_common_hold():
    case = next(c for c in lab.replay.CASES if c.name == "sensor-drift")
    original, alternate, truth = lab.record(case, 1701)
    a, b = original[186].frame, alternate[186].frame
    assert all(abs(frame.reference.value - truth[186]) <= 0.02 for frame in (a, b))
    assert abs(a.primary.value - a.reference.value) < 0.035
    assert abs(b.primary.value - b.reference.value) > 0.035
    assert lab.direction.assess_direction(b).reason == "CONFLICTING_EVIDENCE"
    regular, changed = lab.evaluate(original), lab.evaluate(alternate)
    assert regular.profile == "RAMP_DOWN"
    assert changed.profile is None
    assert changed.raw["meter"].outcome == "PRESENT"
    assert changed.first_hold == (186, "CONFLICTING_EVIDENCE")


def test_observation_opportunities_are_counted_per_tick_and_in_both_directions(data):
    original, alternate, truth = data
    baseline = lab.evaluate(original)
    changed = replace(baseline, available=(None, False, True, True, False))
    control = replace(baseline, available=(True, True, None, False, False))
    counts = lab.compare(control, changed, alternate, truth)
    assert counts["observable"] == 2
    assert counts["blocked"] == counts["lostOpportunity"] == 1
    assert counts["newOpportunity"] == 2


def test_alignment_must_wait_for_the_last_observation_and_never_fill_from_the_clean_trace(
    data,
):
    _, alternate, _ = data
    commands = [s.command for s in alternate]
    arrivals = [(s.frame.tick + 6, s.feedback) for s in alternate]
    assert lab.aligned_valve(commands, arrivals, 599) == "UNKNOWN"
    assert lab.aligned_valve(commands, arrivals, 604) == "UNKNOWN"
    assert lab.aligned_valve(commands, arrivals, 605) == "TRACKING"
    assert lab.aligned_valve(commands, arrivals, float("nan")) == "UNKNOWN"
    assert lab.aligned_valve(commands, [*arrivals[:-1], (605, None)], 605) == "UNKNOWN"
    assert lab.aligned_valve(commands, list(reversed(arrivals)), 605) == "TRACKING"
    assert lab.aligned_valve(commands, arrivals[:-1], 605) == "UNKNOWN"
    assert lab.aligned_valve(commands, [*arrivals, arrivals[-1]], 605) == "UNKNOWN"
    assert (
        lab.aligned_valve(commands, [*arrivals[:-1], (606, arrivals[-1][1])], 606)
        == "UNKNOWN"
    )
    invalid = [(t, replace(r, tick=t)) for t, r in arrivals]
    assert lab.aligned_valve(commands, invalid, 605) == "UNKNOWN"


def test_report_replays_the_real_windows_and_keeps_negative_controls(tmp_path):
    report = lab.build_report()
    path = lab.v3.ROOT / "docs/evidence/equipment-ai-flow-reference.json"
    assert json.loads(path.read_text(encoding="utf-8")) == report
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    assert len(report["runs"]) == 51
    summary = report["summary"]
    assert summary["original"]["binary"] == {"PRESENT": 6, "ABSENT": 35, "UNKNOWN": 10}
    assert summary["original"]["draftItems"] == {
        "meter": 17,
        "supply": 9,
        "load": 9,
        "valve": 6,
    }
    for arm in ("original", "alternate", *lab.REF_CASES):
        assert summary[arm]["isolatedTargets"] == 6
        assert summary[arm]["isolatedOtherHits"] == 0
        for run in report["runs"]:
            row = run["arms"][arm]
            assert row["isolated"] == run["arms"]["original"]["isolated"]
            baseline = "original" if arm in ("original", "alternate") else "alternate"
            assert summary[arm]["comparedWith"] == baseline
            assert row["observable"] == (
                run["arms"][baseline]["observable"]
                - row["blocked"]
                - row["lostOpportunity"]
                + row["newOpportunity"]
            )
            if run["case"] == "valve-lag-unexcited":
                assert run["arms"][arm]["isolated"] == "UNKNOWN"
        for field in ("binaryChanges", "signatureChanges"):
            assert set(summary[arm][field]) == {"meter", "supply", "load", "valve"}
            assert all(
                sum(hist.values()) == 51 for hist in summary[arm][field].values()
            )
    for arm in ("missing", "bad"):
        assert summary[arm]["binary"] == {"UNKNOWN": 51}
        assert summary[arm]["blocked"] == summary["alternate"]["observable"]
        assert summary[arm]["lostOpportunity"] == 0
    assert summary["rename"]["outOfBounds"] == 0
    assert summary["alternate"]["outOfBounds"] == 0
    assert summary["one-bad"]["tracking"] == 0
    assert summary["high"]["outOfBounds"] == 420 * 51
    assert summary["low"]["outOfBounds"] == 420 * 48 + 168 * 3
    assert summary["missing"]["validReferenceTicks"] == 0
    assert summary["bad"]["validReferenceTicks"] == 0
    assert summary["one-bad"]["binaryChanges"]["valve"]["PRESENT->PRESENT"] == 6
    assert summary["one-bad"]["signatureChanges"]["valve"]["TRACKING->UNKNOWN"] == 6
    assert summary["one-bad"]["drafts"] == 0
    for arm in ("feedback-bad", "feedback-alias"):
        assert summary[arm]["isolatedTargets"] == 0
        assert summary[arm]["isolatedUnknown"] == 51
    assert len(report["transport"]) == 9
    for pair in report["transport"]:
        assert pair["clean"]["profile"] == "NONE"
        assert pair["clean"]["isolated"] == "ABSENT"
        assert (
            pair["stale"]["isolated"]
            == pair["stale"]["signatures"]["valve"]
            == "UNKNOWN"
        )
        assert pair["stale"]["profile"] is None
        moving = pair["case"] != "normal-steady"
        symptom = "TRACKING" if moving else "ABSENT"
        assert pair["restamped"]["profile"] == ("TRACKING" if moving else "NONE")
        assert pair["restamped"]["key"] == ("0001" if moving else "0000")
        assert (
            pair["restamped"]["signatures"]["valve"]
            == pair["restamped"]["isolated"]
            == symptom
        )
    assert len(report["alignment"]) == 15
    for pair in report["alignment"]:
        assert pair["beforeDeadline"] == "UNKNOWN"
        assert pair["shortWarmup"] == pair["clean"]
        assert pair["acquisitionClock"] == pair["clean"]
        assert pair["arrivalClock"] == (
            "ABSENT" if pair["case"] == "normal-steady" else "TRACKING"
        )
        if pair["case"] in ("valve-lag", "valve-stiction"):
            assert pair["clean"] == "TRACKING"
        else:
            assert pair["clean"] == "ABSENT"
    target = tmp_path / "report.json"
    lab.direction.write_report(target, report)
    with pytest.raises(FileExistsError):
        lab.direction.write_report(target, report)
