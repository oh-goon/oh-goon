from __future__ import annotations

from typing import TypedDict

from oh_goon.core.models.agent_review import AgentReviewRecord
from oh_goon.core.models.fleet_plan_evidence import PlanStepCancellationEvidence
from oh_goon.core.models.run_events import (
    AgentActivityEvent,
    DescendantsQuiescentEvent,
    FleetRunEvent,
    OutputAbandonedEvent,
    OutputFinalizedEvent,
    OutputQuarantinedEvent,
    ProcessExitedEvent,
    ProcessStartedEvent,
    ProcessStartingEvent,
    ProcessStateUnknownEvent,
    RepositoryStartedEvent,
    StepAttemptCreatedEvent,
    StepCancelledEvent,
    StepFailedEvent,
    StepReachedEvent,
    StepSkippedEvent,
    StepStartedEvent,
    StepSucceededEvent,
    TerminationRequestedEvent,
)
from oh_goon.core.product_identity import fleet_step_attempt_id
from oh_goon.core.vocabulary import FleetRunEventType


class LifecycleRootFields(TypedDict):
    sequence: int
    fleet_run_id: str
    repository_id: str
    operation_id: str


class _StepFields(LifecycleRootFields):
    step_id: str
    step_order: int


class _PhysicalFields(LifecycleRootFields):
    step_id: str | None
    step_order: int | None
    attempt_number: int | None
    step_attempt_id: str | None
    physical_execution_id: str
    workspace_materialization_id: str | None


class _StartedFields(_PhysicalFields):
    pid: int
    process_identity: str | None


class ReconciliationRootFields(TypedDict):
    sequence: int
    fleet_run_id: str


def _execution_lifecycle_event(
    event_type: FleetRunEventType,
    common: LifecycleRootFields,
    step_id: str | None,
    step_order: int | None,
    attempt_number: int | None,
    physical_execution_id: str | None,
    pid: int | None,
    process_identity: str | None,
    returncode: int | None,
    termination_reason: str | None = None,
    output_count: int | None = None,
    cancellation: PlanStepCancellationEvidence | None = None,
    workspace_materialization_id: str | None = None,
    review_record: AgentReviewRecord | None = None,
    activity: tuple[int, str] | None = None,
) -> FleetRunEvent:
    if cancellation is not None:
        if event_type is not FleetRunEventType.STEP_CANCELLED:
            raise ValueError("Cancellation evidence belongs only to STEP_CANCELLED")
        return StepCancelledEvent(
            event_type=event_type,
            step_id=step_id or "",
            step_order=step_order or 0,
            cancellation=cancellation,
            **common,
        )
    if event_type is FleetRunEventType.REPOSITORY_STARTED:
        return RepositoryStartedEvent(event_type=event_type, **common)
    step_common: _StepFields = {**common, "step_id": step_id or "", "step_order": step_order or 0}
    step_event = _step_event(
        event_type, step_common, attempt_number, returncode, review_record, activity
    )
    if step_event is not None:
        return step_event
    if any(value is not None for value in (step_id, step_order, attempt_number)):
        if step_id is None or step_order is None or attempt_number is None:
            raise ValueError("Physical Step execution requires complete Step/attempt scope")
        physical_step: _StepFields | None = {**common, "step_id": step_id, "step_order": step_order}
    else:
        physical_step = None
    return _physical_event(
        event_type,
        common,
        physical_step,
        attempt_number,
        physical_execution_id,
        pid,
        process_identity,
        returncode,
        termination_reason,
        output_count,
        workspace_materialization_id,
    )


