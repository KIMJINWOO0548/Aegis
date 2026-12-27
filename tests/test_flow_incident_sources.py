"""Synthetic audit. Passing these checks does not constitute promotion."""

import json
from dataclasses import replace

import pytest

from scripts import benchmark_flow_incident_sources as audit


@pytest.fixture(scope="module")
def report():
    return audit.build_report()


def test_independent_labels_and_clocks(report):
    rows = {r["case"]: r for r in report["runs"]}
    assert len(rows) == len(report["runs"]) == 26
    controls = [r for r in rows.values() if r["group"] == "control"]
    assert len(controls) == 8
    for r in controls:
        assert r["expected"] == r["reference"] == r["linked"]
        assert r["earliestTick"] == r["referenceTick"]
        assert r["earliestAbsoluteTick"] == r["referenceAbsoluteTick"]
    assert rows["deadline-last"]["earliestTick"] == 107999
    assert rows["deadline-exact"]["linked"] == "VERIFIED"
    assert rows["deadline-exact"]["earliestTick"] is None
    assert rows["short-cycles"]["linked"] == "INCONCLUSIVE"
    assert rows["early-confirmation"]["earliestTick"] == 75600
    assert rows["multiple-confirmations"]["earliestTick"] == 68400
    assert rows["multiple-confirmations"]["referenceAbsoluteTick"] == 69600


def test_foreign_recurrence_does_not_transfer_through_a_mismatched_header(report):
    cases = [r for r in report["runs"] if r["group"] == "header"]
    assert len(cases) == 5
    for row in cases:
        assert row["observationOnly"] == "RECURRENT"
        assert row["linked"] == row["expected"] == "BLOCKED"
        assert row["blockedReason"]
        assert row["earliestTick"] is None
        assert row["earliestAbsoluteTick"] is None


def test_provenance_cannot_be_inferred_from_equal_samples():
    examples = {case.name: case for case in audit.cases()}
    for name in ("asset", "run", "incident", "work", "reuse"):
        case = examples[f"window-{name}"]
        assert case.presented.work == case.original.work
        assert case.presented.after == case.original.after
        assert case.presented.receipts != case.original.receipts
    normal = examples["complete"].original
    repeated = examples["window-reuse"].presented
    assert (
        normal.after.evidence.cycles[0].samples
        == normal.after.evidence.cycles[1].samples
    )
    assert len(set(normal.receipts)) == len(normal.receipts)
    assert len(set(repeated.receipts)) == len(repeated.receipts) - 1


def test_both_directions_and_time_changes_have_separate_denominators(report):
    rows = {r["case"]: r for r in report["runs"] if r["group"] == "internal"}
    assert len(rows) == 13
    assert all(r["expected"] == "BLOCKED" for r in rows.values())
    assert sum(r["sameVisibleInput"] for r in rows.values()) == 5
    assert rows["shift-origin"]["claimedEnd"] - rows["shift-origin"]["sourceEnd"] == 1
    assert rows["pad-horizon"]["claimedEnd"] - rows["pad-horizon"]["sourceEnd"] == 1
    assert rows["erase-cycle"]["reference"] == "RECURRENT"
    assert rows["insert-cycle"]["reference"] == "VERIFIED"
    assert rows["mask-quality"]["reference"] == "INCONCLUSIVE"
    summary = report["summary"]
    assert summary["unsupportedRecovery"] == 10
    assert summary["incorrectRecovery"] == 4
    assert summary["unsupportedRecurrence"] == 3
    assert summary["lostRecurrences"] == summary["addedRecurrences"] == 2
    assert summary["stateChanges"] == 6
    assert summary["mistimedRecurrences"] == 1
    assert report["promotionEligible"] is False
    assert report["mode"] == "SHADOW"


def test_counts_respond_to_the_actual_evaluator(monkeypatch):
    original = audit.assess_incident

    def block(*args):
        return replace(original(*args), blocked_reason="STUB", assessment=None)

    monkeypatch.setattr(audit, "assess_incident", block)
    summary = audit.build_report()["summary"]
    assert summary["controlMatches"] == 0
    assert summary["unsupportedRecovery"] == summary["unsupportedRecurrence"] == 0
    assert summary["quarantined"] == 18


def test_every_clean_original_agrees_with_its_fixed_label():
    for case in audit.cases():
        original = case.original
        review = audit.assess_incident(
            original.work.incident, (original.work,), (original.after,)
        )
        assert review.assessment is not None
        assert (review.assessment.state, review.assessment.recurrence_tick) == (
            case.reference,
            case.tick,
        )


def test_absolute_time_moves_even_when_relative_recurrence_tick_is_equal(monkeypatch):
    case = next(c for c in audit.cases() if c.name == "extra-recurrence")
    bundle = case.original
    shifted = replace(
        bundle,
        work=replace(bundle.work, completed_tick=bundle.work.completed_tick + 1),
        after=replace(bundle.after, origin_tick=bundle.after.origin_tick + 1),
    )
    changed = replace(case, group="internal", presented=shifted)
    monkeypatch.setattr(audit, "cases", lambda: (changed,))
    report = audit.build_report()
    row = report["runs"][0]
    assert row["referenceTick"] == row["earliestTick"] == 75600
    assert row["referenceAbsoluteTick"] == 76800
    assert row["earliestAbsoluteTick"] == 76801
    assert report["summary"]["mistimedRecurrences"] == 1
    assert report["summary"]["stateChanges"] == 0
    assert not any(report["summary"]["onlyDifferingWitness"].values())


def test_witness_differences_match_injected_changes_without_using_labels(report):
    expected = {
        "WINDOW_SOURCE": {
            "window-asset",
            "window-run",
            "window-incident",
            "window-work",
            "window-reuse",
        },
        "WORK_CLOCK": {"shift-origin", "pad-horizon"},
        "RECURRENCE_LOG": {
            "erase-cycle",
            "insert-cycle",
            "erase-log",
            "insert-log",
            "move-log",
        },
        "MEASUREMENTS": {"mask-quality"},
    }
    for row in report["runs"]:
        if row["group"] == "control":
            assert row["witnessDifferences"] == []
    assert report["summary"]["internalWithNoDifference"] == 0
    for key, names in expected.items():
        assert {
            r["case"]
            for r in report["runs"]
            if r["group"] == "internal" and r["witnessDifferences"] == [key]
        } == names
        assert report["summary"]["onlyDifferingWitness"][key] == len(names)
    normal = next(a for a in audit.cases() if a.name == "complete")
    fake_label = replace(
        normal, name="window-reuse", group="internal", reference="RECURRENT", tick=99
    )
    assert audit._score(fake_label)["witnessDifferences"] == []


def test_report_replays_exactly_without_overwriting(report, tmp_path):
    path = audit.ROOT / "docs/evidence/equipment-ai-incident-sources.json"
    assert json.loads(path.read_text(encoding="utf-8")) == report
    output = tmp_path / "report.json"
    audit.write_report(output, report)
    with pytest.raises(FileExistsError):
        audit.write_report(output, report)
