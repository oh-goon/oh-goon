"""Game Tape liveness projection: one canonical readback of execution health.

This interprets recorded Journal facts plus a supplied native process
probe. It never acquires custody, terminates processes, or authorizes
recovery. A Step process identity is not Run-owner identity: a dead
Step process between Steps is normal, while a dead Run owner is
authoritative abandonment evidence. Live observations carry their
source and observation time and are never historical lifecycle facts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal

from pydantic import Field

from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.liveness import LivenessRequest, LivenessVerdict, ProcessLivenessProbe
from oh_goon.core.vocabulary import FleetRunEventType

# Last-event types that carry no live Step process by design: the Run
# may be between Steps, collecting output, or settling descendants.
_TRANSITION_EVENT_TYPES = frozenset(
    {
        FleetRunEventType.RUN_STARTED,
        FleetRunEventType.REPOSITORY_STARTED,
        FleetRunEventType.STEP_REACHED,
        FleetRunEventType.STEP_STARTED,
        FleetRunEventType.STEP_ATTEMPT_CREATED,
        FleetRunEventType.PROCESS_STARTING,
        FleetRunEventType.PROCESS_EXITED,
        FleetRunEventType.DESCENDANTS_QUIESCENT,
        FleetRunEventType.OUTPUT_FINALIZED,
        FleetRunEventType.OUTPUT_ABANDONED,
        FleetRunEventType.OUTPUT_QUARANTINED,
        FleetRunEventType.STEP_SUCCEEDED,
        FleetRunEventType.STEP_FAILED,
        FleetRunEventType.STEP_SKIPPED,
        FleetRunEventType.STEP_CANCELLED,
        FleetRunEventType.REPOSITORY_COMPLETED,
        FleetRunEventType.RUN_RESOURCES_OBSERVED,
        FleetRunEventType.RUN_CANCEL_REQUESTED,
    }
)

LivenessAssessment = Literal[
    "settled",
    "run_owner_active",
    "run_owner_lost",
    "step_process_active",
    "step_owner_lost",
    "between_steps",
    "unverifiable",
]


class GameTapeLivenessObservation(ImmutableModel):
    """One current liveness observation projected from Journal facts."""

    fleet_run_id: str = Field(min_length=1)
    lifecycle_state: str = Field(min_length=1)
    assessment: LivenessAssessment
    observed_at: datetime
    source: Literal["game_tape_liveness"] = "game_tape_liveness"
    run_owner_identity_recorded: bool
    last_event_sequence: int | None = Field(default=None, ge=1)
    last_event_type: str | None = None
    escalate: bool = False


def project_game_tape_liveness(
    events: Sequence[Mapping[str, object]],
    *,
    fleet_run_id: str,
    lifecycle_state: str,
    terminal: bool,
    probe: ProcessLivenessProbe,
    observed_at: datetime,
) -> GameTapeLivenessObservation:
    """Project liveness from Journal events and one native process probe.

    The probe is supplied by the native custody owner; this
    projection only interprets recorded identities. An `unknown`
    verdict is never treated as proof of death.
    """

    def _verdict(pid: int, identity: str) -> LivenessVerdict:
        return probe.observe(
            LivenessRequest(execution_id=fleet_run_id, pid=pid, process_identity=identity)
        ).verdict

    if terminal:
        return GameTapeLivenessObservation(
            fleet_run_id=fleet_run_id,
            lifecycle_state=lifecycle_state,
            assessment="settled",
            observed_at=observed_at,
            run_owner_identity_recorded=False,
            last_event_sequence=events[-1].get("sequence") if events else None,  # type: ignore[arg-type]
            last_event_type=str(events[-1]["event_type"]) if events else None,
        )
    started = next(
        (event for event in events if event.get("event_type") == FleetRunEventType.RUN_STARTED),
        None,
    )
    owner_pid = started.get("owner_pid") if started else None
    owner_identity = started.get("owner_process_identity") if started else None
    if isinstance(owner_pid, int) and isinstance(owner_identity, str):
        verdict = _verdict(owner_pid, owner_identity)
        if verdict == "alive":
            assessment: LivenessAssessment = "run_owner_active"
            escalate = False
        elif verdict == "dead":
            assessment = "run_owner_lost"
            escalate = True
        else:
            assessment = "unverifiable"
            escalate = False
        return GameTapeLivenessObservation(
            fleet_run_id=fleet_run_id,
            lifecycle_state=lifecycle_state,
            assessment=assessment,
            observed_at=observed_at,
            run_owner_identity_recorded=True,
            last_event_sequence=events[-1].get("sequence") if events else None,  # type: ignore[arg-type]
            last_event_type=str(events[-1]["event_type"]) if events else None,
            escalate=escalate,
        )
    last = events[-1] if events else None
    event_type = last.get("event_type") if last else None
    pid = last.get("pid") if last else None
    identity = last.get("process_identity") if last else None
    if event_type in (FleetRunEventType.PROCESS_STARTED, FleetRunEventType.TERMINATION_REQUESTED):
        if isinstance(pid, int) and isinstance(identity, str):
            verdict = _verdict(pid, identity)
            if verdict == "alive":
                assessment = "step_process_active"
                escalate = False
            elif verdict == "dead":
                assessment = "step_owner_lost"
                escalate = True
            else:
                assessment = "unverifiable"
                escalate = False
            return GameTapeLivenessObservation(
                fleet_run_id=fleet_run_id,
                lifecycle_state=lifecycle_state,
                assessment=assessment,
                observed_at=observed_at,
                run_owner_identity_recorded=False,
                last_event_sequence=last.get("sequence") if last else None,  # type: ignore[arg-type]
                last_event_type=str(event_type),
                escalate=escalate,
            )
        assessment = "unverifiable"
    elif event_type in _TRANSITION_EVENT_TYPES:
        assessment = "between_steps"
    else:
        assessment = "unverifiable"
    return GameTapeLivenessObservation(
        fleet_run_id=fleet_run_id,
        lifecycle_state=lifecycle_state,
        assessment=assessment,
        observed_at=observed_at,
        run_owner_identity_recorded=False,
        last_event_sequence=last.get("sequence") if last else None,  # type: ignore[arg-type]
        last_event_type=str(event_type) if event_type else None,
    )