def _step_event(
    event_type: FleetRunEventType,
    common: _StepFields,
    attempt_number: int | None,
    returncode: int | None,
    review_record: AgentReviewRecord | None = None,
    activity: tuple[int, str] | None = None,
) -> FleetRunEvent | None:
    if event_type is FleetRunEventType.AGENT_ACTIVITY:
        if attempt_number is None or activity is None:
            raise ValueError("AGENT_ACTIVITY requires attempt_number and activity")
        return AgentActivityEvent(
            event_type=event_type,
            attempt_number=attempt_number,
            event_count=activity[0],
            last_kind=activity[1],
            **common,
        )
    if event_type is FleetRunEventType.STEP_REACHED:
        return StepReachedEvent(event_type=event_type, **common)
    if event_type is FleetRunEventType.STEP_STARTED:
        return StepStartedEvent(event_type=event_type, **common)
    if event_type is FleetRunEventType.STEP_ATTEMPT_CREATED:
        if attempt_number is None:
            raise ValueError("STEP_ATTEMPT_CREATED requires attempt_number")
        return StepAttemptCreatedEvent(
            event_type=event_type,
            attempt_number=attempt_number,
            step_attempt_id=fleet_step_attempt_id(
                common["operation_id"], common["step_id"], attempt_number
            ),
            **common,
        )
    if event_type in {
        FleetRunEventType.STEP_SUCCEEDED,
        FleetRunEventType.STEP_FAILED,
        FleetRunEventType.STEP_SKIPPED,
        FleetRunEventType.STEP_CANCELLED,
    }:
        return _step_terminal(event_type, common, returncode, review_record)
    return None


def _step_terminal(
    event_type: FleetRunEventType,
    common: _StepFields,
    returncode: int | None,
    review_record: AgentReviewRecord | None = None,
) -> FleetRunEvent:
    if event_type is FleetRunEventType.STEP_SUCCEEDED:
        if returncode is None:
            raise ValueError("STEP_SUCCEEDED requires returncode")
        return StepSucceededEvent(
            event_type=event_type, returncode=returncode, review=review_record, **common
        )
    if event_type is FleetRunEventType.STEP_FAILED:
        if returncode is None:
            raise ValueError("STEP_FAILED requires returncode")
        return StepFailedEvent(event_type=event_type, returncode=returncode, **common)
    if event_type is FleetRunEventType.STEP_SKIPPED:
        return StepSkippedEvent(event_type=event_type, **common)
    return StepCancelledEvent.model_validate({"event_type": event_type, **common})


def _physical_event(
    event_type: FleetRunEventType,
    root: LifecycleRootFields,
    step: _StepFields | None,
    attempt_number: int | None,
    physical_execution_id: str | None,
    pid: int | None,
    process_identity: str | None,
    returncode: int | None,
    termination_reason: str | None,
    output_count: int | None,
    workspace_materialization_id: str | None = None,
) -> FleetRunEvent:
    if step is not None and attempt_number is None:
        raise ValueError(f"{event_type.value} requires attempt_number")
    if physical_execution_id is None:
        raise ValueError(f"{event_type.value} requires physical_execution_id")
    common: _PhysicalFields = {
        **root,
        "step_id": step["step_id"] if step is not None else None,
        "step_order": step["step_order"] if step is not None else None,
        "attempt_number": attempt_number,
        "step_attempt_id": fleet_step_attempt_id(
            root["operation_id"], step["step_id"], attempt_number
        )
        if step is not None and attempt_number is not None
        else None,
        "physical_execution_id": physical_execution_id,
        "workspace_materialization_id": workspace_materialization_id,
    }
    if event_type is FleetRunEventType.PROCESS_STARTING:
        return ProcessStartingEvent(event_type=event_type, **common)
    output = _output_event(event_type, common, output_count)
    if output is not None:
        return output
    if pid is None:
        raise ValueError(f"{event_type.value} requires pid")
    return _started_process_event(
        event_type,
        {**common, "pid": pid, "process_identity": process_identity},
        returncode,
        termination_reason,
    )


def _output_event(
    event_type: FleetRunEventType, common: _PhysicalFields, output_count: int | None
) -> FleetRunEvent | None:
    if event_type is FleetRunEventType.OUTPUT_FINALIZED:
        if output_count is None or output_count < 1:
            raise ValueError("OUTPUT_FINALIZED requires output_count")
        return OutputFinalizedEvent(event_type=event_type, output_count=output_count, **common)
    if event_type is FleetRunEventType.OUTPUT_ABANDONED:
        return OutputAbandonedEvent(
            event_type=event_type, reason="Physical attempt output was not finalized", **common
        )
    if event_type is FleetRunEventType.OUTPUT_QUARANTINED:
        return OutputQuarantinedEvent(
            event_type=event_type,
            reason="Physical attempt state is unknown; output cannot be trusted",
            **common,
        )
    return None


