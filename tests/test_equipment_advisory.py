from dataclasses import replace

import pytest

from aegis.equipment_advisory import (
    LabApproval,
    LabContext,
    LabGuard,
    LabLimits,
    shadow_advisory,
)


def context(**changes):
    return replace(
        LabContext(
            "virtual-run", 10, 1, "SUPPLY_PRESSURE_FAULT", 9, 10, 230, 55, True, True
        ),
        **changes,
    )


def limits(**changes):
    return replace(
        LabLimits(1, 3, 3, 4, 8, 13, 200, 310, 90, 0.1, 0.2, 2),
        **changes,
    )


def approval(proposal, **changes):
    return replace(
        LabApproval(proposal.proposal_id, "test-operator", proposal.run_id, 11),
        **changes,
    )


def test_shadow_only_offers_read_only_inspection():
    diagnostic = {
        "state": "READY",
        "diagnosisId": "example",
        "faultClass": "SENSOR_FAULT",
        "frameRef": {"deviceId": "local-module"},
        "validUntilUtc": "2026-01-01T00:00:03Z",
    }
    result = shadow_advisory(diagnostic)
    assert result["mode"] == "SHADOW"
    assert result["state"] == "EVALUATION_ONLY"
    assert result["action"]["kind"] == "VERIFY_SENSOR"
    assert result["expectedEffect"] is None
    assert shadow_advisory({**diagnostic, "state": "WARMING"}) is None


def test_lab_approval_is_bound_to_a_live_proposal_and_can_apply_once():
    guard = LabGuard(limits())
    proposal = guard.propose(context())
    assert proposal.expected_flow_gain_lpm == (0.1, 0.2)
    approved = approval(proposal)
    assert guard.apply(context(tick=11), approved) == 1
    assert guard.apply(context(tick=12), approved) is None
    assert LabGuard(limits()).apply(context(tick=11), approved) is None
    assert guard.propose(context(tick=12)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"source_run": "other"},
        {"revision": 2},
        {"tick": 14},
        {"quality_ok": False},
        {"interlock_ready": False},
        {"manual_override": True},
        {"pressure_kpa": 201},
        {"flow_lpm": 10},
        {"fault_class": "UNRESOLVED"},
        {"fault_class": "PERSISTENCE_EXCEEDED"},
    ],
)
def test_guard_rechecks_every_precondition_at_apply_tick(change):
    guard = LabGuard(limits())
    proposal = guard.propose(context())
    current = {"tick": 11, **change}
    assert guard.apply(context(**current), approval(proposal)) is None


def test_invalid_approval_cannot_replay_a_proposal_at_the_same_tick():
    guard = LabGuard(limits())
    proposal = guard.propose(context())
    assert (
        guard.apply(context(), approval(proposal, operator="", approved_tick=10))
        is None
    )
    assert guard.propose(context()) is None


def test_missing_or_insufficient_effect_envelope_blocks_numeric_trial():
    assert LabGuard(limits(effect_per_pct_low=None)).propose(context()) is None
    assert LabGuard(limits(effect_per_pct_high=2)).propose(context()) is None
    assert LabGuard(limits()).propose(context(flow_lpm=float("nan"))) is None
