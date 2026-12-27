import json

from scripts import benchmark_flow_incident as bench


def test_paired_counterexamples_and_recurrence_are_reproducible():
    report = bench.build_report()
    assert report["mode"] == "SHADOW"
    assert report["promotionEligible"] is False
    assert report["summary"] == {
        "total": 16,
        "paired": 14,
        "blocked": 12,
        "observationOnlyMisattributions": 10,
        "linkedMisattributions": 0,
        "missedVerified": 0,
        "missedRecurrences": 0,
    }
    rows = {row["case"]: row for row in report["runs"]}
    assert len(rows) == 16
    assert all(row["expected"] == row["linked"] for row in rows.values())
    assert rows["complete"]["linked"] == "VERIFIED"
    assert rows["recurrence"]["linked"] == "RECURRENT"
    assert rows["recurrence"]["recurrenceTick"] == 75600
    assert rows["other-asset"]["observationOnly"] == "VERIFIED"
    assert rows["other-asset"]["blockedReason"] == "INCIDENT_MISMATCH"
    assert {key for key, row in rows.items() if row["observationOnly"] is None} == {
        "no-observation",
        "two-observations",
    }
    path = bench.ROOT / "docs/evidence/equipment-ai-incident-links.json"
    assert json.loads(path.read_text(encoding="utf-8")) == report
