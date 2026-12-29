from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TypeVar

from oh_goon.core.capability_model import ResolvedCapabilityIntent
from oh_goon.core.errors import (
    ExecutorGenerationSuperseded,
    ExecutorPlacementLost,
    ExecutorTrustRevoked,
    OwnershipLost,
    StateConflict,
)
from oh_goon.core.models.agent_providers import PiSessionUnavailable, ResolvedAgentModel
from oh_goon.core.models.capability import CapabilitySnapshot
from oh_goon.core.models.effect_attempt import (
    ClaimedRepositoryEffectAttempt,
    RepositoryEffectAttempt,
)
from oh_goon.core.models.fleet_plan_evidence import PlanIsolationBackendEvidence
from oh_goon.core.models.operation import OperationExecution
from oh_goon.core.models.pi_session_storage import PI_SESSION_NEW_FILE
from oh_goon.core.models.repository import ApplicationSubject, IncludedRepositoryCatalogEntry
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_admission import PlanRepositoryAdmissionEvidence
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.models.termination import TerminationSignal
from oh_goon.core.path_layouts import ApplicationStatePathLayout
from oh_goon.core.ports.agent_notes import AgentNotesForStep
from oh_goon.core.ports.capability_runner import CapabilityExecutionRequest, PreparedRunnerExecution
from oh_goon.core.ports.local_lace_intent import LocalLaceIntentReservation
from oh_goon.core.ports.pi_session_writer import PiSessionWriter, ReservedPiSessionWriter
from oh_goon.core.product_identity import repository_attempt_operation_id
from oh_goon.core.vocabulary import EffectAttemptStatus, EffectBoundaryKind, FleetRunEventType
from oh_goon.engine.command import CommandProcessLifecycleEvent, observe_command_processes
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.engine.git import GitService
from oh_goon.runtime.agent_notes import AgentNotesStore
from oh_goon.runtime.database import DatabasePathIdentityLost
from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
from oh_goon.runtime.execution import ExecutionSession
from oh_goon.runtime.fault_injection import FaultInjector, FaultPoint, NoFaultInjector
from oh_goon.runtime.journal import Journal
from oh_goon.runtime.parallel_agent_work import parallel_notes_enabled_in
from oh_goon.runtime.pi_session_receiver import pi_history_receiver_proofs
from oh_goon.runtime.pi_session_storage import observe_pi_session_file, pin_pi_session_directory
from oh_goon.services.capability_executor import CapabilityExecutor
from oh_goon.services.repository_effect_fence import RepositoryEffectFence
from oh_goon.services.repository_effect_preparation import mutate_pre_effect_attempt
from oh_goon.services.repository_effect_settlement import (
    RepositoryEffectInterruptionDisposition,
    RepositoryEffectInterruptionEvidence,
    RepositoryEffectSettlement,
)


