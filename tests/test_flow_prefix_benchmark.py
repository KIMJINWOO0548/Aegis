"""Audit the information available before an alarm, independently of its label."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from scripts import benchmark_flow_prefix as lab


def test_late_return_never_fulfils_the_physical_action_criterion():
    cases = list(lab.cases())
    assert [seed for seed, _ in cases] == list(range(12101, 12149))
    assert (
        len({(fault.direction, fault.rate_milli_lpm_per_second) for _, fault in cases})
        == 12
    )
    for _, fault in cases:
        assert lab.physical_action(fault) == fault.action_second
        returns = lab.returns(fault)
        assert tuple(returns) == ("early", "crossing", "last")
        assert returns["last"].turn == fault.action_second - 1
        assert returns["crossing"].turn == fault.action_second - 2
        for name, normal in returns.items():
            assert lab.physical_action(normal) is None
            assert normal.error_at(normal.turn) == fault.error_at(normal.turn)
            assert abs(normal.error_at(normal.turn + 1)) < abs(
                normal.error_at(normal.turn)
            )
            assert normal.error_at(119) == 0
            if name == "early":
                assert abs(normal.error_at(normal.turn)) <= 1.2


@pytest.fixture(scope="module")
def inputs():
    seed, fault = next(
        (s, f) for s, f in lab.cases() if f.rate_milli_lpm_per_second == 400
    )
    normal = lab.returns(fault)["early"]
    return (
        list(lab.study.frames(seed, lab.study.Plan(fault=fault), "original")),
        list(lab.study.frames(seed, lab.study.Plan(fault=normal), "original")),
        normal.turn + 1,
    )


def test_all_signals_match_before_the_first_fork(inputs):
    fault, normal, fork = inputs
    assert fork == 49 and fault[:fork] == normal[:fork]
    assert len(normal[0].rows) == 8
    lab.verify_inputs(fault, normal, fork)
    batch = normal[32]
    rows = tuple(
        row.model_copy(update={"value": row.value + 0.2})
        if row.signalKey == "valveCommandPct"
        else row
        for row in batch.rows
    )
    bad = [*normal[:32], replace(batch, rows=rows), *normal[33:]]
    with pytest.raises(ValueError, match="prefix"):
        lab.verify_inputs(fault, bad, fork)
    with pytest.raises(ValueError):
        lab.verify_inputs(fault, normal[:-1], fork)


def test_expired_difference_does_not_create_an_observable_branch(inputs):
    fault, normal, _ = inputs

    def replay(batches):
        release = lab.delivery.deliver(lab.delivery.wire(batches, "expiry"), 2000)
        return [
            lab.Step(b, not 45 <= b.sequence <= 51, {}, (None, None))
            for b in release.frames
        ]

    left, right = replay(fault), replay(normal)
    first = lab.first_usable(left, right)
    assert first.sequence == 52
    assert first.received_at == fault[0].observed_at + timedelta(milliseconds=54001)
    assert lab.first_usable(left[:52], right[:52]) is None
    assert lab.headroom_ms(None, fault[55].observed_at) == 0
    assert lab.headroom_ms(first, first.received_at) == 0
    assert lab.headroom_ms(first, fault[55].observed_at) == 999
    with pytest.raises(ValueError, match="decision"):
        lab.first_usable(left, [replace(right[0], scores=(0.5, None)), *right[1:]])
    with pytest.raises(ValueError, match="decision"):
        lab.first_usable(
            left, [replace(right[0], decisions={"shadow": ("READY", True)}), *right[1:]]
        )
    with pytest.raises(ValueError, match="clock"):
        lab.first_usable(left, right[1:])


def test_identical_release_time_respects_processing_order(inputs):
    fault, _, _ = inputs
    frames = lab.delivery.deliver(lab.delivery.wire(fault, "limit"), 2000).frames
    assert frames[51].received_at == frames[52].received_at

    def alarm(n):
        return {
            "observedAtUtc": frames[n].observed_at.isoformat(),
            "receivedAtUtc": frames[n].received_at.isoformat(),
        }

    def pair(n, starts, decision=("READY", False)):
        event = {"status": "TIMELY", "firstAlert": alarm(n)}
        normal = {
            "alertOnsets": starts,
            "falseStarts": len(starts),
            "normalReadySeconds": 10,
        }
        return lab.classify(event, normal, frames[52], decision)

    assert pair(51, [alarm(51)]) == "shared"
    with pytest.raises(ValueError, match="onset"):
        pair(51, [])
    assert pair(52, []) == "clean"
    assert pair(52, [alarm(54)]) == "otherFalseStart"
    assert pair(52, [alarm(52)]) == "sameAfterFork"
    assert pair(52, [], ("UNAVAILABLE", False)) == "unmeasured"


def test_unavailable_and_late_are_not_clean_wins():
    assert lab.classify({"status": "LATE"}, {}, None, None) == "notTimely"
    event = {
        "status": "TIMELY",
        "firstAlert": {"observedAtUtc": "2026-01-01T00:00:00+00:00"},
    }
    normal = {
        "alertOnsets": [event["firstAlert"]],
        "normalReadySeconds": 0,
        "falseStarts": None,
    }
    assert lab.classify(event, normal, None, ("READY", True)) == "shared"


def test_followup_uses_the_very_next_sample_in_the_same_regime(inputs):
    fault, normal, fork = inputs

    def step(frame, positive=True):
        return lab.Step(frame, True, {"withML": ("READY", positive)}, (None, None))

    left, right = step(fault[fork - 1]), step(fault[fork])
    assert lab.followup(left, right) == "growing"
    assert lab.followup(left, step(normal[fork])) == "held"
    assert lab.followup(left, step(normal[fork], False)) == "cleared"
    assert lab.followup(left, step(fault[fork + 1])) is None
    assert lab.followup(left, replace(right, fresh=False)) is None
    assert (
        lab.followup(left, replace(right, decisions={"withML": ("WARMING", False)}))
        is None
    )
    assert lab.followup(step(fault[11]), step(fault[12])) is None
    missing = tuple(
        row.model_copy(update={"quality": "MISSING", "value": None})
        if row.signalKey == "actualFlowLpm"
        else row
        for row in right.batch.rows
    )
    assert lab.followup(left, step(replace(right.batch, rows=missing))) is None


def test_confirmation_does_not_retry_or_backdate_to_the_initial_alarm(inputs):
    fault, normal, fork = inputs

    def steps(frames):
        return [
            lab.Step(frame, True, {"withML": ("READY", True)}, (None, None))
            for frame in frames
        ]

    at = fault[fork - 1]
    alarms = [{"observedAtUtc": at.observed_at.isoformat()}]
    assert not lab.confirmations(steps([at]), alarms)["held"]
    blocked = lab.confirmations(steps([at, normal[fork], *fault[fork + 1 :]]), alarms)
    assert not blocked["growing"]
    assert blocked["held"] == [(at, normal[fork])]
    ok = lab.confirmations(steps(fault), alarms)
    assert ok["held"] == ok["growing"] == [(at, fault[fork])]


def test_paired_cost_includes_tied_delivery_and_excludes_late_subset():
    cases = [
        {"leadMs": 10, "delayMs": 0, "pairedReady": True, "normalConfirmations": 0},
        {"leadMs": 1, "delayMs": 1000, "pairedReady": False, "normalConfirmations": 0},
        {"leadMs": 0, "delayMs": 1400, "pairedReady": True, "normalConfirmations": 1},
        {
            "leadMs": None,
            "delayMs": None,
            "pairedReady": False,
            "normalConfirmations": 0,
        },
    ]
    result = lab.followup_summary(cases)
    assert result["timely"] == 2
    assert result["timelyWithoutNormalConfirmation"] == 1
    assert result["medianPairedDelayMs"] == 500
    assert result["late"] == result["unconfirmed"] == 1
    assert lab.followup_summary(cases[2:])["medianPairedDelayMs"] is None


def test_model_must_match_previous_delivery_audit():
    with pytest.raises(ValueError, match="Model"):
        lab._source_digests("changed")


def test_committed_report_is_reproducible_and_has_no_promotion_path(tmp_path):
    report = lab.build_report()
    assert report == json.loads(
        (lab.ROOT / "docs/evidence/equipment-ai-flow-prefix.json").read_bytes()
    )
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    base = report["conditions"]["base"]["controls"]
    assert base["early"]["outcomes"]["withML"]["clean"] == 47
    assert base["crossing"]["outcomes"]["withML"]["shared"] == 46
    assert base["crossing"]["followup"]["held"]["normalConfirmations"] == 40
    assert base["crossing"]["followup"]["growing"]["normalConfirmations"] == 32
    assert (
        base["crossing"]["followup"]["growing"]["timelyWithoutNormalConfirmation"] == 14
    )
    for result in report["conditions"].values():
        assert result["uniqueEvents"] == 48
        assert result["beforeActionAgainstAllReturns"] == 0
        assert result["controls"]["last"]["distinguishableBeforeAction"] == 0
        for tier, group in result["controls"].items():
            assert group["pairs"] == 48
            for checks in group["followup"].values():
                assert checks["timely"] + checks["late"] + checks["unconfirmed"] == 48
                assert checks["timely"] <= result["events"]["withML"]["timelyEvents"]
                assert (
                    checks["timelyWithoutNormalConfirmation"]
                    <= group["distinguishableBeforeAction"]
                )
                assert (
                    checks["normalConfirmations"]
                    <= group["normal"]["withML"]["falseStarts"]
                )
                assert checks["medianPairedDelayMs"] >= 0
            for method, counts in group["outcomes"].items():
                events = result["events"][method]
                assert sum(counts.values()) == 48
                assert 48 - counts["notTimely"] == events["timelyEvents"]
                assert counts["shared"] <= group["normal"][method]["falseStarts"]
                if tier == "last":
                    assert counts["shared"] == events["timelyEvents"]
                    assert not counts["clean"]
    destination = tmp_path / "report.json"
    lab.write_report(destination, report)
    with pytest.raises(FileExistsError):
        lab.write_report(destination, report)
