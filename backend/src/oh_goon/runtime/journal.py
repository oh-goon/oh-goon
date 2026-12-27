from __future__ import annotations

import hmac
import os
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from pydantic import Field

from oh_goon.core.agent_campaign_settlement import (
    campaign_convergence_error,
    completed_phase_steps,
    regression_phase_context_error,
    regression_recovery,
    require_campaign_advancement,
    review_reuse_for,
)
from oh_goon.core.agent_goal_settlement import goal_history_error
from oh_goon.core.agent_provider_failover import (
    minimum_phase_runs,
    provider_failure_can_resume,
    provider_replacement_error,
    provider_route_error,
    provider_switch_error,
)
from oh_goon.core.agent_supervision import supervision_incident
from oh_goon.core.diagnostic_redaction import redact_diagnostic_text
from oh_goon.core.effect_attempts import LIVE_OWNED_EFFECT_STATUSES
from oh_goon.core.errors import (
    FleetPlanInvalid,
    InvalidRunTransition,
    JournalConflict,
    OwnershipLost,
    PiSessionBusy,
    PiSessionRefusalCode,
    StateConflict,
)
from oh_goon.core.execution_lifecycle_validation import pi_writer_step_settled
from oh_goon.core.game_tape_pi_session import project_pi_session_evidence
from oh_goon.core.models.agent_campaign_control import (
    AgentCampaignControlReceipt,
    AgentCampaignControlRequest,
)
from oh_goon.core.models.agent_notes import ParallelAgentTape
from oh_goon.core.models.agent_providers import (
    PiSessionHistoryUnqualified,
    PiSessionIdentityMismatch,
    PiSessionUnavailable,
)
from oh_goon.core.models.agent_repair import (
    MAX_AGENT_CAMPAIGN_MESSAGE_CHARS,
    TRUNCATED_AGENT_CAMPAIGN_MESSAGE,
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignPhase,
    AgentCampaignReadback,
    AgentCampaignRunEvidence,
    AgentRepairResult,
    AgentRepairStopReason,
)
from oh_goon.core.models.agent_review import AgentReviewRecord
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.branch_advance import is_branch_round_run_id
from oh_goon.core.models.fleet import OperationState
from oh_goon.core.models.fleet_plan import ResolvedCommandStep
from oh_goon.core.models.fleet_plan_evidence import PlanStepCancellationEvidence
from oh_goon.core.models.operation import FleetPlanOperationEvidence, OperationReport
from oh_goon.core.models.pi_session_storage import (
    PiSessionFileObservation,
    PiSessionInspection,
    PiSessionNativeObservation,
    PiSessionRetirementDirectoryIdentity,
    PiSessionWriterObservation,
)
from oh_goon.core.models.reconciliation import (
    RepositoryEffectAcknowledgementEvidence,
    RepositoryEffectReconciliationEvidence,
)
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.core.models.run import (
    FleetRunDetail,
    FleetRunFailure,
    FleetRunState,
)
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    ExplicitRepositoryScope,
    FleetRepositoryScope,
    FleetRunAdmissionIntent,
    require_concurrent_candidate_admission,
)
from oh_goon.core.models.run_events import (
    DescendantsQuiescentEvent,
    FleetRunEvent,
    FleetRunEventBatch,
    PiSessionContinuationOrigin,
    PiSessionRetiredEvent,
    PiSessionRetirementRequestedEvent,
    PiSessionWriterObservedEvent,
    PiSessionWriterReservedEvent,
    RepositoryCompletedEvent,
    RunAdmittedEvent,
    RunCancelledEvent,
    RunCancelRequestedEvent,
    RunCompletedEvent,
    RunFailedEvent,
    RunResourcesObservedEvent,
    RunStartedEvent,
    StepAttemptCreatedEvent,
    StorageMaintenanceRecordedEvent,
)
from oh_goon.core.models.run_resources import (
    RunConcurrencyAdmission,
    RunResourceEnvelopeEvidence,
    RunResourceEnvelopeObservation,
)
from oh_goon.core.models.storage_maintenance import FleetContentMaintenanceReceipt
from oh_goon.core.models.target import FleetPlanTarget, OperationTarget
from oh_goon.core.path_layouts import ApplicationStatePathLayout
from oh_goon.core.process_birth import ProcessBirthIdentity, observe_process_birth
from oh_goon.core.product_identity import pi_session_storage_id, stable_id
from oh_goon.core.run_projection import project_fleet_run_detail
from oh_goon.core.time import utc_now
from oh_goon.core.vocabulary import (
    FleetRunEventType,
    FleetRunSource,
    FleetRunStatus,
    FleetRunTerminalIntent,
    OperationAction,
)
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.runtime.database import ExistingDatabaseAppendContext, LocalDatabase
from oh_goon.runtime.journal_admission_validation import (
    _require_valid_readmission,
    _require_valid_rerun,
)
from oh_goon.runtime.journal_execution_lifecycle import (
    LifecycleRootFields,
    ReconciliationRootFields,
    _execution_lifecycle_event,
    _execution_lifecycle_identity,
    _execution_lifecycle_payload,
    reconciliation_lifecycle_event,
)
from oh_goon.runtime.journal_facts import (
    CampaignControl,
    CampaignController,
    CampaignControllerCommitted,
    FleetOperationCommitted,
    OperationCommitted,
    RunEventCommitted,
    SupervisionChange,
    SupervisionCommitted,
    SupervisionReason,
)
from oh_goon.runtime.journal_index import (
    campaign_control_error,
    require_pi_continuation_observation,
)
from oh_goon.runtime.journal_store import JournalFactStore
from oh_goon.runtime.journal_view import JournalReadView, PiSessionRetirementSource
from oh_goon.runtime.pi_session_storage import (
    inspect_recovered_pi_session_storage,
    pin_pi_session_retirement,
)

if TYPE_CHECKING:
    from oh_goon.integrations.fleet_plan_step_execution import StepLifecycleObserver
    from oh_goon.integrations.run_resource_envelope import VerifiedWorkerResourceClosure
    from oh_goon.runtime.execution import ExecutionSession
    from oh_goon.runtime.execution.sqlite_lease import ExecutionCustody


class RunResourceObservationContext(ImmutableModel):
    """Compact terminal child cut; never a substitute for original Run admission."""

    schema_version: Literal["run-resource-observation/v1"] = "run-resource-observation/v1"
    database: ExistingDatabaseAppendContext
    expected: RunResourceEnvelopeEvidence
    journal_revision: int = Field(ge=1)
    journal_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    last_run_sequence: int = Field(ge=2)
    terminal_status: Literal[
        FleetRunStatus.COMPLETED, FleetRunStatus.CANCELLED, FleetRunStatus.FAILED
    ]


def _admitted_event(
    fleet_run_id: str,
    intent: FleetRunAdmissionIntent,
    repository_scope: FleetRepositoryScope,
    targets: list[RepositoryIdentity],
) -> RunAdmittedEvent:
    return RunAdmittedEvent(
        event_type=FleetRunEventType.RUN_ADMITTED,
        sequence=1,
        fleet_run_id=fleet_run_id,
        source=intent.source,
        target=intent.target,
        capability=intent.capability,
        repository_scope=repository_scope,
        targets=tuple(targets),
        execution=intent.execution,
        repository_admissions=intent.repository_admissions,
        application_launch=intent.application_launch,
        scheduling=intent.scheduling,
    )


def _terminal_event(
    state: FleetRunState,
    fleet_run_id: str,
    sequence: int,
    intent: FleetRunTerminalIntent,
    failure: FleetRunFailure | None,
) -> FleetRunEvent:
    if state.status is FleetRunStatus.CANCELLING or intent is FleetRunTerminalIntent.CANCEL:
        return RunCancelledEvent(
            event_type=FleetRunEventType.RUN_CANCELLED,
            sequence=sequence,
            fleet_run_id=fleet_run_id,
        )
    if intent is FleetRunTerminalIntent.COMPLETE:
        return RunCompletedEvent(
            event_type=FleetRunEventType.RUN_COMPLETED,
            sequence=sequence,
            fleet_run_id=fleet_run_id,
        )
    if failure is None:
        raise InvalidRunTransition("Failed terminalization requires a structured failure")
    return RunFailedEvent(
        event_type=FleetRunEventType.RUN_FAILED,
        sequence=sequence,
        fleet_run_id=fleet_run_id,
        failure=failure,
    )


def _current_process_identity() -> str | None:
    birth = observe_process_birth()
    return f"{birth.boot_id}:{birth.start_ticks}" if birth is not None else None


def _campaign_controller_identity() -> tuple[ProcessBirthIdentity, tuple[int, int]]:
    birth = observe_process_birth()
    if birth is None:
        raise JournalConflict("Campaign controller process identity is unproven")
    try:
        # A mounted procfs from an ancestor namespace can number our PID differently.
        if os.readlink("/proc/self") != str(birth.pid):
            raise JournalConflict("Campaign controller PID differs from its procfs view")
        namespace = os.stat("/proc/self/ns/pid")
    except OSError as exc:
        raise JournalConflict("Campaign controller PID namespace is unproven") from exc
    return birth, (namespace.st_dev, namespace.st_ino)


class CampaignControlConflict(StateConflict):
    """Re-read the latest control receipt before deciding how to continue."""


class CampaignSupervisionStopped(JournalConflict):
    """This approval cannot initiate any more automatic work."""

    code = "CAMPAIGN_SUPERVISION_STOPPED"


def _require_free_campaign_run(
    connection: sqlite3.Connection, view: JournalReadView, run_id: str
) -> None:
    from oh_goon.runtime.parallel_agent_work import parallel_member_work_id_in

    if (
        view.run_detail(run_id) is not None
        or view.campaign_run_owner(run_id) is not None
        or is_branch_round_run_id(run_id)
        or parallel_member_work_id_in(connection, run_id) is not None
    ):
        raise JournalConflict("Campaign identity is already used or reserved for another Run")