class RepositoryEffectExecution:
    """The single executable lifecycle for physical repository effects.

    Direct and Fleet differ only in admission/provenance and in whether settling one
    repository also closes the process-wide execution lease.  Fencing, effect start,
    runner execution, canonical commit, and uncertainty classification are owned here
    exactly once.
    """

    def __init__(
        self,
        executor: CapabilityExecutor,
        journal: Journal,
        attempts: RepositoryEffectAttemptStore,
        git: GitService,
        *,
        faults: FaultInjector | None = None,
        effect_fence: RepositoryEffectFence,
        settlement: RepositoryEffectSettlement,
        state_paths: ApplicationStatePathLayout | None = None,
        agent_notes: AgentNotesStore | None = None,
    ) -> None:
        self._executor = executor
        self._journal = journal
        self._attempts = attempts
        self._git = git
        self._faults = faults or NoFaultInjector()
        self._effect_fence = effect_fence
        self._settlement = settlement
        self._state_paths = state_paths
        self._agent_notes = agent_notes

    def effect_boundary(self, intent: ResolvedCapabilityIntent) -> EffectBoundaryKind:
        return self._executor.effect_boundary(intent)

    def execute_direct_claimed(
        self,
        *,
        attempt: ClaimedRepositoryEffectAttempt,
        intent: ResolvedCapabilityIntent,
        session: ExecutionSession,
    ) -> OperationExecution:
        """Execute the one physical lifecycle after Direct admission has claimed it."""
        return self._execute_claimed(
            attempt=attempt,
            intent=intent,
            session=session,
            claim_fault=FaultPoint.AFTER_DIRECT_ATTEMPT_CLAIM,
            effect_started_fault=FaultPoint.AFTER_DIRECT_EFFECT_STARTED,
            close_execution=True,
        )

    def execute_fleet_target(
        self,
        intent: ResolvedCapabilityIntent,
        capability: CapabilitySnapshot,
        entry: IncludedRepositoryCatalogEntry | ApplicationSubject,
        session: ExecutionSession,
        isolation_backend: PlanIsolationBackendEvidence | None = None,
        *,
        repository_admission: PlanRepositoryAdmissionEvidence | None = None,
        validate_authority_in: Callable[[sqlite3.Connection], None] | None = None,
        activity: Callable[[str], None] | None = None,
        local_lace_intent_for: Callable[..., LocalLaceIntentReservation] | None = None,
        admitted_run: FleetRunDetail | None = None,
    ) -> OperationExecution:
        """Execute one Fleet target under the already-admitted Fleet owner."""
        fleet_run_id = session.require_fleet_run_id()
        subject = entry if isinstance(entry, ApplicationSubject) else entry.repository
        operation_id = repository_attempt_operation_id(fleet_run_id, subject.subject_id)

        def observe(event: CommandProcessLifecycleEvent) -> None:
            session.mutate(
                lambda connection: self._journal.record_execution_lifecycle_in(
                    connection,
                    fleet_run_id=fleet_run_id,
                    repository_id=subject.subject_id,
                    operation_id=operation_id,
                    event_type=FleetRunEventType(event.kind),
                    physical_execution_id=event.physical_execution_id,
                    workspace_materialization_id=event.workspace_materialization_id,
                    pid=event.pid,
                    process_identity=event.process_identity,
                    returncode=event.returncode,
                    termination_reason=event.termination_reason,
                )
            )

        # Native preparation (including the first Git fingerprint) belongs to
        # this admitted operation too. Explicit Step observers take precedence.
        with observe_command_processes(observe):
            return self._execute_fleet_target(
                intent,
                capability,
                entry,
                session,
                isolation_backend,
                operation_id=operation_id,
                repository_admission=repository_admission,
                validate_authority_in=validate_authority_in,
                activity=activity,
                local_lace_intent_for=local_lace_intent_for,
                admitted_run=admitted_run,
            )

    def _execute_fleet_target(
        self,
        intent: ResolvedCapabilityIntent,
        capability: CapabilitySnapshot,
        entry: IncludedRepositoryCatalogEntry | ApplicationSubject,
        session: ExecutionSession,
        isolation_backend: PlanIsolationBackendEvidence | None,
        *,
        operation_id: str,
        repository_admission: PlanRepositoryAdmissionEvidence | None,
        validate_authority_in: Callable[[sqlite3.Connection], None] | None,
        activity: Callable[[str], None] | None,
        local_lace_intent_for: Callable[..., LocalLaceIntentReservation] | None,
        admitted_run: FleetRunDetail | None,
    ) -> OperationExecution:
        if session.cancel_requested():
            raise OperationCancelledError("Fleet run cancellation requested")
        fleet_run_id = session.require_fleet_run_id()
        if isinstance(entry, ApplicationSubject):
            if (
                not isinstance(intent.target, FleetPlanTarget)
                or entry != intent.target.application
                or fleet_run_id != entry.fleet_run_id
                or validate_authority_in is None
                or repository_admission is not None
            ):
                raise StateConflict("Application effect has no matching claimed Run")
            repository: Path | ApplicationSubject = entry
            baseline = None
        else:
            repository = entry.repository.path
            if activity is not None:
                activity(f"Observing repository identity for {repository.name}")
            baseline = self._git.fingerprint(repository, session.cancel_requested)
            if activity is not None:
                activity(f"Repository identity observed for {repository.name}")

        kind = "application" if isinstance(entry, ApplicationSubject) else "repository"

        def claim(connection: sqlite3.Connection) -> ClaimedRepositoryEffectAttempt:
            if session.cancel_requested_in(connection):
                raise OperationCancelledError(
                    f"Fleet run cancellation requested before {kind} claim"
                )
            if validate_authority_in is not None:
                validate_authority_in(connection)
            return self._attempts.begin_fleet_in(
                connection,
                repository,
                capability,
                fleet_run_id=fleet_run_id,
                operation_id=operation_id,
                target=intent.target,
                baseline=baseline,
                effect_boundary=self.effect_boundary(intent),
            )

        if activity is not None:
            activity(f"Claiming {kind} execution attempt for {repository.name}")
        attempt = mutate_pre_effect_attempt(session, self._attempts, operation_id, claim)
        if activity is not None:
            activity(f"{kind.capitalize()} execution attempt claimed for {repository.name}")
        assert isinstance(attempt, ClaimedRepositoryEffectAttempt)
        return self._execute_claimed(
            attempt=attempt,
            intent=intent,
            session=session,
            claim_fault=FaultPoint.AFTER_REPOSITORY_CLAIMED,
            effect_started_fault=FaultPoint.AFTER_REPOSITORY_EFFECT_STARTED,
            close_execution=False,
            isolation_backend=isolation_backend,
            repository_admission=repository_admission,
            validate_authority_in=validate_authority_in,
            activity=activity,
            local_lace_intent_for=local_lace_intent_for,
            admitted_run=admitted_run,
        )

    def _execute_claimed(
        self,
        *,
        attempt: ClaimedRepositoryEffectAttempt,
        intent: ResolvedCapabilityIntent,
        session: ExecutionSession,
        claim_fault: FaultPoint,
        effect_started_fault: FaultPoint,
        close_execution: bool,
        isolation_backend: PlanIsolationBackendEvidence | None = None,
        repository_admission: PlanRepositoryAdmissionEvidence | None = None,
        validate_authority_in: Callable[[sqlite3.Connection], None] | None = None,
        activity: Callable[[str], None] | None = None,
        local_lace_intent_for: Callable[..., LocalLaceIntentReservation] | None = None,
        admitted_run: FleetRunDetail | None = None,
    ) -> OperationExecution:
        result: OperationExecution | None = None
        prepared = None
        active_claim: RepositoryEffectAttempt | None = None
        try:
            self._faults.hit(claim_fault)
            request = CapabilityExecutionRequest(
                attempt=attempt,
                definition=intent.definition,
                cancel_requested=session.cancel_requested,
                termination_requested=self._authority_termination_requested(
                    session, validate_authority_in
                ),
                isolation_backend=isolation_backend,
                repository_admission=repository_admission,
                local_lace_intent_for=local_lace_intent_for,
                admitted_run=admitted_run,
                require_execution_current=self._execution_current(
                    session, attempt, validate_authority_in, expected=lambda: active_claim
                ),
                require_settlement_current=self._execution_current(
                    session, attempt, validate_authority_in, check_cancellation=False
                ),
                pi_session_writer=self._pi_session_writer(session, attempt, repository_admission),
                agent_notes_for_step=self._agent_notes_factory(session, attempt),
            )
            if activity is not None:
                activity("Preparing immutable execution inputs for " + attempt.repository.name)
            prepared, bound = self._prepare(request, session=session)
            if activity is not None:
                activity(
                    "Execution inputs ready for " + attempt.repository.name + "; entering workload"
                )

            def start_effect(connection: sqlite3.Connection) -> RepositoryEffectAttempt:
                if validate_authority_in is not None:
                    validate_authority_in(connection)
                if isinstance(attempt.repository, ApplicationSubject):
                    if session.cancel_requested_in(connection):
                        raise OperationCancelledError("Application cancelled before effect start")
                    current = self._attempts.get_in(connection, attempt.operation_id)
                    if (
                        current != bound
                        or current.status is not EffectAttemptStatus.CLAIMED
                        or prepared is None
                        or current.execution_input_id is None
                        or current.execution_input_id != prepared.execution_input_id
                    ):
                        raise OwnershipLost(
                            "Application workspace binding changed before effect start"
                        )
                return self._start_effect_in(connection, attempt)

            active_claim = mutate_pre_effect_attempt(
                session,
                self._attempts,
                attempt.operation_id,
                start_effect,
            )
            self._faults.hit(effect_started_fault)
            result = self._executor.execute(prepared, request)
            self._faults.hit(FaultPoint.BEFORE_OPERATION_COMMIT)

            def commit_success(connection: sqlite3.Connection) -> None:
                if validate_authority_in is not None:
                    validate_authority_in(connection)
                if isinstance(attempt.repository, ApplicationSubject) and (
                    self._attempts.get_in(connection, attempt.operation_id) != active_claim
                    or session.cancel_requested_in(connection)
                    or prepared is None
                    or active_claim is None
                    or active_claim.execution_input_id != prepared.execution_input_id
                ):
                    raise OwnershipLost("Application claim changed before result settlement")
                self._settlement.commit_success_in(connection, result.report, attempt.operation_id)

            _settle(session, commit_success, close_execution=close_execution)
            self._record_post_settlement_maintenance(prepared, attempt)
            prepared = None
            return result
        except BaseException as exc:
            replayed = _canonical_execution_after_ambiguous_settlement(
                self._journal, attempt.operation_id, result, exc
            )
            if replayed is not None:
                return replayed
            if isinstance(exc, DatabasePathIdentityLost):
                # The durable database is the authority needed to record interruption
                # evidence. Once that exact admitted SQLite identity is lost, a second
                # settlement transaction cannot be trusted and can only mask the
                # primary identity failure with another fresh-open error. Preserve the
                # first diagnostic and leave recovery to the fail-closed DB owner.
                raise
            self._record_interruption(
                session,
                attempt.operation_id,
                error=exc,
                close_execution=close_execution,
            )
            raise
        finally:
            if prepared is not None:
                prepared.close()

    def _agent_notes_factory(
        self, session: ExecutionSession, attempt: ClaimedRepositoryEffectAttempt
    ) -> AgentNotesForStep | None:
        target = attempt.target
        candidate = target.candidate_workspace if isinstance(target, FleetPlanTarget) else None
        work_id = candidate.parallel_work_id if candidate is not None else None
        if work_id is None:
            return None
        run_id = session.require_fleet_run_id()
        enabled = session.observe(
            lambda connection: parallel_notes_enabled_in(connection, work_id, run_id)
        )
        if not enabled:
            return None
        if self._agent_notes is None:
            raise StateConflict("Admitted parallel notes have no original runtime owner")
        return partial(
            self._agent_notes.bind,
            session,
            work_id,
            attempt.repository.subject_id,
            attempt.operation_id,
        )

    def _pi_session_writer(
        self,
        session: ExecutionSession,
        attempt: ClaimedRepositoryEffectAttempt,
        admission: PlanRepositoryAdmissionEvidence | None,
    ) -> PiSessionWriter | None:
        target = attempt.target
        native = target.plan.native_agent if isinstance(target, FleetPlanTarget) else None
        if native is None or not native.uses_persistent_pi_session:
            return None
        layout = self._state_paths
        if layout is None or admission is None or attempt.fleet_run_id is None:
            raise PiSessionUnavailable("Pi writer requires original Fleet repository and storage")
        fleet_run_id = attempt.fleet_run_id
        assert native.session is not None
        prior_run_id = native.session.prior_run_id

        @contextmanager
        def reserve(
            step_id: str, attempt_number: int, model: ResolvedAgentModel
        ) -> Generator[ReservedPiSessionWriter, None, None]:
            repository = attempt.registered_repository
            receiver, expected_prior_receiver = pi_history_receiver_proofs(
                layout, model, run_id=fleet_run_id, prior_run_id=prior_run_id
            )
            reservation = self._journal.reserve_pi_session_writer(
                session,
                repository_id=repository.repository_id,
                operation_id=attempt.operation_id,
                step_id=step_id,
                attempt_number=attempt_number,
                history_receiver_proof=receiver,
                expected_prior_receiver_proof=expected_prior_receiver,
            )
            prior_file, prior_native = (
                self._journal.pi_session_continuation_source(session, reservation)
                if reservation.continuation is not None
                else (None, None)
            )
            with pin_pi_session_directory(
                layout=layout,
                fleet_run_id=reservation.fleet_run_id,
                repository=repository,
                repository_admission=admission,
                step_id=reservation.step_id,
                attempt_number=reservation.attempt_number,
                workspace=repository.path,
                require_current=partial(
                    self._journal.require_pi_session_writer, session, reservation
                ),
                storage_id=reservation.storage_id if prior_file is not None else None,
                prior_file=prior_file,
            ) as directory:
                yield ReservedPiSessionWriter(
                    directory=directory,
                    observe_file=partial(
                        observe_pi_session_file,
                        directory,
                        PI_SESSION_NEW_FILE.name,
                        prior_file=prior_file,
                    ),
                    settle=lambda observation: self._journal.observe_pi_session_writer(
                        session, reservation, observation=observation
                    ),
                    prior_native=prior_native,
                )

        return reserve

    @staticmethod
    def _authority_termination_requested(
        session: ExecutionSession,
        validate_authority_in: Callable[[sqlite3.Connection], None] | None,
    ) -> Callable[[], TerminationSignal | None] | None:
        if validate_authority_in is None:
            return None

        def observe() -> TerminationSignal | None:
            try:
                session.observe(validate_authority_in)
            except ExecutorTrustRevoked:
                return TerminationSignal(
                    cause="trust_revoke",
                    reason="executor_trust_revoked",
                )
            except ExecutorGenerationSuperseded:
                return TerminationSignal(
                    cause="operator",
                    reason="executor_generation_superseded",
                )
            except ExecutorPlacementLost:
                return TerminationSignal(
                    cause="operator",
                    reason="exact_executor_authority_lost",
                )
            except StateConflict:
                return TerminationSignal(
                    cause="operator",
                    reason="fleet_execution_authority_changed",
                )
            return None

        return observe

    def _execution_current(
        self,
        session: ExecutionSession,
        attempt: ClaimedRepositoryEffectAttempt,
        validate_authority_in: Callable[[sqlite3.Connection], None] | None,
        *,
        check_cancellation: bool = True,
        expected: Callable[[], RepositoryEffectAttempt | None] | None = None,
    ) -> Callable[[], None]:
        """Transport only the original claimed effect owner's current authority."""

        def require_current() -> None:
            def verify(connection: sqlite3.Connection) -> None:
                if check_cancellation and session.cancel_requested_in(connection):
                    raise OperationCancelledError("Candidate execution was cancelled before launch")
                if validate_authority_in is not None:
                    validate_authority_in(connection)
                current = self._attempts.get_in(connection, attempt.operation_id)
                if expected is not None and isinstance(attempt.repository, ApplicationSubject):
                    bound = expected()
                    if bound is not None and bound != current:
                        raise OwnershipLost("Application effect lost the admitted workspace lease")
                if current.identity != attempt.identity or current.status not in {
                    EffectAttemptStatus.CLAIMED,
                    EffectAttemptStatus.EFFECT_STARTED,
                }:
                    raise OwnershipLost("Candidate execution's original effect claim changed")

            session.observe(verify)

        return require_current

    def _start_effect_in(
        self, connection: sqlite3.Connection, attempt: ClaimedRepositoryEffectAttempt
    ) -> RepositoryEffectAttempt:
        """Cross EFFECT_STARTED and Fleet REPOSITORY_STARTED as one durable semantic cut."""
        started = self._attempts.start_effect_in(connection, attempt.operation_id)
        if attempt.fleet_run_id is not None:
            self._journal.record_execution_lifecycle_in(
                connection,
                fleet_run_id=attempt.fleet_run_id,
                repository_id=attempt.repository.subject_id,
                operation_id=attempt.operation_id,
                event_type=FleetRunEventType.REPOSITORY_STARTED,
            )
        return started

    def _prepare(
        self, request: CapabilityExecutionRequest, *, session: ExecutionSession
    ) -> tuple[PreparedRunnerExecution, RepositoryEffectAttempt]:
        """Freeze execution inputs under the one repository-effect lifecycle owner."""

        def verify() -> None:
            if isinstance(request.attempt.repository, ApplicationSubject):
                if request.require_execution_current is None:
                    raise StateConflict("Application execution requires live worker custody")
                request.require_execution_current()
                return
            self._effect_fence.verify(
                request.attempt.repository.path,
                request.attempt.repository_baseline,
                session.cancel_requested,
            )

        verify()
        with session.preparation_cancellation_observer() as observe_preparation_cancellation:
            prepared = self._executor.prepare(
                replace(request, cancel_requested=observe_preparation_cancellation)
            )
        try:
            bound: RepositoryEffectAttempt = request.attempt
            execution_input_id = prepared.execution_input_id
            if execution_input_id is not None:
                bound = mutate_pre_effect_attempt(
                    session,
                    self._attempts,
                    request.attempt.operation_id,
                    lambda connection: self._attempts.bind_execution_input_in(
                        connection, request.attempt.operation_id, execution_input_id
                    ),
                )
            verify()
            return prepared, bound
        except BaseException:
            prepared.close()
            raise

    def _record_post_settlement_maintenance(
        self, prepared: PreparedRunnerExecution, attempt: ClaimedRepositoryEffectAttempt
    ) -> None:
        prepared.close()
        receipt = getattr(prepared, "maintenance_receipt", None)
        if receipt is None or attempt.fleet_run_id is None:
            return
        self._journal.record_storage_maintenance(
            fleet_run_id=attempt.fleet_run_id,
            repository_id=attempt.repository.subject_id,
            operation_id=attempt.operation_id,
            receipt=receipt,
        )

    def _record_interruption(
        self,
        session: ExecutionSession,
        operation_id: str,
        *,
        error: BaseException,
        close_execution: bool,
    ) -> None:
        note = (
            "Execution ended after externally visible effects could have started "
            f"but before a canonical report was committed: {error.__class__.__name__}"
        )
        expected: RepositoryEffectInterruptionEvidence | None = None

        def settle(connection: sqlite3.Connection) -> RepositoryEffectInterruptionDisposition:
            nonlocal expected
            # Preserve completed Step outcomes from the interrupted
            # execution before settling: valid results from Steps that
            # already completed must survive cancellation. The partial
            # report is committed as evidence; interruption disposition
            # still governs the Run's terminal state.
            partial = error.__dict__.get("partial_operation_execution")
            if partial is not None:
                try:
                    self._journal.commit_operation_in(connection, partial.report)
                except Exception as commit_error:
                    # Evidence preservation must not block interruption
                    # settlement; the original execution error governs.
                    # Preserve the failure as a note on the error so the
                    # loss is diagnosable instead of silent.
                    error.add_note(
                        f"partial operation preservation failed: "
                        f"{type(commit_error).__name__}: {commit_error}"
                    )
            expected = self._settlement.settle_interruption_evidence_in(
                connection,
                operation_id,
                unknown_note=note,
            )
            return expected.disposition

        try:
            _settle(session, settle, close_execution=close_execution)
        except OwnershipLost:
            # Ownership loss is fail-closed. Recovery classifies the same durable row.
            return
        except BaseException:
            if expected is None or not self._settlement.interruption_evidence_matches(expected):
                raise
            # The interruption fact committed; preserve the original execution error.
            return


T = TypeVar("T")


def _settle(
    session: ExecutionSession, mutate: Callable[[sqlite3.Connection], T], *, close_execution: bool
) -> T:
    if close_execution:
        return session.finish(mutate)
    return session.mutate(mutate)


def _canonical_execution_after_ambiguous_settlement(
    journal: Journal,
    operation_id: str,
    result: OperationExecution | None,
    error: BaseException,
) -> OperationExecution | None:
    """Resolve an uncertain settlement response from immutable canonical evidence."""
    if result is None:
        return None
    committed = journal.operation(operation_id)
    if committed is None:
        return None
    if committed != result.report:
        raise StateConflict(
            f"Canonical operation identity {operation_id} does not match the executed report"
        ) from error
    return OperationExecution(stdout=result.stdout, stderr=result.stderr, report=committed)
