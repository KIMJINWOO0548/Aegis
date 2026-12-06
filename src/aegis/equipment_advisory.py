"""Read-only advisory projection and an isolated, in-process simulator guard."""

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite

POLICY_VERSION = "equipment-guardrails-v1"
SCHEMA_VERSION = "control-advisory-1"
INSPECTIONS = {
    "VALVE_TRACKING_FAULT": ("INSPECT_VALVE", "review-valve-travel"),
    "SUPPLY_PRESSURE_FAULT": ("INSPECT_SUPPLY", "review-supply-pressure"),
    "SENSOR_FAULT": ("VERIFY_SENSOR", "verify-instrument-reading"),
    "DOWNSTREAM_LOAD_CHANGE": ("CHECK_LOAD", "review-downstream-load"),
}


def shadow_advisory(diagnosis: dict) -> dict | None:
    """Only expose observational recommendations to the live diagnostics path."""
    if diagnosis["state"] != "READY":
        return None
    fault = diagnosis["faultClass"]
    inspection = INSPECTIONS.get(fault)
    if inspection:
        kind, procedure = inspection
        state, reason = "EVALUATION_ONLY", "REVIEW_ONLY"
        action = {"kind": kind, "procedureId": procedure}
    elif fault in {"NORMAL_STEADY", "NORMAL_SETPOINT_TRANSIENT"}:
        state, reason, action = "NO_ACTION", "NORMAL_OPERATION", None
    else:
        state, reason, action = "BLOCKED", "INSUFFICIENT_EVIDENCE", None
    return {
        "schemaVersion": SCHEMA_VERSION,
        "mode": "SHADOW",
        "policyVersion": POLICY_VERSION,
        "state": state,
        "proposalId": f"shadow-{diagnosis['diagnosisId']}" if action else None,
        "diagnosisRef": diagnosis["diagnosisId"],
        "frameRef": diagnosis["frameRef"],
        "action": action,
        "expectedEffect": None,
        "evidence": [],
        "reason": reason,
        "validUntilUtc": diagnosis["validUntilUtc"],
    }


@dataclass(frozen=True)
class LabContext:
    source_run: str
    tick: int
    revision: int
    fault_class: str | None
    flow_lpm: float | None
    setpoint_lpm: float | None
    pressure_kpa: float | None
    valve_command_pct: float | None
    quality_ok: bool
    interlock_ready: bool
    manual_override: bool = False


@dataclass(frozen=True)
class LabLimits:
    adjustment_pct: float
    cumulative_pct: float
    cooldown_ticks: int
    lifetime_ticks: int
    minimum_flow_lpm: float
    maximum_flow_lpm: float
    minimum_pressure_kpa: float
    maximum_pressure_kpa: float
    maximum_valve_pct: float
    effect_per_pct_low: float | None
    effect_per_pct_high: float | None
    pressure_draw_per_pct: float


@dataclass(frozen=True)
class LabProposal:
    proposal_id: str
    run_id: str
    revision: int
    fault_class: str
    issued_tick: int
    expires_tick: int
    adjustment_pct: float
    expected_flow_gain_lpm: tuple[float, float]


@dataclass(frozen=True)
class LabApproval:
    proposal_id: str
    operator: str
    run_id: str
    approved_tick: int


class LabGuard:
    """Reserve and consume one bounded virtual correction through no external I/O."""

    def __init__(self, limits: LabLimits):
        self.limits = limits
        self._pending: LabProposal | None = None
        self._run_id: str | None = None
        self._last_apply: int | None = None
        self._last_proposal: int | None = None
        self._applied_total = 0.0

    def _admitted_effect(self, context: LabContext) -> tuple[float, float] | None:
        policy = self.limits
        flow, target = context.flow_lpm, context.setpoint_lpm
        pressure, valve = context.pressure_kpa, context.valve_command_pct
        low, high = policy.effect_per_pct_low, policy.effect_per_pct_high
        values = (
            flow,
            target,
            pressure,
            valve,
            low,
            high,
            policy.adjustment_pct,
            policy.cumulative_pct,
            policy.minimum_flow_lpm,
            policy.maximum_flow_lpm,
            policy.minimum_pressure_kpa,
            policy.maximum_pressure_kpa,
            policy.maximum_valve_pct,
            policy.pressure_draw_per_pct,
        )
        if (
            not context.quality_ok
            or not context.interlock_ready
            or context.manual_override
            or context.fault_class
            not in {
                "SUPPLY_PRESSURE_FAULT",
                "DOWNSTREAM_LOAD_CHANGE",
                "PERSISTENCE_EXCEEDED",
            }
            or any(value is None or not isfinite(value) for value in values)
        ):
            return None
        assert flow is not None and target is not None and pressure is not None
        assert valve is not None and low is not None and high is not None
        adjustment = policy.adjustment_pct
        if (
            not 0 < adjustment <= policy.cumulative_pct
            or not 0 < low <= high
            or policy.pressure_draw_per_pct < 0
            or policy.cooldown_ticks < 1
            or policy.lifetime_ticks < 1
            or self._applied_total + adjustment > policy.cumulative_pct
            or (
                self._last_apply is not None
                and context.tick - self._last_apply < policy.cooldown_ticks
            )
            or not policy.minimum_flow_lpm <= flow < target <= policy.maximum_flow_lpm
            or flow + adjustment * high > target
            or not policy.minimum_pressure_kpa
            <= pressure - adjustment * policy.pressure_draw_per_pct
            or pressure > policy.maximum_pressure_kpa
            or not 0 <= valve <= valve + adjustment <= policy.maximum_valve_pct <= 100
        ):
            return None
        return adjustment * low, adjustment * high

    def propose(self, context: LabContext) -> LabProposal | None:
        """Reserve a proposal for this one simulated run."""
        if self._run_id is None:
            self._run_id = context.source_run
        if (
            context.source_run != self._run_id
            or self._pending is not None
            or self._last_proposal is not None
            and context.tick <= self._last_proposal
        ):
            return None
        effect = self._admitted_effect(context)
        if effect is None:
            return None
        assert context.fault_class is not None
        self._last_proposal = context.tick
        key = f"{POLICY_VERSION}:{context.source_run}:{context.revision}:{context.tick}"
        self._pending = LabProposal(
            sha256(key.encode()).hexdigest()[:24],
            context.source_run,
            context.revision,
            context.fault_class,
            context.tick,
            context.tick + self.limits.lifetime_ticks,
            self.limits.adjustment_pct,
            effect,
        )
        return self._pending

    def apply(self, context: LabContext, approval: LabApproval) -> float | None:
        """Recheck the current sample and consume the reservation at most once."""
        proposal, self._pending = self._pending, None
        if (
            proposal is None
            or not approval.operator.strip()
            or approval.proposal_id != proposal.proposal_id
            or approval.run_id != proposal.run_id
            or context.source_run != proposal.run_id
            or context.revision != proposal.revision
            or context.fault_class != proposal.fault_class
            or not proposal.issued_tick
            <= approval.approved_tick
            <= context.tick
            < proposal.expires_tick
            or self._admitted_effect(context) is None
        ):
            return None
        self._applied_total += abs(proposal.adjustment_pct)
        self._last_apply = context.tick
        return proposal.adjustment_pct
