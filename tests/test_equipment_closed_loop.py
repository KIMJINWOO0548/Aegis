from scripts.benchmark_equipment_ai_v3 import ARMS, CASES, ONSET, compare, evaluate


def test_paired_supply_loss_trace_is_deterministic_and_approval_applies_next_tick():
    case = next(case for case in CASES if case.name == "supply-loss")
    runs = [evaluate(case, 1701, arm) for arm in ARMS]
    pid, persistence, candidate = runs
    assert candidate == evaluate(case, 1701, "PID_V3")
    assert len({run["runId"] for run in runs}) == 1
    assert pid["executedCorrections"] == 0
    assert candidate["firstApplicationTick"] == candidate["firstApprovalTick"] + 1
    assert candidate["traceSha256"] != pid["traceSha256"]
    assert candidate["normalCorrections"] == persistence["normalCorrections"] == 0


def test_interlock_trip_has_priority_and_pairing_reports_no_prevention():
    case = next(case for case in CASES if case.name == "supply-interlock")
    runs = [evaluate(case, 1701, arm) for arm in ARMS]
    assert {run["tripTick"] for run in runs} == {ONSET}
    assert {run["tripReason"] for run in runs} == {"LOW_SUPPLY_PRESSURE"}
    assert all(run["settledFromOnsetSeconds"] is None for run in runs)
    assert all(run["executedCorrections"] == 0 for run in runs)
    assert all(pair["tripDelaySeconds"] == 0 for pair in compare(runs))
    assert not any(pair["tripPreventedWithinWindow"] for pair in compare(runs))
