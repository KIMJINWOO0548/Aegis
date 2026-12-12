import json
import sys
from itertools import permutations

import pytest

from aegis.flow_checks import ORDER
from scripts import benchmark_flow_checks as bench


@pytest.fixture(scope="module")
def report():
    return bench.build_report()


def test_waits_for_explicit_reveal_and_does_not_count_unknown_as_negative():
    opened = []

    def read(name):
        opened.append(name)
        return "UNKNOWN"

    path = bench.review("----", read)
    assert opened[0] == "meter"
    assert len(opened) == len(set(opened)) == 4
    assert path["key"] == "????"
    assert path["cost"] > 0 and path["waitSeconds"] > 0
    assert path["match"] is None
    assert not bench.review("????", pytest.fail)["opened"]


def test_same_prefix_cannot_peek_at_unopened_results():
    def answer(name):
        if name not in ("meter", "supply"):
            pytest.fail("Read outside the inspection path")
        return "PRESENT"

    path = bench.review("----", answer)
    assert path["opened"] == ["meter", "supply"]
    assert path["match"] == "MS"
    assert path["key"] == "11--"


def test_paired_inputs_same_denominator_and_prespecified_control(report):
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    assert report["gate"] == "INCONCLUSIVE"
    assert len(report["nodes"]) == 256
    assert report["order"] == list(ORDER)
    assert report["fixedOrder"] == ["supply", "valve", "meter", "load"]
    runs = report["runs"]
    assert len({(r["case"], r["seed"]) for r in runs}) == len(runs) == 51
    for arm in ("adaptive", "fixed"):
        summary = report["summary"][arm]
        assert summary["correct"] + summary["wrong"] + summary["unresolved"] == 51
        assert summary["unresolved"] >= 6
        assert summary["wrong"] == 0
        for r in runs:
            path = r[arm]
            assert len(path["opened"]) == len(set(path["opened"]))
            assert set(path["opened"]) <= {
                name for name, v in r["findings"].items() if v["observedTicks"] > 0
            }
            assert path["scoredChecks"] == (
                len(path["opened"]) if path["verdict"] == "CORRECT" else 4
            )
    assert {tuple(row["order"]) for row in report["fixedSensitivity"]} == set(
        permutations(ORDER)
    )
    rows = [r for r in runs if r["case"] == "sensor-missing"]
    assert all(
        r["initialKey"] == "????" and r["adaptive"]["match"] is None for r in rows
    )
    assert all(
        r["initialKey"] == "---?" for r in runs if r["case"] == "valve-lag-unexcited"
    )


def test_unmodelled_counterexamples_are_included(report):
    stress = report["outsideCatalogue"]
    assert stress["total"] == 9
    assert stress["adaptivePrematureMatches"] > 0
    assert stress["conflictsAfterFullReview"] == 9
    assert all(row["audited"] == row["fullKey"] for row in stress["cases"])
    for arm in ("fixed", "adaptive"):
        counts = report["summary"][arm]
        assert counts["opened"] + counts["automatic"] <= 51 * 4
        assert counts["automatic"] > 0
        for run in report["runs"]:
            if run[arm]["verdict"] == "CORRECT":
                assert run[arm]["audited"] == run["fullKey"]
                assert set(run[arm]["audited"]) <= set("01")


def test_cli_reproduces_review_and_never_overwrites(tmp_path, report, monkeypatch):
    out = tmp_path / "review.json"
    monkeypatch.setattr(sys, "argv", ["benchmark_flow_checks", "--report", str(out)])
    bench.main()
    assert json.loads(out.read_text("utf-8")) == report
    with pytest.raises(SystemExit):
        bench.main()
    assert json.loads(out.read_text("utf-8")) == report