class Journal:
    """Append-only SQLite writer for canonical operation and FleetRun facts."""

    def __init__(self, database: LocalDatabase) -> None:
        self._database = database
        self._facts = JournalFactStore(database)

    def read_view(self) -> JournalReadView:
        with self._database.transaction() as connection:
            return self.read_view_from_connection(connection)

    def read_view_from_connection(self, connection: sqlite3.Connection) -> JournalReadView:
        return self._facts.read_view(connection)

    def parallel_agent_tape(self, work_id: str) -> ParallelAgentTape:
        from oh_goon.runtime.agent_notes import AgentNotesStore

        return AgentNotesStore(self._database, self).tape(work_id)

    def change_supervision(
        self, *, expected_revision: int, reason: SupervisionReason, request_id: str
    ) -> SupervisionCommitted:
        """Stop automatic admissions, or reopen only for fresh explicit approvals."""
        change = SupervisionChange(
            expected_revision=expected_revision,
            reason=reason,
            request_id=request_id,
            recorded_at=utc_now(),
        )
        if request_id.startswith("incident."):
            raise JournalConflict("Reserved supervision request identity")
        with self._database.transaction(write=True) as connection:
            view = self._facts.read_view(connection)
            prior = view.supervision_change(request_id)
            if prior is not None:
                if (
                    prior.fact.expected_revision == expected_revision
                    and prior.fact.reason == reason
                ):
                    return prior
                raise JournalConflict("Supervision request ID is already bound to another decision")
            latest = view.supervision_change()
            if expected_revision != (latest.revision if latest else 0):
                raise JournalConflict("Supervision changed after inspection")
            if change.enabled and (latest is None or latest.fact.enabled):
                raise JournalConflict("Supervision is already available for new approvals")
            if change.enabled and any(
                isinstance(run.target, FleetPlanTarget)
                and run.target.agent_repair is not None
                and view.campaign_controller(run.target.agent_repair.repair_id) is not None
                for run in view.active_runs()
            ):
                raise JournalConflict("Drain or cancel active supervised Runs before reapproval")
            self._facts.append_campaign(connection, change)
            committed = self._facts.read_view(connection).supervision_change(request_id)
            if committed is None or committed.fact != change:
                raise JournalConflict("Supervision decision was not retained")
            return committed

    def require_supervision(self, campaign_id: str) -> int:
        view = self.read_view()
        latest = view.supervision_change()
        if (latest and not latest.fact.enabled) or view.supervision_stop(campaign_id):
            raise CampaignSupervisionStopped(
                "Supervision stopped. Inspect the original campaign before starting fresh work."
            )
        return latest.revision if latest else 0

    def begin_agent_campaign(
        self,
        intent: AgentCampaignIntent,
        *,
        recovery_digest: str | None = None,
        supervision_revision: int = 0,
    ) -> AgentCampaignReadback:
        """Retain original intent; this does not admit any child or resume work."""
        if intent.provider_routes and recovery_digest is None:
            raise JournalConflict("Provider failover requires supervised campaign recovery")
        if intent.goal is not None:
            if recovery_digest is None:
                raise JournalConflict("Goals require supervised campaign recovery")
            intent = AgentCampaignIntent.model_validate(intent.model_dump())
        with self._database.transaction(write=True) as connection:
            view = self._facts.read_view(connection)
            current = view.campaign(intent.campaign_id)
            if current.records:
                owner = view.campaign_controller(intent.campaign_id)
                if current.intent == intent and recovery_digest == (
                    owner.fact.recovery_digest if owner else None
                ):
                    return current
                raise JournalConflict("Campaign identity is already bound to another intent")
            if recovery_digest is not None:
                latest = view.supervision_change()
                if (latest and not latest.fact.enabled) or supervision_revision != (
                    latest.revision if latest else 0
                ):
                    raise CampaignSupervisionStopped("Supervision changed before campaign approval")
            if intent.review_reuse:
                self._require_review_reuse(connection, view, intent)
            _require_free_campaign_run(connection, view, intent.campaign_id)
            self._facts.append_campaign(connection, intent)
            if recovery_digest is not None:
                birth, namespace = _campaign_controller_identity()
                self._facts.append_campaign(
                    connection,
                    CampaignController(
                        campaign_id=intent.campaign_id,
                        expected_revision=self._facts.current_revision(connection),
                        previous_controller_revision=0,
                        recovery_digest=recovery_digest,
                        birth=birth,
                        pid_namespace=namespace,
                    ),
                )
            return self._facts.read_view(connection).campaign(intent.campaign_id)

    def campaign_recovery_digest(self, campaign_id: str) -> str | None:
        owner = self.read_view().campaign_controller(campaign_id)
        return owner.fact.recovery_digest if owner else None

    def agent_campaign_control(self, campaign_id: str) -> AgentCampaignControlReceipt | None:
        """Poll the existing verified cut cache without copying campaign or Run history."""
        return self.read_view().campaign_control(campaign_id)

    def control_agent_campaign(
        self, campaign_id: str, request: AgentCampaignControlRequest
    ) -> AgentCampaignControlReceipt:
        """Order one supervised control against claim, admission and decision publication."""
        request = AgentCampaignControlRequest.model_validate(request.model_dump())
        with self._database.transaction(write=True) as connection:
            view = self._facts.read_view(connection)
            current = view.campaign(campaign_id)
            for prior in current.controls:
                if prior.request_id == request.request_id:
                    if (
                        prior.action == request.action
                        and prior.authority_token == request.authority_token
                        and prior.expected_revision == request.expected_revision
                    ):
                        return prior
                    raise CampaignControlConflict("Campaign request ID already has another intent")
            if error := campaign_control_error(current, request):
                raise CampaignControlConflict(error)
            active = None
            if current.phases:
                last = current.phases[-1]
                detail = view.required_run_detail(last.fleet_run_id)
                target = detail.run.target
                if (
                    not isinstance(target, FleetPlanTarget)
                    or target.agent_repair != last.context
                    or last.context.repair_id != campaign_id
                    or target.execution_digest != last.execution_digest
                    or len(detail.run.targets) != 1
                    or current.intent is None
                    or detail.run.targets[0].repository_id != current.intent.repository_id
                ):
                    raise JournalConflict("Campaign control lacks the exact original Run")
                if not detail.run.status.terminal:
                    active = detail
            if request.action == "resume":
                if active is not None:
                    raise CampaignControlConflict("Resume requires the active Run to settle")
                self._require_campaign_continuation(connection, view, current, resuming=True)
            receipt = AgentCampaignControlReceipt(
                **request.model_dump(),
                campaign_id=campaign_id,
                revision=view.revision + 1,
                recorded_at=utc_now(),
                active_run_id=active.run.fleet_run_id if active else None,
            )
            self._facts.append_campaign(connection, CampaignControl(receipt=receipt))
            if request.action == "cancel" and active is not None:
                self._request_campaign_cancel_in(connection, active)
            if self._facts.read_view(connection).campaign_control(campaign_id) != receipt:
                raise JournalConflict("Campaign control publication is incomplete")
            return receipt

    def _request_campaign_cancel_in(
        self, connection: sqlite3.Connection, detail: FleetRunDetail
    ) -> None:
        """Request only the linked Fleet worker's stop. Never settle an orphan here."""
        from oh_goon.runtime.execution import ExecutionCoordinator

        if not detail.run.status.can_request_cancel:
            return
        execution = ExecutionCoordinator(self._database)
        run_id = detail.run.fleet_run_id
        lease = execution.retained_fleet_lease_in(connection, run_id)
        # A missing or recovery-only worker retains its own physical recovery
        # requirements. The durable campaign fence still prevents a successor.
        if (
            lease is None
            or lease.custody is None
            or lease.custody.phase not in {"ADMITTED_UNCLAIMED", "WORKER_OWNED"}
            or not isinstance(detail.execution, DirectFleetExecutionAdmission)
            or detail.execution.concurrency is not None
            or lease.concurrency_identity is not None
        ):
            return
        if (
            lease.custody.phase == "ADMITTED_UNCLAIMED"
            and execution.active_fleet_lease_in(connection, run_id) != lease
        ):
            # Generic cancellation can otherwise reclaim a dead unclaimed
            # reservation. Leave its original evidence to scoped recovery.
            return
        if execution.request_fleet_cancel_in(connection, run_id, defer_claimed_settlement=True):
            self.request_cancel_in(connection, run_id)

    def observe_campaign_worker(
        self, campaign_id: str, *, expected_revision: int
    ) -> ExecutionCustody | None:
        """Identify a surviving child without acquiring its lease or holding a DB lock."""
        from oh_goon.runtime.execution.sqlite_lease import SQLiteExecutionLeaseStore

        with self._database.transaction() as connection:
            view = self._facts.read_view(connection)
            current = view.campaign(campaign_id)
            owner = view.campaign_controller(campaign_id)
            if owner is None or current.latest_revision != expected_revision:
                raise FleetPlanInvalid("Campaign controller or selected phase changed")
            phase = current.records[-1].fact
            if not isinstance(phase, AgentCampaignPhase):
                raise FleetPlanInvalid("Campaign has no active phase to observe")
            if view.required_run_detail(phase.fleet_run_id).run.status.terminal:
                return None
            self._require_departed_controller(owner)
            lease = SQLiteExecutionLeaseStore(self._database).retained_fleet_lease_in(
                connection, phase.fleet_run_id
            )
            if lease is None or lease.custody is None or lease.custody.phase != "WORKER_OWNED":
                raise FleetPlanInvalid("Original Run has no confirmed worker to observe")
            return lease.custody

    def _require_departed_controller(
        self, owner: CampaignControllerCommitted
    ) -> tuple[ProcessBirthIdentity, tuple[int, int]]:
        from oh_goon.runtime.execution.lease_environment import SystemLeaseEnvironment

        birth, namespace = _campaign_controller_identity()
        if (
            owner.session_id == self._database.session_id
            or owner.fact.birth.boot_id != birth.boot_id
            or owner.fact.pid_namespace != namespace
            or SystemLeaseEnvironment().process_alive(owner.fact.birth.pid) is not False
        ):
            raise JournalConflict("Campaign controller is live or death is unproven")
        return birth, namespace

    def claim_agent_campaign(
        self, campaign_id: str, *, expected_revision: int, recovery_digest: str
    ) -> AgentCampaignReadback:
        """Transfer control under the same writer lock as phase/decision publication."""
        with self._database.transaction(write=True) as connection:
            view = self._facts.read_view(connection)
            current = view.campaign(campaign_id)
            owner = view.campaign_controller(campaign_id)
            if owner is None or recovery_digest != owner.fact.recovery_digest:
                raise JournalConflict("Campaign recovery was not authorized for this selection")
            if current.latest_revision != expected_revision or current.terminal_decision:
                raise JournalConflict("Campaign predecessor changed or is already terminal")
            if current.supervision_stop_revision is not None:
                raise CampaignSupervisionStopped(
                    "A stopped campaign cannot transfer automatic custody"
                )
            birth, namespace = self._require_departed_controller(owner)
            self._require_campaign_continuation(connection, view, current, resuming=False)
            self._facts.append_campaign(
                connection,
                CampaignController(
                    campaign_id=campaign_id,
                    expected_revision=expected_revision,
                    previous_controller_revision=owner.revision,
                    recovery_digest=recovery_digest,
                    birth=birth,
                    pid_namespace=namespace,
                ),
            )
            return self._facts.read_view(connection).campaign(campaign_id)

    def _require_campaign_continuation(
        self,
        connection: sqlite3.Connection,
        view: JournalReadView,
        current: AgentCampaignReadback,
        *,
        resuming: bool,
    ) -> None:
        last = current.records[-1].fact
        if (
            isinstance(last, AgentCampaignPhase)
            and last.context.phase in {"repair", "implementation"}
            and not provider_failure_can_resume(
                current, view.required_run_detail(last.fleet_run_id)
            )
        ):
            raise JournalConflict("Applied repair lacks a committed post-edit candidate identity")
        self._require_campaign_recovery_cut(connection, view, current)
        if current.intent is not None and current.intent.goal is not None:
            details = tuple(view.required_run_detail(p.fleet_run_id) for p in current.phases)
            # A custody claim can record a no-progress stop after expiry.
            # An operator resume must pass the actual no-progress deadline.
            if error := goal_history_error(current, details, now=utc_now() if resuming else None):
                raise JournalConflict(error)

    def _require_review_reuse(
        self, connection: sqlite3.Connection, view: JournalReadView, intent: AgentCampaignIntent
    ) -> None:
        """Authorize one linked review at the writer cut. Never reopen the parent."""
        reuse = intent.review_reuse
        assert reuse is not None
        parent = view.campaign(reuse.campaign_id)
        try:
            expected = review_reuse_for(
                parent,
                tuple(view.required_run_detail(p.fleet_run_id) for p in parent.phases),
                intent.provider_routes[0],
            )
        except FleetPlanInvalid as exc:
            raise JournalConflict(str(exc)) from exc
        original = parent.intent
        context = parent.phases[-1].context
        if (
            reuse != expected
            or original is None
            or intent.campaign_id != expected.switch.successor_run_id
            or intent.original_execution_digest != original.original_execution_digest
            or intent.repository_id != original.repository_id
            or intent.budget != original.budget
            or intent.write_roots != original.write_roots
            or intent.initial_step_ids != parent.phases[-1].selected_step_ids
            or (intent.candidate_identity, intent.scope_identity)
            != (context.candidate_identity, context.scope_identity)
            or intent.deadline_at <= reuse.switch.not_before
        ):
            raise JournalConflict("Review continuation differs from the accepted original scope")
        self._require_campaign_recovery_cut(
            connection, view, parent, reusing=expected.refused_review.fleet_run_id
        )

    def _require_campaign_recovery_cut(
        self,
        connection: sqlite3.Connection,
        view: JournalReadView,
        current: AgentCampaignReadback,
        *,
        reusing: str | None = None,
    ) -> None:
        """Prior work must be fully settled before transferring or using recovered control."""
        from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
        from oh_goon.runtime.execution.sqlite_lease import SQLiteExecutionLeaseStore

        intent = current.intent
        if (
            intent is None
            or not current.complete
            or (reusing is None and utc_now() >= intent.deadline_at)
        ):
            raise JournalConflict("Campaign intent is incomplete or its original deadline expired")
        if not current.phases and view.run_detail(current.campaign_id) is not None:
            raise JournalConflict("Initial campaign Run already exists without exact phase linkage")
        if view.campaign_results_invalidated(current):
            raise JournalConflict(
                "Campaign evidence was invalidated by a later operation or effect"
            )
        if any(
            effect.repository.repository_id == intent.repository_id
            for effect in RepositoryEffectAttemptStore(self._database).all_in(connection)
        ):
            raise JournalConflict("Campaign repository effects are unresolved")
        leases = SQLiteExecutionLeaseStore(self._database)
        for phase in current.phases:
            run_id = phase.fleet_run_id
            detail = view.required_run_detail(run_id)
            target = detail.run.target
            if (
                detail.run.status is not FleetRunStatus.COMPLETED
                or not isinstance(target, FleetPlanTarget)
                or target.agent_repair != phase.context
                or len(detail.operations) != 1
                or detail.operations[0].resource_settlement != "SETTLED"
                or run_id in view.pending_reconciliation_run_ids()
                or leases.retained_fleet_lease_in(connection, run_id) is not None
                or any(
                    event.event_type is FleetRunEventType.RUN_CANCEL_REQUESTED
                    for event in view.run_events(run_id).events
                )
            ):
                raise JournalConflict("Campaign Run is cancelled, active or unresolved")
            if (
                run_id != reusing
                and regression_recovery(detail) is None
                and not provider_failure_can_resume(current, detail)
            ):
                try:
                    completed_phase_steps(detail, target.plan)
                except FleetPlanInvalid as exc:
                    raise JournalConflict(
                        "Campaign phase lacks settled successful evidence"
                    ) from exc

    def agent_campaign(self, campaign_id: str) -> AgentCampaignReadback:
        return self.read_view().campaign(campaign_id)

    def agent_campaign_decision_inputs(
        self, campaign_id: str
    ) -> tuple[AgentCampaignReadback, tuple[AgentCampaignRunEvidence, ...], tuple[str, ...]]:
        """Supply bounded references from one verified cut; never run campaign policy."""
        view = self.read_view()
        current = view.campaign(campaign_id)
        settled = []
        unresolved = []
        for phase in current.phases:
            detail = view.required_run_detail(phase.fleet_run_id)
            if not detail.run.status.terminal:
                unresolved.append(phase.fleet_run_id)
                continue
            settled.append(
                AgentCampaignRunEvidence(
                    fleet_run_id=phase.fleet_run_id,
                    terminal_sequence=view.run_events(phase.fleet_run_id).events[-1].sequence,
                    operation_ids=tuple(item.provenance.operation_id for item in detail.operations),
                )
            )
        return current, tuple(settled), tuple(unresolved)

    def agent_campaign_result(self, campaign_id: str) -> AgentRepairResult:
        """Return the committed decision at one verified cut without running policy."""
        view = self.read_view()
        current = view.campaign(campaign_id)
        decision = current.terminal_decision
        intent = current.intent
        if decision is None or intent is None:
            raise JournalConflict("Campaign controller decision is missing or incomplete")
        assert decision.stop_reason is not None
        details = tuple(
            view.required_run_detail(item.fleet_run_id) for item in decision.consumed_runs
        )
        return AgentRepairResult(
            campaign_id,
            intent.budget,
            decision.stop_reason,
            details,
            decision.message,
            tuple(phase.fleet_run_id for phase in current.phases),
            decision.unresolved_run_ids,
            decision.decision_id,
            current.journal_revision,
            current,
        )

    def commit_agent_campaign_decision(
        self, decision: AgentCampaignDecision
    ) -> AgentCampaignReadback:
        with self._database.transaction(write=True) as connection:
            return self.commit_agent_campaign_decision_in(connection, decision)

    def commit_agent_campaign_decision_in(
        self, connection: sqlite3.Connection, decision: AgentCampaignDecision
    ) -> AgentCampaignReadback:
        """CAS one policy output against original settled child evidence."""
        if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
            raise JournalConflict("Campaign publication requires an existing SQLite transaction")
        message = redact_diagnostic_text(decision.message)
        if len(message) > MAX_AGENT_CAMPAIGN_MESSAGE_CHARS:
            message = TRUNCATED_AGENT_CAMPAIGN_MESSAGE
        decision = AgentCampaignDecision.model_validate(
            {**decision.model_dump(), "message": message}
        )
        view = self._facts.read_view(connection)
        current = view.campaign(decision.campaign_id)
        for record in current.records:
            fact = record.fact
            if isinstance(fact, AgentCampaignDecision) and fact.decision_id == decision.decision_id:
                if fact == decision:
                    return current
                raise JournalConflict("Campaign decision identity has conflicting content")
        self._require_campaign_writer(
            connection,
            view,
            current,
            decision.expected_revision,
            advancing=decision.stop_reason
            in {None, AgentRepairStopReason.CONVERGED, AgentRepairStopReason.TEST_PASSED},
        )
        intent = current.intent
        assert intent is not None
        phases = current.phases
        if decision.phase_ordinal != len(
            phases
        ) or decision.remaining_runs != intent.maximum_runs - len(phases):
            raise JournalConflict("Campaign decision changed exact phase membership or budget")
        expected_evidence = []
        unresolved = []
        stopped = False
        for phase in phases:
            detail = view.required_run_detail(phase.fleet_run_id)
            events = view.run_events(phase.fleet_run_id).events
            stopped = stopped or any(
                event.event_type is FleetRunEventType.RUN_CANCEL_REQUESTED for event in events
            )
            if not detail.run.status.terminal:
                unresolved.append(phase.fleet_run_id)
                continue
            expected_evidence.append(
                (
                    phase.fleet_run_id,
                    events[-1].sequence,
                    tuple(operation.provenance.operation_id for operation in detail.operations),
                )
            )
        if decision.unstarted_selection is not None:
            selected = decision.unstarted_selection
            previous = current.records[-1].fact
            expected_selection = (
                (intent.initial_phase, intent.initial_step_ids)
                if isinstance(previous, AgentCampaignIntent)
                else (previous.next_phase, previous.next_step_ids)
                if isinstance(previous, AgentCampaignDecision) and previous.stop_reason is None
                else None
            )
            if expected_selection != (selected.phase, selected.selected_step_ids):
                raise JournalConflict(
                    "Unstarted selection differs from the original selected phase/Step membership"
                )
            if (
                view.run_detail(selected.selected_run_id) is not None
                or (
                    isinstance(previous, AgentCampaignDecision)
                    and previous.provider_switch is not None
                    and selected.selected_run_id != previous.provider_switch.successor_run_id
                )
                or selected.phase_ordinal != len(phases) + 1
                or selected.phase_ordinal > intent.maximum_runs
            ):
                raise JournalConflict(
                    "Unstarted selection conflicts with an admitted identity or phase budget"
                )
        supplied_evidence = [
            (item.fleet_run_id, item.terminal_sequence, item.operation_ids)
            for item in decision.consumed_runs
        ]
        if supplied_evidence != expected_evidence or decision.unresolved_run_ids != tuple(
            unresolved
        ):
            raise JournalConflict(
                "Campaign decision does not reference its exact settled child results"
            )
        success = decision.stop_reason in {
            AgentRepairStopReason.CONVERGED,
            AgentRepairStopReason.TEST_PASSED,
        }
        if success and decision.unstarted_selection is not None:
            raise JournalConflict(
                "Campaign convergence cannot contain selected work that never started"
            )
        if decision.stop_reason is None or success:
            if unresolved or stopped:
                raise JournalConflict(
                    "Campaign advancement/convergence conflicts with accepted stop or unresolved work"
                )
            if not phases:
                raise JournalConflict(
                    "Campaign advancement/convergence requires settled child evidence"
                )
        if success:
            latest = phases[-1].context
            if (
                decision.candidate_identity != latest.candidate_identity
                or decision.scope_identity != latest.scope_identity
            ):
                raise JournalConflict(
                    "Campaign terminal candidate/scope differs from the exact final settled phase"
                )
            if (
                decision.stop_reason is AgentRepairStopReason.CONVERGED
                and latest.phase != intent.final_phase
            ):
                raise JournalConflict(
                    "Campaign convergence requires its final settled verification phase"
                )
        if decision.stop_reason is AgentRepairStopReason.TEST_PASSED:
            detail = view.required_run_detail(phases[-1].fleet_run_id)
            target = detail.run.target
            evidence = detail.operations[0].evidence if len(detail.operations) == 1 else None
            result = evidence.plan if isinstance(evidence, FleetPlanOperationEvidence) else None
            selected_command = (
                next(
                    (
                        step
                        for step in target.plan.steps
                        if step.step_id == decision.passed_test_step_id
                    ),
                    None,
                )
                if isinstance(target, FleetPlanTarget)
                else None
            )
            passed = (
                next(
                    (step for step in result.steps if step.step_id == decision.passed_test_step_id),
                    None,
                )
                if result is not None
                else None
            )
            if (
                not isinstance(selected_command, ResolvedCommandStep)
                or not isinstance(target, FleetPlanTarget)
                or target.agent_repair is None
                or target.agent_repair.phase is not None
                or result is None
                or result.plan_id != target.plan.plan_id
                or tuple((step.step_id, step.kind) for step in result.steps)
                != tuple((step.step_id, step.kind) for step in target.plan.steps)
                or passed is None
                or passed.status != "COMPLETED"
                or passed.settlement.outcome != "SUCCESS"
                or passed.settlement.cleanup != "VERIFIED"
                or passed.settlement.reason != "ACCEPTED_EXIT"
                or not passed.attempts
                or any(
                    step.status != "SKIPPED" and step.settlement.cleanup != "VERIFIED"
                    for step in result.steps
                )
                or any(
                    operation.resource_settlement == "UNRESOLVED"
                    for phase in phases
                    for operation in view.required_run_detail(phase.fleet_run_id).operations
                )
            ):
                raise JournalConflict(
                    "Test-passed decision lacks its exact accepted native test or settled cleanup"
                )
        if decision.stop_reason is None:
            if (
                not isinstance(current.records[-1].fact, AgentCampaignPhase)
                or not decision.remaining_runs
            ):
                raise JournalConflict(
                    "Campaign cannot publish a second successor or exceed its budget"
                )
            latest_detail = view.required_run_detail(phases[-1].fleet_run_id)
            marker = decision.regression_recovery
            if (
                intent.provider_routes
                and any(
                    isinstance(record.fact, AgentCampaignDecision) and record.fact.provider_switch
                    for record in current.records
                )
                and (
                    decision.next_phase
                    not in {"review", "adjudicate", "repair", "regression", "verification"}
                    or decision.remaining_runs
                    < minimum_phase_runs(
                        decision.next_phase, implement_first=intent.implement_first
                    )
                )
            ):
                raise JournalConflict(
                    "Provider campaign lacks budget for the selected continuation"
                )
            if decision.provider_switch is not None:
                if error := provider_switch_error(current, latest_detail, decision):
                    raise JournalConflict(error)
                _require_free_campaign_run(
                    connection, view, decision.provider_switch.successor_run_id
                )
            elif phases[-1].context.phase is not None and latest_detail.outcome.value != "SUCCESS":
                eligible = regression_recovery(latest_detail)
                if (
                    eligible is None
                    or marker != eligible
                    or decision.candidate_identity != eligible.candidate_identity
                    or decision.scope_identity != eligible.scope_identity
                ):
                    raise JournalConflict(
                        "Campaign advancement lacks exact safely settled regression recovery"
                    )
            elif marker is not None:
                raise JournalConflict("Campaign advancement contains spurious regression recovery")
            elif intent.provider_routes and phases[-1].context.phase == decision.next_phase:
                raise JournalConflict("Provider phase replay requires an exact switch decision")
            try:
                require_campaign_advancement(intent, latest_detail, decision)
            except FleetPlanInvalid as exc:
                raise JournalConflict(str(exc)) from exc
        if decision.stop_reason is AgentRepairStopReason.CONVERGED:
            error = campaign_convergence_error(
                current,
                tuple(view.required_run_detail(phase.fleet_run_id) for phase in phases),
                decision,
            )
            if error is not None:
                raise JournalConflict(error)
        elif (
            intent.goal is not None
            or decision.goal_progress is not None
            or decision.goal_proposal is not None
            or decision.stop_reason is AgentRepairStopReason.DECISION_REQUIRED
        ):
            error = goal_history_error(
                current,
                tuple(view.required_run_detail(phase.fleet_run_id) for phase in phases),
                decision=decision,
                now=utc_now() if decision.stop_reason is None else None,
            )
            if error is not None:
                raise JournalConflict(error)
        self._facts.append_campaign(connection, decision)
        return self._facts.read_view(connection).campaign(decision.campaign_id)

    def _require_campaign_writer(
        self,
        connection: sqlite3.Connection,
        view: JournalReadView,
        current: AgentCampaignReadback,
        expected_revision: int,
        *,
        advancing: bool,
    ) -> None:
        if current.intent is None or current.latest_revision != expected_revision:
            raise JournalConflict("Campaign predecessor revision changed or intent is missing")
        if current.terminal_decision is not None:
            raise JournalConflict("Campaign already has a committed terminal decision")
        if advancing and current.controls and current.controls[-1].action == "cancel":
            raise CampaignControlConflict("Campaign cancellation blocks advancement and success")
        if advancing and current.supervision_stop_revision is not None:
            raise CampaignSupervisionStopped("Supervision stopped before campaign advancement")
        owner = view.campaign_controller(current.campaign_id)
        if current.intent.provider_routes and owner is None:
            raise JournalConflict("Provider failover lacks original campaign supervision")
        if current.intent.goal is not None and owner is None:
            raise JournalConflict("Goal lacks original campaign supervision")
        session_id = owner.session_id if owner else current.records[0].session_id
        if session_id != self._database.session_id:
            raise JournalConflict("Campaign observation cannot resume a prior controller session")
        if owner is not None:
            if (owner.fact.birth, owner.fact.pid_namespace) != _campaign_controller_identity():
                raise JournalConflict("Campaign controller process identity changed")
            if advancing and (
                owner.fact.previous_controller_revision
                or current.intent.provider_routes
                or current.intent.goal is not None
            ):
                self._require_campaign_recovery_cut(connection, view, current)

    def _bind_agent_campaign_phase_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
        target: FleetPlanTarget,
        targets: list[RepositoryIdentity],
    ) -> None:
        context = target.agent_repair
        assert context is not None
        if context.campaign_revision is None:
            raise JournalConflict(
                "Campaign phase admission requires its committed predecessor revision"
            )
        view = self._facts.read_view(connection)
        current = view.campaign(context.repair_id)
        latest = view.campaign_control(context.repair_id)
        if latest is not None and latest.action != "resume":
            raise CampaignControlConflict("Campaign pause or cancellation prevents admission")
        if context.control_revision != (latest.revision if latest is not None else None):
            raise CampaignControlConflict("Campaign control revision changed before admission")
        self._require_campaign_writer(
            connection, view, current, context.campaign_revision, advancing=True
        )
        intent = current.intent
        assert intent is not None
        phases = current.phases
        if (
            context.attempt != len(phases) + 1
            or context.max_attempts != intent.maximum_runs
            or len(targets) != 1
            or targets[0].repository_id != intent.repository_id
            or context.limits.deadline_at != intent.deadline_at
            or context.limits.step_timeout_seconds != intent.budget.step_timeout_seconds
            or context.previous_run_id != (phases[-1].fleet_run_id if phases else None)
            or (not phases and fleet_run_id != context.repair_id)
            or context.write_roots != intent.write_roots
            or (
                context.phase is not None
                and context.original_execution_digest != intent.original_execution_digest
            )
        ):
            raise JournalConflict(
                "Campaign admission changed its original authority, budget or lineage"
            )
        previous = current.records[-1].fact
        details = tuple(view.required_run_detail(phase.fleet_run_id) for phase in phases)
        if intent.review_reuse and not phases:
            self._require_review_reuse(connection, view, intent)
            if utc_now() < intent.review_reuse.switch.not_before:
                raise JournalConflict("Native review backoff has not elapsed")
        if error := provider_route_error(current, target):
            raise JournalConflict(error)
        if phases:
            if (
                not isinstance(previous, AgentCampaignDecision)
                or previous.stop_reason is not None
                or previous.next_phase != (context.phase or "repair")
                or previous.next_step_ids != tuple(step.step_id for step in target.plan.steps)
                or previous.candidate_identity != context.candidate_identity
                or previous.scope_identity != context.scope_identity
            ):
                raise JournalConflict(
                    "Campaign phase lacks its exact committed advancement decision"
                )
            if previous.provider_switch is not None:
                if error := provider_replacement_error(
                    current, details, previous, target, fleet_run_id, utc_now()
                ):
                    raise JournalConflict(error)
        elif not isinstance(previous, AgentCampaignIntent) or (
            intent.initial_phase != (context.phase or "repair")
            or intent.initial_step_ids != tuple(step.step_id for step in target.plan.steps)
            or context.candidate_identity != intent.candidate_identity
            or context.scope_identity != intent.scope_identity
        ):
            raise JournalConflict(
                "Initial campaign admission differs from original selected candidate/scope"
            )
        error = regression_phase_context_error(current, details, target)
        if error is not None:
            raise JournalConflict(error)
        if intent.goal is not None:
            if error := goal_history_error(current, details, target=target, now=utc_now()):
                raise JournalConflict(error)
        self._facts.append_campaign(
            connection,
            AgentCampaignPhase(
                campaign_id=context.repair_id,
                expected_revision=current.latest_revision,
                fleet_run_id=fleet_run_id,
                context=context,
                execution_digest=target.execution_digest,
                selected_step_ids=tuple(step.step_id for step in target.plan.steps),
            ),
        )

    def commit_operation_in(
        self,
        connection: sqlite3.Connection,
        report: OperationReport,
    ) -> None:
        """Commit canonical operation evidence inside a caller-owned write transaction.

        Execution owners use this form so ownership proof and Journal mutation share one
        BEGIN IMMEDIATE boundary.  The Journal still owns validation and fact shape.
        """
        canonical = OperationReport.model_validate(report.model_dump(exclude_computed_fields=True))
        operation_id = canonical.provenance.operation_id
        view = self._facts.read_view(connection)
        existing = view.operation(operation_id)
        if existing is not None:
            if existing == canonical:
                return
            raise JournalConflict(
                f"Operation identity {operation_id} is already bound to another report"
            )
        fleet_run_id = canonical.provenance.fleet_run_id
        if fleet_run_id is None:
            self._facts.append_operation(connection, canonical)
            return
        run_events = view.run_events(fleet_run_id).events
        candidate = RepositoryCompletedEvent(
            event_type=FleetRunEventType.REPOSITORY_COMPLETED,
            sequence=len(run_events) + 1,
            fleet_run_id=fleet_run_id,
            operation_id=operation_id,
        )

        def resolver(candidate_id: str) -> OperationReport | None:
            if candidate_id == operation_id:
                return canonical
            return view.operation(candidate_id)

        project_fleet_run_detail([*run_events, candidate], resolver)
        self._facts.append_fleet_operation(connection, canonical, candidate)
        target = canonical.target
        if isinstance(target, FleetPlanTarget) and target.agent_repair is not None:
            campaign_id = target.agent_repair.repair_id
            if view.campaign_controller(campaign_id) is not None and (
                incident := supervision_incident(canonical)
            ):
                # Persist the original report and the admission stop together. If
                # either write fails, the transaction cannot publish a success.
                latest = view.supervision_change()
                self._facts.append_campaign(
                    connection,
                    SupervisionChange(
                        reason=incident,
                        campaign_id=campaign_id,
                        request_id=f"incident.{self._facts.current_revision(connection)}",
                        expected_revision=latest.revision if latest else 0,
                        recorded_at=utc_now(),
                    ),
                )

    def execution_lifecycle_observer(
        self, fleet_run_id: str, repository_id: str, operation_id: str
    ) -> StepLifecycleObserver:
        """Bind one runner callback to the exact durable run/repository attempt identity."""

        def observe(
            step_id: str,
            step_order: int,
            event_type: str,
            *,
            attempt_number: int | None = None,
            physical_execution_id: str | None = None,
            workspace_materialization_id: str | None = None,
            pid: int | None = None,
            process_identity: str | None = None,
            returncode: int | None = None,
            termination_reason: str | None = None,
            output_count: int | None = None,
            cancellation: PlanStepCancellationEvidence | None = None,
            review_record: AgentReviewRecord | None = None,
            activity: tuple[int, str] | None = None,
        ) -> None:
            self.record_execution_lifecycle(
                fleet_run_id=fleet_run_id,
                repository_id=repository_id,
                operation_id=operation_id,
                event_type=FleetRunEventType(event_type),
                step_id=step_id,
                step_order=step_order,
                attempt_number=attempt_number,
                physical_execution_id=physical_execution_id,
                workspace_materialization_id=workspace_materialization_id,
                pid=pid,
                process_identity=process_identity,
                returncode=returncode,
                termination_reason=termination_reason,
                output_count=output_count,
                cancellation=cancellation,
                review_record=review_record,
                activity=activity,
            )

        return observe

    def record_execution_lifecycle_in(
        self,
        connection: sqlite3.Connection,
        *,
        fleet_run_id: str,
        repository_id: str,
        operation_id: str,
        event_type: FleetRunEventType,
        step_id: str | None = None,
        step_order: int | None = None,
        attempt_number: int | None = None,
        physical_execution_id: str | None = None,
        workspace_materialization_id: str | None = None,
        pid: int | None = None,
        process_identity: str | None = None,
        returncode: int | None = None,
        termination_reason: str | None = None,
        output_count: int | None = None,
        cancellation: PlanStepCancellationEvidence | None = None,
        review_record: AgentReviewRecord | None = None,
        activity: tuple[int, str] | None = None,
    ) -> None:
        """Append one live lifecycle fact inside a caller-owned write transaction."""
        view = self._facts.read_view(connection)
        events = view.run_events(fleet_run_id).events
        common: LifecycleRootFields = dict(
            sequence=len(events) + 1,
            fleet_run_id=fleet_run_id,
            repository_id=repository_id,
            operation_id=operation_id,
        )
        candidate = _execution_lifecycle_event(
            event_type,
            common,
            step_id,
            step_order,
            attempt_number,
            physical_execution_id,
            pid,
            process_identity,
            returncode,
            termination_reason,
            output_count,
            cancellation,
            workspace_materialization_id,
            review_record,
            activity,
        )
        identity = _execution_lifecycle_identity(candidate)
        for existing in events:
            if _execution_lifecycle_identity(existing) != identity:
                continue
            if _execution_lifecycle_payload(existing) == _execution_lifecycle_payload(candidate):
                return
            raise JournalConflict(
                f"Conflicting lifecycle replay for {event_type.value}: {identity}"
            )
        project_fleet_run_detail([*events, candidate], view.operation)
        self._facts.append_run_event(connection, candidate)

    def record_execution_lifecycle(
        self,
        *,
        fleet_run_id: str,
        repository_id: str,
        operation_id: str,
        event_type: FleetRunEventType,
        step_id: str | None = None,
        step_order: int | None = None,
        attempt_number: int | None = None,
        physical_execution_id: str | None = None,
        workspace_materialization_id: str | None = None,
        pid: int | None = None,
        process_identity: str | None = None,
        returncode: int | None = None,
        termination_reason: str | None = None,
        output_count: int | None = None,
        cancellation: PlanStepCancellationEvidence | None = None,
        review_record: AgentReviewRecord | None = None,
        activity: tuple[int, str] | None = None,
    ) -> None:
        """Append one live execution transition to the canonical Fleet journal."""
        with self._database.transaction(write=True) as connection:
            self.record_execution_lifecycle_in(
                connection,
                fleet_run_id=fleet_run_id,
                repository_id=repository_id,
                operation_id=operation_id,
                event_type=event_type,
                step_id=step_id,
                step_order=step_order,
                attempt_number=attempt_number,
                physical_execution_id=physical_execution_id,
                workspace_materialization_id=workspace_materialization_id,
                pid=pid,
                process_identity=process_identity,
                returncode=returncode,
                termination_reason=termination_reason,
                output_count=output_count,
                cancellation=cancellation,
                review_record=review_record,
                activity=activity,
            )

    def reserve_pi_session_writer(
        self,
        session: ExecutionSession,
        *,
        repository_id: str,
        operation_id: str,
        step_id: str,
        attempt_number: int,
        history_receiver_proof: str | None,
        expected_prior_receiver_proof: str | None,
    ) -> PiSessionWriterReservedEvent:
        """Consume the original Step attempt once, before allocating writable Pi files."""
        fleet_run_id = session.require_fleet_run_id()

        def reserve(connection: sqlite3.Connection) -> PiSessionWriterReservedEvent:
            self._database.require_atomic_write_cut(connection)
            if session.cancel_requested_in(connection):
                raise OperationCancelledError("Fleet cancellation fences Pi writer reservation")
            view = self._facts.read_view(connection)
            events = view.run_events(fleet_run_id).events
            if any(isinstance(item, PiSessionWriterReservedEvent) for item in events):
                raise PiSessionBusy("Original Pi session writer lineage was already reserved")
            attempt = next(
                (
                    item
                    for item in events
                    if isinstance(item, StepAttemptCreatedEvent)
                    and item.repository_id == repository_id
                    and item.operation_id == operation_id
                    and item.step_id == step_id
                    and item.attempt_number == attempt_number
                ),
                None,
            )
            if attempt is None or attempt.attempt_number != 1:
                raise InvalidRunTransition("Pi writer requires the original first Step attempt")
            admission = events[0]
            assert isinstance(admission, RunAdmittedEvent)
            predecessor = _admitted_pi_session_predecessor(view, admission)
            continuation = None
            if predecessor is not None:
                prior, observed = predecessor
                if (
                    prior.history_receiver_proof is None
                    or history_receiver_proof is None
                    or expected_prior_receiver_proof is None
                    or not hmac.compare_digest(
                        prior.history_receiver_proof, expected_prior_receiver_proof
                    )
                ):
                    raise PiSessionHistoryUnqualified(
                        "The current inference credentials do not qualify for the selected Pi history"
                    )
                storage_id = prior.storage_id
                continuation = PiSessionContinuationOrigin(
                    prior_run_id=prior.fleet_run_id,
                    reservation_sequence=prior.sequence,
                    observation_sequence=observed.sequence,
                )
            else:
                storage_id = pi_session_storage_id(fleet_run_id, repository_id, step_id, 1)
            event = PiSessionWriterReservedEvent(
                event_type=FleetRunEventType.PI_SESSION_WRITER_RESERVED,
                fleet_run_id=fleet_run_id,
                sequence=len(events) + 1,
                repository_id=repository_id,
                operation_id=operation_id,
                step_id=step_id,
                attempt_number=1,
                attempt_sequence=attempt.sequence,
                storage_id=storage_id,
                lease_binding=_pi_session_lease_binding(session),
                continuation=continuation,
                history_receiver_proof=history_receiver_proof,
            )
            project_fleet_run_detail([*events, event], view.operation)
            self._facts.append_run_event(connection, event)
            return event

        return session.mutate(reserve)

    def require_pi_session_writer(
        self, session: ExecutionSession, reservation: PiSessionWriterReservedEvent
    ) -> None:
        """Fence writable allocation and launch against the original live owner."""

        def require_current(connection: sqlite3.Connection) -> None:
            if session.cancel_requested_in(connection):
                raise OperationCancelledError("Fleet cancellation fences Pi writer use")
            self._require_pi_session_writer_in(
                self._facts.read_view(connection), session, reservation
            )

        session.observe(require_current)

    def pi_session_continuation_source(
        self, session: ExecutionSession, reservation: PiSessionWriterReservedEvent
    ) -> tuple[PiSessionFileObservation, PiSessionNativeObservation]:
        """Transport only the original admitted predecessor facts to the claimed writer."""
        origin = reservation.continuation
        if origin is None:
            raise InvalidRunTransition("New Pi writer has no continuation source")

        def observe(
            connection: sqlite3.Connection,
        ) -> tuple[PiSessionFileObservation, PiSessionNativeObservation]:
            if session.cancel_requested_in(connection):
                raise OperationCancelledError("Fleet cancellation fences Pi continuation")
            view = self._facts.read_view(connection)
            self._require_pi_session_writer_in(view, session, reservation)
            previous = view.pi_session_origin_observation(origin).observation
            assert previous.file is not None and previous.file.sha256 is not None
            assert previous.session_id is not None and previous.leaf_id is not None
            return previous.file, PiSessionNativeObservation(
                session_id=previous.session_id, leaf_id=previous.leaf_id
            )

        return session.observe(observe)

    def observe_pi_session_writer(
        self,
        session: ExecutionSession,
        reservation: PiSessionWriterReservedEvent,
        *,
        observation: PiSessionWriterObservation,
    ) -> None:
        """Record bounded persistence evidence under the exact original writer fence."""

        def observe(connection: sqlite3.Connection) -> None:
            self._database.require_atomic_write_cut(connection)
            view = self._facts.read_view(connection)
            events = self._require_pi_session_writer_in(view, session, reservation)
            quiet = next(
                (
                    item
                    for item in events[reservation.sequence :]
                    if isinstance(item, DescendantsQuiescentEvent)
                    and item.physical_execution_id == observation.physical_execution_id
                ),
                None,
            )
            if quiet is None:
                raise InvalidRunTransition(
                    "Pi writer requires exact original process-tree quiescence"
                )
            # File observation and its hashing happen outside the write transaction.
            # Cancellation can win after the last filesystem fence and before this cut.
            current_observation = observation
            if observation.persistence == "observed" and session.cancel_requested_in(connection):
                current_observation = PiSessionWriterObservation(
                    physical_execution_id=observation.physical_execution_id,
                    persistence="unknown",
                )
            event = PiSessionWriterObservedEvent(
                event_type=FleetRunEventType.PI_SESSION_WRITER_OBSERVED,
                fleet_run_id=reservation.fleet_run_id,
                sequence=len(events) + 1,
                reservation_sequence=reservation.sequence,
                quiescent_sequence=quiet.sequence,
                observation=current_observation,
            )
            if current_observation.persistence == "observed":
                file = current_observation.file
                if file is None or file.sha256 is None:
                    raise InvalidRunTransition(
                        "New Pi persistence observations require exact file bytes"
                    )
                if file.save_verification != "pi_rpc_synced":
                    raise InvalidRunTransition(
                        "New Pi persistence observations require a verified native save"
                    )
            if reservation.continuation is not None:
                require_pi_continuation_observation(
                    event, view.pi_session_origin_observation(reservation.continuation)
                )
            project_fleet_run_detail([*events, event], view.operation)
            self._facts.append_run_event(connection, event)

        session.mutate(observe)

    @staticmethod
    def _require_pi_session_writer_in(
        view: JournalReadView, session: ExecutionSession, reservation: PiSessionWriterReservedEvent
    ) -> tuple[FleetRunEvent, ...]:
        if (
            session.recovery_only
            or reservation.fleet_run_id != session.require_fleet_run_id()
            or reservation.lease_binding != _pi_session_lease_binding(session)
        ):
            raise OwnershipLost("Pi writer differs from the original Fleet execution owner")
        batch = view.run_events(reservation.fleet_run_id)
        events = batch.events
        later = events[reservation.sequence :]
        if (
            batch.run.status not in {FleetRunStatus.RUNNING, FleetRunStatus.CANCELLING}
            or not 1 <= reservation.sequence <= len(events)
            or events[reservation.sequence - 1] != reservation
            or not view.pi_session_writer_is_head(reservation)
            or any(isinstance(item, PiSessionWriterObservedEvent) for item in later)
            or pi_writer_step_settled(reservation, later)
        ):
            raise OwnershipLost("Pi writer reservation is stale, settled, or unknown")
        return events

    def inspect_pi_session(self, fleet_run_id: str) -> PiSessionInspection:
        """Inspect exact private storage at this Journal cut without admitting work."""
        layout = ApplicationStatePathLayout.from_database(self._database.path)
        with self._database.transaction() as connection:
            view = self._facts.read_view(connection)
            historical = project_pi_session_evidence(view.required_run_detail(fleet_run_id))
            native = historical.native if historical is not None else None
            try:
                source = view.pi_session_retirement_source(fleet_run_id)
                if source.requested is not None:
                    return PiSessionInspection(
                        fleet_run_id=fleet_run_id,
                        native=native,
                        availability="unavailable",
                        retirement="verified" if source.retired is not None else "pending",
                        refusal_code=PiSessionRefusalCode.UNAVAILABLE,
                    )
                expected = source.observation.observation.file
                assert expected is not None
                if source.writer.history_receiver_proof is None:
                    raise PiSessionHistoryUnqualified(
                        "Selected Pi history has no verified inference recipient"
                    )
                with pin_pi_session_retirement(
                    layout=layout, storage_id=source.writer.storage_id, expected_file=expected
                ):
                    return PiSessionInspection(
                        fleet_run_id=fleet_run_id, native=native, availability="available"
                    )
            except PiSessionBusy:
                return PiSessionInspection(
                    fleet_run_id=fleet_run_id,
                    native=native,
                    availability="busy",
                    refusal_code=PiSessionRefusalCode.BUSY,
                )
            except PiSessionUnavailable as error:
                code = error.code
                availability: Literal["unavailable", "unverified", "orphaned"] = "unverified"
                if code in {
                    PiSessionRefusalCode.NO_PERSISTENT_SESSION,
                    PiSessionRefusalCode.UNAVAILABLE,
                    PiSessionRefusalCode.IDENTITY_MISMATCH,
                }:
                    availability = "unavailable"
                elif code is PiSessionRefusalCode.SETTLEMENT_UNCERTAIN:
                    writer = view.reconciled_pi_session_writer(fleet_run_id)
                    if writer is not None:
                        availability = inspect_recovered_pi_session_storage(
                            layout=layout, storage_id=writer.storage_id
                        )
                return PiSessionInspection(
                    fleet_run_id=fleet_run_id,
                    native=native,
                    availability=availability,
                    refusal_code=code,
                )

    def retire_pi_session(self, fleet_run_id: str) -> PiSessionRetiredEvent:
        """Revoke continuation durably before requesting exact private file removal."""
        source = self.read_view().pi_session_retirement_source(fleet_run_id)
        if source.retired is not None:
            return source.retired
        file = source.observation.observation.file
        assert file is not None
        pin_retirement = partial(
            pin_pi_session_retirement,
            layout=ApplicationStatePathLayout.from_database(self._database.path),
            storage_id=source.writer.storage_id,
            expected_file=file,
        )
        with ExitStack() as owned:
            try:
                pin = owned.enter_context(
                    pin_retirement(
                        expected_directory=(
                            source.requested.directory if source.requested is not None else None
                        )
                    )
                )
            except PiSessionUnavailable as error:
                if (
                    source.requested is not None
                    or error.code is not PiSessionRefusalCode.UNAVAILABLE
                ):
                    raise
                # Another authorized caller can unlink after this caller's first read.
                current = self.read_view().pi_session_retirement_source(fleet_run_id)
                if current.writer != source.writer or current.observation != source.observation:
                    raise OwnershipLost(
                        "Pi session retirement source changed before pinning"
                    ) from error
                if current.requested is None:
                    raise
                if current.retired is not None:
                    return current.retired
                pin = owned.enter_context(
                    pin_retirement(expected_directory=current.requested.directory)
                )
            request = self._request_pi_session_retirement(source, pin.directory)
            return self._finish_pi_session_retirement(request, pin.remove)

    def _request_pi_session_retirement(
        self, source: PiSessionRetirementSource, directory: PiSessionRetirementDirectoryIdentity
    ) -> PiSessionRetirementRequestedEvent:
        run_id = source.writer.fleet_run_id
        with self._database.transaction(write=True) as connection:
            view = self._facts.read_view(connection)
            current = view.pi_session_retirement_source(run_id)
            if current.writer != source.writer or current.observation != source.observation:
                raise OwnershipLost("Pi session retirement source changed before revocation")
            if current.requested is not None:
                if current.requested.directory != directory:
                    raise PiSessionIdentityMismatch(
                        "Pi retirement directory differs from its original request"
                    )
                return current.requested
            events = view.run_events(run_id).events
            request = PiSessionRetirementRequestedEvent(
                event_type=FleetRunEventType.PI_SESSION_RETIREMENT_REQUESTED,
                fleet_run_id=run_id,
                sequence=len(events) + 1,
                reservation_sequence=current.writer.sequence,
                observation_sequence=current.observation.sequence,
                directory=directory,
            )
            project_fleet_run_detail([*events, request], view.operation)
            self._facts.append_run_event(connection, request)
            return request

    def _finish_pi_session_retirement(
        self, request: PiSessionRetirementRequestedEvent, remove: Callable[[], None]
    ) -> PiSessionRetiredEvent:
        with self._database.transaction(write=True) as connection:
            view = self._facts.read_view(connection)
            current = view.pi_session_retirement_source(request.fleet_run_id)
            if current.requested != request:
                raise OwnershipLost("Pi retirement request changed before native removal")
            if current.retired is not None:
                return current.retired
            events = view.run_events(request.fleet_run_id).events
            retired = PiSessionRetiredEvent(
                event_type=FleetRunEventType.PI_SESSION_RETIRED,
                fleet_run_id=request.fleet_run_id,
                sequence=len(events) + 1,
                request_sequence=request.sequence,
            )
            project_fleet_run_detail([*events, retired], view.operation)
            remove()
            self._facts.append_run_event(connection, retired)
            return retired

    def record_storage_maintenance(
        self,
        *,
        fleet_run_id: str,
        repository_id: str,
        operation_id: str,
        receipt: FleetContentMaintenanceReceipt,
    ) -> None:
        with self._database.transaction() as connection:
            view = self._facts.read_view(connection)
            events = view.run_events(fleet_run_id).events
            candidate = StorageMaintenanceRecordedEvent(
                event_type=FleetRunEventType.STORAGE_MAINTENANCE_RECORDED,
                sequence=len(events) + 1,
                fleet_run_id=fleet_run_id,
                repository_id=repository_id,
                operation_id=operation_id,
                receipt=receipt,
            )
            project_fleet_run_detail([*events, candidate], view.operation)
            self._facts.append_run_event(connection, candidate)

    def capture_run_resource_observation_context(
        self, expected: RunResourceEnvelopeEvidence
    ) -> RunResourceObservationContext:
        """Capture the final verified child cut after its last runtime write."""
        with self._database.transaction() as connection:
            view = self._facts.read_view(connection)
            detail = view.required_run_detail(expected.fleet_run_id)
            if (
                not isinstance(detail.execution, DirectFleetExecutionAdmission)
                or detail.execution.resource_envelope != expected
            ):
                raise InvalidRunTransition(
                    "Native resource observation has no matching original admission"
                )
            if not detail.run.status.terminal:
                raise InvalidRunTransition("Run resource context requires a terminal original Run")
            if detail.resource_observation is not None:
                raise InvalidRunTransition("Run resource observation is already recorded")
            self._require_settled_resource_observation_in(connection, detail)
            events = view.run_events(expected.fleet_run_id).events
            revision, fact_hash = self._facts.current_head(connection)
            if revision != view.revision:
                raise JournalConflict("Run resource context differs from its verified Journal cut")
            return RunResourceObservationContext(
                database=self._database.capture_append_context(connection),
                expected=expected,
                journal_revision=revision,
                journal_hash=fact_hash,
                last_run_sequence=events[-1].sequence,
                terminal_status=cast(
                    Literal[
                        FleetRunStatus.COMPLETED, FleetRunStatus.CANCELLED, FleetRunStatus.FAILED
                    ],
                    detail.run.status,
                ),
            )

    def _require_settled_resource_observation_in(
        self,
        connection: sqlite3.Connection,
        detail: FleetRunDetail,
        *,
        physical_worker_scope: bool = False,
    ) -> None:
        from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore

        # Quarantined repository output remains unknown. A worker's independently
        # verified physical scope may close without upgrading those output facts.
        if (
            not detail.run.status.terminal
            or any(
                attempt.status in LIVE_OWNED_EFFECT_STATUSES
                for attempt in RepositoryEffectAttemptStore(self._database).by_fleet_run_in(
                    connection, detail.run.fleet_run_id
                )
            )
            or (
                not physical_worker_scope
                and any(report.resource_settlement == "UNRESOLVED" for report in detail.operations)
            )
        ):
            raise InvalidRunTransition("Run resource context requires settled original effects")

    def record_worker_resource_observation_in(
        self,
        connection: sqlite3.Connection,
        *,
        fleet_run_id: str,
        concurrency: RunConcurrencyAdmission,
        envelope: RunResourceEnvelopeEvidence | None,
        observation: RunResourceEnvelopeObservation,
        proof: VerifiedWorkerResourceClosure,
    ) -> RunResourceEnvelopeObservation:
        """Append original worker closure in its reservation-release writer cut."""
        self._database.require_atomic_write_cut(connection)
        from oh_goon.integrations.run_resource_envelope import VerifiedWorkerResourceClosure

        if type(proof) is not VerifiedWorkerResourceClosure or proof.observation != observation:
            raise InvalidRunTransition(
                "Worker resource observation lacks its original native verifier"
            )
        proof.require_matches(concurrency, envelope)
        view = self._facts.read_view(connection)
        detail = view.required_run_detail(fleet_run_id)
        if (
            not isinstance(detail.execution, DirectFleetExecutionAdmission)
            or detail.execution.concurrency != concurrency
            or concurrency.fleet_run_id != fleet_run_id
        ):
            raise InvalidRunTransition("Worker resource observation lacks its original admission")
        # Exact native worker closure settles only CPU/memory/PID occupancy.
        # Unknown storage/Mat/Step facts remain canonical and are not upgraded.
        self._require_settled_resource_observation_in(
            connection, detail, physical_worker_scope=True
        )
        existing = detail.resource_observation
        if existing is not None:
            if (
                existing.cleanup != "VERIFIED"
                or detail.worker_resource_envelope != envelope
                or existing.fleet_run_id != observation.fleet_run_id
                or existing.unit_name != observation.unit_name
                or existing.invocation_id != observation.invocation_id
            ):
                raise InvalidRunTransition(
                    "Worker resource closure differs from recorded convergence"
                )
            return existing
        events = view.run_events(fleet_run_id).events
        candidate = RunResourcesObservedEvent(
            event_type=FleetRunEventType.RUN_RESOURCES_OBSERVED,
            sequence=events[-1].sequence + 1,
            fleet_run_id=fleet_run_id,
            observation=observation,
            worker_resource_envelope=envelope,
        )
        project_fleet_run_detail([*events, candidate], view.operation)
        self._facts.append_run_event(connection, candidate)
        return observation

    @staticmethod
    def record_run_resource_observation_from_context(
        context: RunResourceObservationContext,
        observation: RunResourceEnvelopeObservation,
    ) -> None:
        """Append one final observation without runtime startup or global history reads."""
        expected = context.expected
        if (
            observation.fleet_run_id != expected.fleet_run_id
            or observation.unit_name != expected.unit_name
            or observation.invocation_id != expected.invocation_id
        ):
            raise InvalidRunTransition(
                "Native resource observation differs from original admission"
            )
        candidate = RunResourcesObservedEvent(
            event_type=FleetRunEventType.RUN_RESOURCES_OBSERVED,
            sequence=context.last_run_sequence + 1,
            fleet_run_id=expected.fleet_run_id,
            observation=observation,
        )
        with LocalDatabase.existing_append_transaction(context.database) as connection:
            JournalFactStore.append_run_event_at_head(
                connection,
                candidate,
                session_id=context.database.session_id,
                expected_revision=context.journal_revision,
                expected_hash=context.journal_hash,
            )

    def commit_effect_reconciliation_in(
        self,
        connection: sqlite3.Connection,
        evidence: RepositoryEffectReconciliationEvidence,
    ) -> None:
        """Append immutable recovery evidence inside the attempt CAS transaction."""
        view = self._facts.read_view(connection)
        if view.operation(evidence.effect.operation_id) is not None:
            raise JournalConflict(
                f"Cannot reconcile operation {evidence.effect.operation_id}: canonical report already exists"
            )
        self._facts.append_effect_reconciliation(connection, evidence)

    def commit_effect_acknowledgement_in(
        self,
        connection: sqlite3.Connection,
        evidence: RepositoryEffectAcknowledgementEvidence,
    ) -> None:
        """Append immutable operator acknowledgement in the quarantine-release transaction."""
        self._facts.append_effect_acknowledgement(connection, evidence)

    def run_details_changed_after(self, revision: int) -> tuple[int, tuple[FleetRunDetail, ...]]:
        """Return current details for Fleet runs touched after one Journal revision.

        This is a generic read-side observation boundary. Callers receive canonical current
        run details; execution never calls or waits for downstream observers.
        """
        if revision < 0:
            raise ValueError("Journal revision must be zero or greater")
        with self._database.transaction() as connection:
            current_revision = self._facts.current_revision(connection)
            if current_revision <= revision:
                return current_revision, ()
            changed = self._facts.load_entries_after(connection, revision)
            view = self.read_view_from_connection(connection)
            run_ids: set[str] = set()
            for entry in changed:
                if isinstance(entry, (RunEventCommitted, FleetOperationCommitted)):
                    run_ids.add(entry.event.fleet_run_id)
            details = tuple(
                detail
                for run_id in sorted(run_ids)
                if (detail := view.run_detail(run_id)) is not None
            )
            return view.revision, details

    def operation_reports_after(
        self, revision: int
    ) -> tuple[int, tuple[tuple[int, OperationReport], ...]]:
        """Return canonical operation reports after one revision for read projections."""
        if revision < 0:
            raise ValueError("Journal revision must be zero or greater")
        current, entries = self._facts.entries_after(revision)
        reports = tuple(
            (entry.revision, entry.report)
            for entry in entries
            if isinstance(entry, (OperationCommitted, FleetOperationCommitted))
        )
        return current, reports

    def operation(self, operation_id: str) -> OperationReport | None:
        return self.read_view().operation(operation_id)

    def require_operation(self, operation_id: str) -> OperationReport:
        return self.read_view().require_operation(operation_id)

    def current_capability(
        self,
        repository: Path | str,
        capability_id: str,
        target: OperationTarget | None = None,
    ) -> OperationState | None:
        return self.read_view().current_capability(repository, capability_id, target)

    def history(
        self,
        repository: Path | str,
        *,
        action: OperationAction | None = None,
    ) -> list[OperationReport]:
        return self.read_view().history(repository, action=action)

    def prepare_run_admission_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
        intent: FleetRunAdmissionIntent,
        repository_scope: FleetRepositoryScope,
        targets: list[RepositoryIdentity],
    ) -> RunAdmittedEvent:
        """M166 immutable pre-commit capture using the *operational Journal* owner.

        This is an observation/projection, not a persisted Run or permission to
        execute. It must run under the caller's SQLite transaction. The issuer
        path currently requires a previously committed Run and CANNOT consume
        this capture for live pre-work evidence yet (M167+).
        """
        admitted, _ = self._prepare_run_admission_in(
            connection,
            fleet_run_id,
            intent,
            repository_scope,
            targets,
        )
        return admitted

    def _prepare_run_admission_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
        intent: FleetRunAdmissionIntent,
        repository_scope: FleetRepositoryScope,
        targets: list[RepositoryIdentity],
    ) -> tuple[RunAdmittedEvent, FleetRunState]:
        if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
            raise JournalConflict(
                "pre-work Fleet admission requires an existing SQLite transaction"
            )
        view = self._facts.read_view(connection)
        active = view.active_runs()
        from oh_goon.runtime.parallel_agent_work import require_parallel_candidate_binding_in

        work_id = require_parallel_candidate_binding_in(
            connection, fleet_run_id=fleet_run_id, target=intent.target
        )
        concurrency = (
            intent.execution.concurrency
            if isinstance(intent.execution, DirectFleetExecutionAdmission)
            else None
        )
        if work_id is not None and concurrency is None:
            raise JournalConflict(
                "Parallel Agent work requires its original concurrent Run reservation"
            )
        if active and concurrency is None:
            raise JournalConflict(
                f"Fleet run {active[0].fleet_run_id} ({active[0].action.value}) is already "
                f"{active[0].status.value.lower()}"
            )
        if concurrency is not None:
            require_concurrent_candidate_admission(intent.target, concurrency)
            if concurrency.fleet_run_id != fleet_run_id:
                raise JournalConflict("Concurrent admission belongs to another Run")
            from oh_goon.runtime.execution.sqlite_lease import SQLiteExecutionLeaseStore

            leases = SQLiteExecutionLeaseStore(self._database)
            if leases.concurrency_in(connection, fleet_run_id) != concurrency:
                raise JournalConflict(
                    "Concurrent Journal publication lacks its original reservation"
                )
            assert isinstance(intent.target, FleetPlanTarget)
            candidate = intent.target.candidate_workspace
            assert candidate is not None
            allocated = {candidate.workspace.workspace_id, candidate.source_workspace.workspace_id}
            candidate_root = (candidate.workspace_device, candidate.workspace_inode)
            for lease in leases.retained_leases_in(connection):
                if lease.fleet_run_id == fleet_run_id:
                    continue
                if lease.kind != "FLEET" or lease.fleet_run_id is None:
                    raise JournalConflict(
                        "Concurrent Journal admission conflicts with Direct ownership"
                    )
                other = view.required_run_detail(lease.fleet_run_id)
                if (
                    not isinstance(other.execution, DirectFleetExecutionAdmission)
                    or other.execution.concurrency is None
                    or other.execution.concurrency.budget_identity != concurrency.budget_identity
                    or not isinstance(other.run.target, FleetPlanTarget)
                    or other.run.target.candidate_workspace is None
                ):
                    raise JournalConflict(
                        "Concurrent Journal admission differs from retained capacity"
                    )
                previous = other.run.target.candidate_workspace
                if allocated & {
                    previous.workspace.workspace_id,
                    previous.source_workspace.workspace_id,
                }:
                    raise JournalConflict(
                        "Concurrent Runs cannot share an owned candidate allocation"
                    )
                if candidate_root == (previous.workspace_device, previous.workspace_inode):
                    raise JournalConflict("Concurrent Runs cannot share a physical candidate root")
                if candidate.workspace.repository_id == previous.workspace.repository_id:
                    if work_id is None or previous.parallel_work_id != work_id:
                        raise JournalConflict(
                            "Concurrent Runs require distinct registered repository subjects "
                            "or the same admitted Parallel Agent work"
                        )
                    if (
                        candidate.workspace.base_revision != previous.workspace.base_revision
                        or candidate.source != previous.source
                    ):
                        raise JournalConflict(
                            "Parallel Agent Runs must share the exact captured base"
                        )
        if view.run_detail(fleet_run_id) is not None:
            raise JournalConflict(f"Fleet run already exists: {fleet_run_id}")
        reserved_by = view.campaign_run_owner(fleet_run_id)
        if reserved_by is not None and not (
            isinstance(intent.target, FleetPlanTarget)
            and intent.target.agent_repair is not None
            and intent.target.agent_repair.repair_id == reserved_by
            and (intent.target.agent_repair.attempt == 1) == (reserved_by == fleet_run_id)
        ):
            raise JournalConflict("Run identity is reserved for its original campaign")
        _require_valid_readmission(view, fleet_run_id, intent, repository_scope, targets)
        _require_valid_rerun(view, fleet_run_id, intent, repository_scope, targets)
        admitted = _admitted_event(fleet_run_id, intent, repository_scope, targets)
        _admitted_pi_session_predecessor(view, admitted)
        state = project_fleet_run_detail([admitted], view.operation).run
        return admitted, state

    def admit_run_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
        intent: FleetRunAdmissionIntent,
        repository_scope: FleetRepositoryScope,
        targets: list[RepositoryIdentity],
    ) -> FleetRunState:
        # The live legacy admission and the future pre-work projection MUST
        # share this validator/event constructor. Do not create a second owner.
        admitted, state = self._prepare_run_admission_in(
            connection,
            fleet_run_id,
            intent,
            repository_scope,
            targets,
        )
        if intent.source is FleetRunSource.SCHEDULED:
            from oh_goon.runtime.schedule_executions import ScheduleExecutionStore

            if (
                intent.schedule_run_id is None
                or len(targets) != 1
                or not isinstance(repository_scope, ExplicitRepositoryScope)
                or len(repository_scope.repository_ids) != 1
            ):
                raise JournalConflict("Scheduled admission requires one exact repository child")
            assert isinstance(intent.target, FleetPlanTarget)
            ScheduleExecutionStore(self._database).bind_admitted_child_in(
                connection,
                schedule_run_id=intent.schedule_run_id,
                repository_id=repository_scope.repository_ids[0],
                fleet_run_id=fleet_run_id,
                capability=intent.capability,
                target=intent.target,
            )
        if isinstance(intent.target, FleetPlanTarget) and intent.target.agent_repair is not None:
            self._bind_agent_campaign_phase_in(connection, fleet_run_id, intent.target, targets)
        self._facts.append_run_event(connection, admitted)
        return state

    def start_run_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
    ) -> FleetRunState:
        view = self._facts.read_view(connection)
        events = view.run_events(fleet_run_id).events
        candidate = RunStartedEvent(
            event_type=FleetRunEventType.RUN_STARTED,
            sequence=len(events) + 1,
            fleet_run_id=fleet_run_id,
            owner_pid=os.getpid(),
            owner_process_identity=_current_process_identity(),
        )
        state = project_fleet_run_detail([*events, candidate], view.operation).run
        self._facts.append_run_event(connection, candidate)
        return state

    def record_reconciliation_lifecycle_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
        event_type: FleetRunEventType,
        *,
        operation_ids: tuple[str, ...] = (),
        reason: str | None = None,
    ) -> FleetRunState:
        """Persist controller-recovery lifecycle in the same canonical run journal."""
        view = self._facts.read_view(connection)
        events = list(view.run_events(fleet_run_id).events)
        common: ReconciliationRootFields = dict(sequence=len(events) + 1, fleet_run_id=fleet_run_id)
        try:
            candidate = reconciliation_lifecycle_event(event_type, common, operation_ids, reason)
        except ValueError as exc:
            raise JournalConflict(str(exc)) from exc
        state = project_fleet_run_detail([*events, candidate], view.operation).run
        self._facts.append_run_event(connection, candidate)
        return state

    def request_cancel_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
    ) -> FleetRunState:
        view = self._facts.read_view(connection)
        events = view.run_events(fleet_run_id).events
        candidate = RunCancelRequestedEvent(
            event_type=FleetRunEventType.RUN_CANCEL_REQUESTED,
            sequence=len(events) + 1,
            fleet_run_id=fleet_run_id,
        )
        state = project_fleet_run_detail([*events, candidate], view.operation).run
        self._facts.append_run_event(connection, candidate)
        return state

    def terminalize_run_in(
        self,
        connection: sqlite3.Connection,
        fleet_run_id: str,
        intent: FleetRunTerminalIntent,
        failure: FleetRunFailure | None = None,
    ) -> FleetRunState:
        view = self._facts.read_view(connection)
        batch = view.run_events(fleet_run_id)
        state = batch.run
        if state.status.terminal:
            return state
        events = list(batch.events)
        if (
            intent is FleetRunTerminalIntent.CANCEL
            and state.status is not FleetRunStatus.CANCELLING
        ):
            requested = RunCancelRequestedEvent(
                event_type=FleetRunEventType.RUN_CANCEL_REQUESTED,
                sequence=len(events) + 1,
                fleet_run_id=fleet_run_id,
            )
            state = project_fleet_run_detail([*events, requested], view.operation).run
            self._facts.append_run_event(connection, requested)
            events.append(requested)
        candidate = _terminal_event(state, fleet_run_id, len(events) + 1, intent, failure)
        terminal = project_fleet_run_detail([*events, candidate], view.operation).run
        self._facts.append_run_event(connection, candidate)
        return terminal

    def active_run(self) -> FleetRunState | None:
        return self.read_view().active_run()

    def active_run_detail(self) -> FleetRunDetail | None:
        return self.read_view().active_run_detail()

    def active_runs(self) -> tuple[FleetRunState, ...]:
        return self.read_view().active_runs()

    def active_run_details(self) -> tuple[FleetRunDetail, ...]:
        return self.read_view().active_run_details()

    def run_events(
        self, fleet_run_id: str, after: int = 0, *, limit: int | None = None
    ) -> FleetRunEventBatch:
        return self.read_view().run_events(fleet_run_id, after, limit=limit)


def _pi_session_lease_binding(session: ExecutionSession) -> str:
    return stable_id(
        "pi-writer",
        {"run": session.require_fleet_run_id(), "lease": session.original_fleet_lease_token()},
    )


def _admitted_pi_session_predecessor(
    view: JournalReadView, admission: RunAdmittedEvent
) -> tuple[PiSessionWriterReservedEvent, PiSessionWriterObservedEvent] | None:
    target = admission.target
    native = target.plan.native_agent if isinstance(target, FleetPlanTarget) else None
    if native is None or native.session is None or native.session.mode != "continue":
        return None
    assert native.session.prior_run_id is not None
    return view.pi_session_predecessor(native.session.prior_run_id, admission)
