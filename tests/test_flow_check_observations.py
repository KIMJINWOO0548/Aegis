import json
from collections import Counter
from dataclasses import replace

import pytest

from aegis.flow_residuals import DWELL_SAMPLES
from scripts import benchmark_equipment_ai_v3 as v3
from scripts import benchmark_equipment_residuals as replay
from scripts import flow_check_observations as checks


@pytest.fixture(scope="module")
def runs():
    return {(name, seed): findings for name, seed, findings in checks.observations()}


def test_present_findings_match_all_recorded_supports_and_keep_real_values(runs):
    path = v3.ROOT / "docs/evidence/equipment-ai-v4-residuals.json"
    labels = {
        "meter": replay.METER,
        "supply": replay.SUPPLY,
        "load": replay.LOAD,
        "valve": replay.VALVE,
    }
    report = json.loads(path.read_bytes())
    assert len(runs) == len(report["runs"]) == 51
    for row in report["runs"]:
        results = runs[row["case"], row["seed"]]
        assert results.keys() == labels.keys()
        present = {labels[k] for k, f in results.items() if f.outcome == "PRESENT"}
        assert present == row["firstSupportTicks"].keys()
        for finding in results.values():
            assert 0 <= finding.peak_streak <= finding.observed_ticks <= 420
            if finding.observed_ticks:
                assert v3.ONSET <= finding.tick < v3.END
                assert finding.bound > 0
            else:
                assert finding.peak_value is finding.bound is finding.tick is None
            if finding.outcome == "PRESENT":
                assert finding.peak_streak >= DWELL_SAMPLES
                assert abs(finding.peak_value) > finding.bound
    assert runs["sensor-bias", 1701]["meter"].peak_value < 0
    assert runs["sensor-bias-positive", 1701]["meter"].peak_value > 0
    counts = Counter(f.outcome for row in runs.values() for f in row.values())
    assert counts == {"PRESENT": 45, "ABSENT": 132, "UNKNOWN": 27}


def test_missing_conflicting_or_unexcited_data_never_contradicts_a_fault(runs):
    assert all(f.outcome == "UNKNOWN" for f in runs["sensor-missing", 1701].values())
    unexcited = runs["valve-lag-unexcited", 1701]
    assert unexcited["valve"] == checks.Finding("UNKNOWN", 0, 0, None, None, None)
    assert unexcited["meter"].outcome == "ABSENT"
    assert runs["normal-setpoint-up", 1701]["valve"].outcome == "ABSENT"
    assert runs["sensor-drift", 3923]["load"].observed_ticks == 419
    assert runs["sensor-drift", 3923]["load"].outcome == "UNKNOWN"
    partial = runs["supply-interlock", 1701]
    assert partial["supply"].outcome == "PRESENT"
    assert partial["meter"].outcome == "UNKNOWN"


@pytest.mark.parametrize("name", ["setpoint-and-bias", "valve-lag-unexcited"])
def test_swapping_labels_cannot_change_evidence(name, runs, monkeypatch):
    case = next(c for c in replay.CASES if c.name == name)
    swapped = replace(
        case, name="supply-loss", expected_fault_class="SUPPLY_PRESSURE_FAULT"
    )
    monkeypatch.setattr(replay, "EXPECTED", {})
    assert checks.observe(swapped, 1701) == runs[name, 1701]


@pytest.mark.parametrize(
    "changes", [{"quality": "BAD"}, {"source": "valveFeedbackPct"}]
)
def test_one_missing_or_aliased_supply_sample_blocks_absence(monkeypatch, changes):
    original = replay._reading

    def altered(frame, key):
        reading = original(frame, key)
        if key == "supplyPressureKpa" and frame.tick == v3.END - 1:
            return replace(reading, **changes)
        return reading

    monkeypatch.setattr(replay, "_reading", altered)
    result = checks.observe(replay.CASES[0], 1701)
    assert result["supply"].observed_ticks == 419
    assert all(f.outcome == "UNKNOWN" for f in result.values())
