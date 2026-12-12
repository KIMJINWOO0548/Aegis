import json
from dataclasses import replace

import pytest

from scripts import benchmark_direction_stress as bench


def test_unverified_pairs_hide_opposite_truths_with_identical_observations():
    observed = set()
    for seed in bench.SEEDS:
        pairs = [
            (error, frame)
            for name, error, frame in bench.samples(seed)
            if name == "unverified-pair"
        ]
        (a, first), (b, second) = pairs
        assert first == second
        assert first.reference_bound_verified is False
        assert a == -b and abs(a) > 0.25
        observed.add(first)
    assert len(observed) == 50


def test_signed_reference_faults_do_not_turn_off_verification_after_injection():
    signs = set()
    for name, error, frame in bench.samples(bench.SEEDS[0]):
        if name == "latent-reference-bias+load":
            assert frame.reference_bound_verified is True
            assert frame.reference.quality == "GOOD"
            assert (frame.reference.value - frame.target_lpm) * error < 0
            signs.add(error > 0)
    assert signs == {True, False}


def test_reference_rule_requires_real_input_quality_and_context():
    frame = next(f for n, _, f in bench.samples(bench.SEEDS[0]) if n == "nominal")
    assert bench.reference_only(frame) in {"ABOVE", "BELOW"}
    for key in ("primary", "reference", "downstream"):
        bad = replace(getattr(frame, key), quality="BAD")
        assert bench.reference_only(replace(frame, **{key: bad})) == "UNKNOWN"
    assert bench.reference_only(replace(frame, transition="UNVERIFIED")) == "UNKNOWN"


def test_same_input_exposes_errors_and_the_cost_of_abstaining():
    cases = bench.build_report()["cases"]
    for arm in ("referenceOnly", "v4"):
        assert cases["nominal"][arm]["correct"] == 100
        assert cases["primary-bias"][arm]["correct"] == 100
        assert cases["latent-reference-bias+load"][arm]["opposite"] == 100
        assert cases["masked-deviation"][arm]["falseInBand"] == 100
        assert cases["fabricated-deviation"][arm]["falseDeviation"] == 100
        for name in ("unverified-pair", "shared-origin", "tolerance-edge"):
            assert cases[name][arm]["unknown"] == 100
    assert cases["latent-reference-bias"]["referenceOnly"]["opposite"] == 100
    assert cases["latent-reference-bias"]["v4"]["unknown"] == 100
    assert cases["primary-bias+load"]["referenceOnly"]["correct"] == 100
    assert cases["primary-bias+load"]["v4"]["unknown"] == 100


def test_report_preserves_denominators_and_is_exclusive(tmp_path, monkeypatch):
    report = bench.build_report()
    assert report["fieldMode"] == "SHADOW"
    assert report["promotionEligible"] is False
    assert report["gate"] == "FAIL"
    assert report["identicalPairs"] == 50
    for case in report["cases"].values():
        assert case["referenceOnly"]["total"] == case["v4"]["total"]
        for counts in case.values():
            assert counts["total"] == counts["decided"] + counts["unknown"]
            assert counts["decided"] == sum(
                counts[k]
                for k in ("correct", "opposite", "falseInBand", "falseDeviation")
            )
    path = tmp_path / "stress.json"
    monkeypatch.setattr("sys.argv", ["stress", "--report", str(path)])
    bench.main()
    assert json.loads(path.read_bytes()) == report
    with pytest.raises(SystemExit):
        bench.main()
    assert json.loads(path.read_bytes()) == report
