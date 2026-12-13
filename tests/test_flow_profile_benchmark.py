import json
import sys

import pytest

from scripts import benchmark_flow_profiles as bench


@pytest.fixture(scope="module")
def report():
    return bench.build_report()


def test_public_episodes_and_challenge_are_distinct_and_complete(report):
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    public = {(r["case"], r["seed"]) for r in report["runs"]}
    cases = report["validation"]["cases"]
    assert len(public) == 51 and cases
    assert not {s for _, s in public} & {r["seed"] for r in cases}
    assert len({(r["case"], r["seed"]) for r in cases}) == len(cases)
    scored = [r for r in cases if r["expected"] is not None]
    assert not {r["windowSha256"] for r in report["runs"]} & {
        r["windowSha256"] for r in scored
    }
    assert len({r["windowSha256"] for r in scored}) == len(scored)
    by_window = {}
    for row in cases:
        peer = by_window.setdefault(row["windowSha256"], row)
        assert peer["expected"] == row["expected"]
        assert peer["adaptive"] == row["adaptive"] and peer["fixed"] == row["fixed"]
        for policy in ("adaptive", "fixed"):
            path = row[policy]
            assert sorted(path["opened"] + path["automatic"]) == sorted(
                k
                for k, v in zip(report["order"], row["initialKey"], strict=True)
                if v == "-"
            )
            for mode in ("binary", "direction", "temporal"):
                assert path[mode] == row["adaptive"][mode]
                if path[mode] is not None:
                    assert "?" not in row["initialKey"]


def test_shared_catalogue_and_separate_safety_denominators(report):
    data = report["validation"]
    cases = data["cases"]
    positives = [r for r in cases if r["expected"] is not None]
    assert data["total"] == len(positives) > 0
    for mode in ("binary", "direction", "temporal"):
        expected = [r["expected"] for r in positives]
        guesses = [r["adaptive"][mode] for r in positives]
        assert data[mode]["unresolved"] == guesses.count(None)
        assert data[mode]["correct"] == sum(
            a == b for a, b in zip(guesses, expected, strict=True)
        )
        assert sum(
            data[mode][key] for key in ("correct", "wrong", "unresolved")
        ) == len(positives)
    controls = [r for r in cases if r["expected"] is None]
    assert len(controls) == data["controls"]["total"] > 0
    assert all(r["adaptive"]["temporal"] is None for r in controls)
    assert data["controls"]["temporalAccepted"] == 0
    assert data["controls"]["distinctWindows"] == len(
        {r["windowSha256"] for r in controls}
    )


def test_short_or_slow_movements_do_not_default_to_flat_bias(report):
    stress = [r for r in report["validation"]["cases"] if r["case"].startswith("weak-")]
    assert len(stress) == 2 * len(bench.VARIANTS)
    for run in stress:
        assert run["adaptive"]["temporal"] in {None, run["expected"]}


def test_positive_meter_fault_cannot_exclude_concurrent_pressure_loss(report):
    challenging = [
        row for row in report["validation"]["cases"] if row["case"] == "high-and-loss"
    ]
    assert challenging
    assert all(r["expected"] == "OFFSET_HIGH+DROP" for r in challenging)
    assert any(r["adaptive"]["temporal"] == r["expected"] for r in challenging)
    assert not any(r["adaptive"]["temporal"] == "OFFSET_HIGH" for r in challenging)


def test_report_uses_explicit_output_and_refuses_overwrite(
    tmp_path, report, monkeypatch
):
    path = tmp_path / "review.json"
    monkeypatch.setattr(bench, "build_report", lambda: report)
    monkeypatch.setattr(sys, "argv", ["benchmark_flow_profiles", "--report", str(path)])
    bench.main()
    assert json.loads(path.read_text("utf-8")) == report
    with pytest.raises(SystemExit):
        bench.main()
