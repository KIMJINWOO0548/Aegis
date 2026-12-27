"""Link an offline incident to one documented intervention and follow-up.

Inputs are typed records from separate synthetic ledgers, never browser drafts.
The run clock is absolute at 60 Hz. Recovery samples use ticks relative to the
intervention. Matching provenance is necessary, not proof of causality.
"""

from dataclasses import dataclass
from re import fullmatch

from .flow_recovery import Assessment, Context, Evidence, assess_recovery


@dataclass(frozen=True, slots=True)
class Incident:
    asset_id: str
    run_id: str
    incident_id: str
    window_sha256: str
    end_tick_exclusive: int
    context: Context


@dataclass(frozen=True, slots=True)
class Intervention:
    incident: Incident
    work_id: str
    completed_tick: int
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class FollowUp:
    incident: Incident
    work_id: str
    origin_tick: int
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class IncidentReview:
    blocked_reason: str | None
    assessment: Assessment | None


def _identifier(value: str) -> bool:
    return isinstance(value, str) and bool(value) and value.strip() == value


def _valid(ref: Incident) -> bool:
    return (
        all(_identifier(key) for key in (ref.asset_id, ref.run_id, ref.incident_id))
        and isinstance(ref.window_sha256, str)
        and fullmatch("[0-9a-f]{64}", ref.window_sha256) is not None
        and type(ref.end_tick_exclusive) is int
        and ref.end_tick_exclusive > 0
    )


def assess_incident(
    incident: Incident,
    interventions: tuple[Intervention, ...],
    followups: tuple[FollowUp, ...],
) -> IncidentReview:
    """Review a single incident bundle without cherry-picking from duplicates."""
    if len(interventions) != 1:
        return IncidentReview("WORK_COUNT", None)
    if len(followups) != 1:
        return IncidentReview("FOLLOWUP_COUNT", None)
    work, after = interventions[0], followups[0]
    if not all(_valid(ref) for ref in (incident, work.incident, after.incident)):
        return IncidentReview("INVALID_INCIDENT", None)
    if not incident == work.incident == after.incident:
        return IncidentReview("INCIDENT_MISMATCH", None)
    if work.confirmed is not True:
        return IncidentReview("UNCONFIRMED_WORK", None)
    if (
        type(work.completed_tick) is not int
        or work.completed_tick < incident.end_tick_exclusive
    ):
        return IncidentReview("WORK_TIME", None)
    if (
        not _identifier(work.work_id)
        or work.work_id != after.work_id
        or type(after.origin_tick) is not int
        or after.origin_tick != work.completed_tick
    ):
        return IncidentReview("WORK_MISMATCH", None)
    if after.evidence.context != incident.context:
        return IncidentReview("CONTEXT_MISMATCH", None)
    return IncidentReview(None, assess_recovery(after.evidence))