def _started_process_event(
    event_type: FleetRunEventType,
    common: _StartedFields,
    returncode: int | None,
    termination_reason: str | None,
) -> FleetRunEvent:
    if event_type is FleetRunEventType.PROCESS_STARTED:
        return ProcessStartedEvent(event_type=event_type, **common)
    if event_type is FleetRunEventType.TERMINATION_REQUESTED:
        if not termination_reason:
            raise ValueError("TERMINATION_REQUESTED requires termination_reason")
        return TerminationRequestedEvent(event_type=event_type, reason=termination_reason, **common)
    if event_type is FleetRunEventType.PROCESS_STATE_UNKNOWN:
        return ProcessStateUnknownEvent(
            event_type=event_type,
            reason="Controller restart cannot prove the state of the previously started process",
            **common,
        )
    if event_type is FleetRunEventType.PROCESS_EXITED:
        if returncode is None:
            raise ValueError("PROCESS_EXITED requires returncode")
        return ProcessExitedEvent(event_type=event_type, returncode=returncode, **common)
    if event_type is FleetRunEventType.DESCENDANTS_QUIESCENT:
        return DescendantsQuiescentEvent(event_type=event_type, **common)
    raise ValueError(f"Unsupported live execution lifecycle event: {event_type}")


def _execution_lifecycle_identity(event: FleetRunEvent) -> tuple[object, ...] | None:
    if isinstance(event, AgentActivityEvent):
        return (
            event.event_type,
            event.operation_id,
            event.step_id,
            event.attempt_number,
            event.event_count,
        )
    if isinstance(event, RepositoryStartedEvent):
        return (event.event_type, event.operation_id)
    if isinstance(event, (StepReachedEvent, StepStartedEvent)):
        return (event.event_type, event.operation_id, event.step_id)
    if isinstance(event, StepAttemptCreatedEvent):
        return (event.event_type, event.operation_id, event.step_id, event.attempt_number)
    if isinstance(
        event, (StepSucceededEvent, StepFailedEvent, StepSkippedEvent, StepCancelledEvent)
    ):
        return (event.event_type, event.operation_id, event.step_id)
    if isinstance(
        event,
        (
            ProcessStartingEvent,
            ProcessStartedEvent,
            TerminationRequestedEvent,
            ProcessStateUnknownEvent,
            ProcessExitedEvent,
            DescendantsQuiescentEvent,
            OutputFinalizedEvent,
            OutputAbandonedEvent,
            OutputQuarantinedEvent,
        ),
    ):
        return (event.event_type, event.step_attempt_id, event.physical_execution_id)
    return None


def _execution_lifecycle_payload(event: FleetRunEvent) -> dict[str, object]:
    return event.model_dump(
        mode="python",
        exclude={"sequence", "generated_at"},
    )


def reconciliation_lifecycle_event(
    event_type: FleetRunEventType,
    common: ReconciliationRootFields,
    operation_ids: tuple[str, ...] = (),
    reason: str | None = None,
) -> FleetRunEvent:
    if event_type is FleetRunEventType.RECONCILIATION_REQUIRED:
        if not reason:
            raise ValueError("RECONCILIATION_REQUIRED requires a reason")
        from oh_goon.core.models.run_events import ReconciliationRequiredEvent

        return ReconciliationRequiredEvent(
            **common, event_type=event_type, operation_ids=operation_ids, reason=reason
        )
    if event_type is FleetRunEventType.RECONCILIATION_STARTED:
        from oh_goon.core.models.run_events import ReconciliationStartedEvent

        return ReconciliationStartedEvent(**common, event_type=event_type)
    if event_type is FleetRunEventType.RECONCILIATION_COMPLETED:
        from oh_goon.core.models.run_events import ReconciliationCompletedEvent

        return ReconciliationCompletedEvent(**common, event_type=event_type)
    if event_type is FleetRunEventType.RECONCILIATION_FAILED:
        if not reason:
            raise ValueError("RECONCILIATION_FAILED requires a reason")
        from oh_goon.core.models.run_events import ReconciliationFailedEvent

        return ReconciliationFailedEvent(**common, event_type=event_type, reason=reason)
    raise ValueError(f"Unsupported reconciliation lifecycle event: {event_type.value}")
