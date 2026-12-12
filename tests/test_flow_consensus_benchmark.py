import json

import pytest

from scripts import benchmark_direction_stress as stress
from scripts import benchmark_flow_consensus as bench


def test_original_cases_keep_the_same_inputs_and_independent_witness():
    seed = stress.SEEDS[0]
    originals = list(stress.samples(seed))
    observations = list(bench.samples(seed))
    for name, error, frame in originals:
        witnesses = [
            w for n, e, f, w in observations if (n, e, f) == (name, error, frame)
        ]
        assert len(witnesses) == 1
        witness = witnesses[0]
        assert witness.source not in {frame.primary.source, frame.reference.source}
        assert witness.tick == frame.tick
        assert abs(witness.value - frame.target_lpm - error) <= 0.025


def test_hidden_pair_is_identical_including_pressure_and_third_meter():
    observed = set()
    for seed in stress.SEEDS:
        pair = [
            (e, f, w) for n, e, f, w in bench.samples(seed) if n == "beyond-model-pair"
        ]
        (a, first, witness), (b, second, other) = pair
        assert a == -b and abs(a) > 0.25
        assert first == second and witness == other
        assert first.reference_bound_verified
        assert len({first.primary.source, first.reference.source, witness.source}) == 3
        observed.add((first, witness))
    assert len(observed) == 50


@pytest.fixture(scope="module")
def report():
    return bench.build_report()


def test_original_arms_match_frozen_stress_calculations(report):
    old = stress.build_report()["cases"]
    for name, arms in old.items():
        for arm, counts in arms.items():
            assert counts == report["cases"][name][arm]
    for arm in report["totals"]:
        assert report["originalTotals"][arm]["total"] == 1200
        assert report["totals"][arm]["total"] == 1700
        for metric in stress.METRICS:
            assert report["originalTotals"][arm][metric] == sum(
                report["cases"][name][arm][metric] for name in old
            )
            assert report["totals"][arm][metric] == sum(
                c[arm][metric] for c in report["cases"].values()
            )


def test_single_fault_success_and_cost_of_extra_uncertainty(report):
    cases = report["cases"]
    fault = cases["latent-reference-bias+load"]
    assert fault["v4"]["opposite"] == 100
    assert fault["interval2"]["unknown"] == 100
    for arm in ("interval3", "median3"):
        assert fault[arm]["correct"] == 100
        assert cases["latent-witness-bias"][arm]["correct"] == 100
        for name in (
            "stale-witness",
            "shared-witness",
            "shared-origin",
            "unverified-pair",
        ):
            assert cases[name][arm]["unknown"] == 100
    assert fault["interval3Max2"]["unknown"] == 100
    assert cases["nominal"]["interval3Max2"]["correct"] == 100


def test_correlated_failure_is_exposed_even_when_two_meters_agree(report):
    assert report["fieldMode"] == "SHADOW"
    assert report["promotionEligible"] is False
    assert report["gate"] == "FAIL"
    cases = report["cases"]
    for arm in ("interval3", "median3"):
        assert cases["common-mode-bias"][arm]["falseInBand"] == 100
        assert cases["beyond-model-pair"][arm]["opposite"] == 50
        assert cases["beyond-model-pair"][arm]["correct"] == 50
    for name in ("common-mode-bias", "beyond-model-pair"):
        assert cases[name]["interval3Max2"]["unknown"] == 100


def test_exclusive_cli_and_one_snapshot_per_case(report, monkeypatch, tmp_path):
    assert report["snapshots"].keys() == report["cases"].keys()
    for row in report["snapshots"].values():
        assert row["directions"].keys() == report["totals"].keys()
        for arm in ("interval2", "interval3", "interval3Max2"):
            assert {"reason", "lowerLpm", "upperLpm", "nextCheck"} <= row[arm].keys()
    assert report["snapshots"]["stale-witness"]["witnessAgeTicks"] == 1
    path = tmp_path / "comparison.json"
    monkeypatch.setattr("sys.argv", ["bench", "--report", str(path)])
    bench.main()
    assert json.loads(path.read_bytes()) == report
    with pytest.raises(SystemExit):
        bench.main()
    assert json.loads(path.read_bytes()) == report
