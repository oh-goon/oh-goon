from __future__ import annotations

import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from oh_goon.integrations.run_resource_envelope import (
        ResolvedNativeRuntimeBudget,
        ResolvedRunResourceScope,
    )
    from oh_goon.native_issuer.enforcer_lace_execution_environment_issuer import (
        InventorySnapshotIdentity,
    )

from oh_goon.core.capability_model import CapabilityRunnerKind
from oh_goon.core.capability_registry import capability_definitions
from oh_goon.core.models.candidate_execution import CandidateWorkspaceAdmission
from oh_goon.core.models.diagnostic import DiagnosticEvent
from oh_goon.core.models.run_resources import RunConcurrencyPolicy, RunResourceEnvelopeEvidence
from oh_goon.core.path_layouts import (
    ApplicationStatePathLayout,
    require_pi_session_scratch_separation,
)
from oh_goon.core.ports.candidate_execution import CandidateExecutionContext
from oh_goon.core.ports.capability_runner import CapabilityExecutionRequest, CapabilityRunner
from oh_goon.core.ports.diagnostics import DiagnosticEmitter
from oh_goon.engine.command import CommandTerminal
from oh_goon.engine.fleet_extensions import FleetExtensionStore
from oh_goon.engine.fleet_tools import FleetToolStore
from oh_goon.engine.git import GitService
from oh_goon.engine.runner import EngineRunner
from oh_goon.integrations.fleet_content_store import FleetContentStore
from oh_goon.integrations.fleet_plan_process_isolation import ProcessIsolationBackend
from oh_goon.integrations.fleet_plans import FleetPlanRunner
from oh_goon.integrations.hashmarks import require_hashmarks_environment
from oh_goon.integrations.migration import MigrationRunner
from oh_goon.integrations.recipes import UvRecipeRunner
from oh_goon.runtime._executor_configuration import (
    ExecutorPoolConfiguration,
    configured_executor_pool,
)
from oh_goon.runtime.agent_notes import AgentNotesStore
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.diagnostics import DiagnosticRouter, JsonlDiagnosticSink, StderrDiagnosticSink
from oh_goon.runtime.effect_attempts import RepositoryEffectAttemptStore
from oh_goon.runtime.execution import ExecutionCoordinator, RunExecutionSupervisor
from oh_goon.runtime.executor_pool import FleetExecutorPool
from oh_goon.runtime.game_tape_live_output import GameTapeLiveOutputStore
from oh_goon.runtime.journal import Journal
from oh_goon.runtime.league_folders import LeagueFolderStore
from oh_goon.runtime.lifecycle import RuntimeLifecycle
from oh_goon.runtime.parallel_agent_work import maintain_parallel_note_retention
from oh_goon.runtime.safety import RuntimeSafetyGate
from oh_goon.runtime.schedule_definitions import ScheduleDefinitionStore
from oh_goon.runtime.schedule_executions import ScheduleExecutionStore
from oh_goon.runtime.scope_mutation_guard import DurableScopeMutationGuard
from oh_goon.runtime.state import LocalState
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority
from oh_goon.services.capability_executor import CapabilityExecutor
from oh_goon.services.direct_effect_admission import DirectEffectAdmission
from oh_goon.services.effect_recovery import RepositoryEffectRecovery
from oh_goon.services.fleet_prework_composition import FleetPreworkComposition
from oh_goon.services.fleet_prework_provisioner import FleetPreworkProvisioner
from oh_goon.services.invariant_auditor import SystemInvariantAuditor
from oh_goon.services.reconciliation import RepositoryReconciler
from oh_goon.services.repository_effect_execution import RepositoryEffectExecution
from oh_goon.services.repository_effect_fence import RepositoryEffectFence
from oh_goon.services.repository_effect_settlement import RepositoryEffectSettlement
from oh_goon.services.runtime_safety import RuntimeSafetyService

RuntimeStartupPurpose = Literal["application", "workflow", "observation"]


@dataclass(frozen=True, slots=True)
class RuntimeFoundation:
    """Dependencies that cross from infrastructure wiring into product composition."""

    database: LocalDatabase
    state: LocalState
    execution: ExecutionCoordinator
    lifecycle: RuntimeLifecycle
    schedule_definitions: ScheduleDefinitionStore
    schedule_executions: ScheduleExecutionStore
    effect_recovery: RepositoryEffectRecovery
    auditor: SystemInvariantAuditor
    runtime_safety: RuntimeSafetyService
    supervisor: RunExecutionSupervisor
    executor_pool: FleetExecutorPool
    content_store: FleetContentStore
    repository_effects: RepositoryEffectExecution
    direct_operations: DirectEffectAdmission
    extension_store: FleetExtensionStore
    tool_store: FleetToolStore
    live_output: GameTapeLiveOutputStore
    diagnostics: DiagnosticRouter
    # No ambient keys or implied activation; the production composition owner
    # must explicitly supply one complete, Run-bound authority.
    fleet_prework: FleetPreworkComposition | None = None
    fleet_provisioner: FleetPreworkProvisioner | None = None
    require_authenticated_fleet: bool = True
    require_compiled_fleet_contract: bool = True
    standard_local_fleet: bool = False
    terminal: CommandTerminal | None = None
    standard_process_isolation: ProcessIsolationBackend | None = None
    git_service: GitService | None = None
    native_git_service: GitService | None = None
    startup_purpose: RuntimeStartupPurpose = "application"
    run_resource_scope: ResolvedRunResourceScope | None = None
    run_resource_envelope: RunResourceEnvelopeEvidence | None = None
    run_capacity: ResolvedNativeRuntimeBudget | None = None
    executor_configuration: ExecutorPoolConfiguration | None = None
    executor_inventory_identity: InventorySnapshotIdentity | None = None


@dataclass(frozen=True, slots=True)
class _LocalStateFoundation:
    database: LocalDatabase
    journal: Journal
    execution: ExecutionCoordinator
    state: LocalState
    paths: ApplicationStatePathLayout


def _build_capability_runtime(
    database: LocalDatabase,
    journal: Journal,
    git: GitService,
    extensions: FleetExtensionStore,
    tools: FleetToolStore,
    *,
    configuration: ExecutorPoolConfiguration | None,
    content_store_root: Path,
    run_parent: Path,
    live_output: GameTapeLiveOutputStore,
    diagnostics: DiagnosticEmitter,
    terminal: CommandTerminal | None = None,
    standard_process_isolation: ProcessIsolationBackend | None = None,
    startup_purpose: RuntimeStartupPurpose = "application",
) -> tuple[FleetExecutorPool, CapabilityExecutor, FleetContentStore]:
    def prepare_candidate(
        admission: CandidateWorkspaceAdmission, request: CapabilityExecutionRequest
    ) -> CandidateExecutionContext:
        from oh_goon.core.errors import FleetPlanInvalid
        from oh_goon.services.fleet_plan_candidate import prepare_candidate_execution

        if request.require_execution_current is None or request.require_settlement_current is None:
            raise FleetPlanInvalid("Candidate execution requires the original claimed worker")
        return prepare_candidate_execution(
            admission,
            database=database,
            effect=request.attempt,
            require_execution_current=request.require_execution_current,
            require_settlement_current=request.require_settlement_current,
            git=git,
        )

    executor_pool = FleetExecutorPool(database, configuration)
    process_isolation_backends = (
        tuple(item.backend for item in configuration.executors) if configuration is not None else ()
    )
    path_authority = configuration.path_authority if configuration is not None else None
    content_store = (
        FleetContentStore(content_store_root, initialize=False)
        if startup_purpose == "observation"
        else FleetContentStore(content_store_root)
    )
    runners: dict[CapabilityRunnerKind, CapabilityRunner] = {
        CapabilityRunnerKind.ENGINE: EngineRunner(git),
        CapabilityRunnerKind.RECIPE: UvRecipeRunner(),
        CapabilityRunnerKind.MIGRATION: MigrationRunner(git),
        CapabilityRunnerKind.FLEET_PLAN: FleetPlanRunner(
            git,
            extensions,
            tools,
            process_isolation_backends=process_isolation_backends,
            path_authority=path_authority,
            content_store=content_store,
            run_parent=run_parent,
            output_observer_factory=live_output.observer,
            lifecycle_observer_factory=journal.execution_lifecycle_observer,
            diagnostics=diagnostics,
            terminal=terminal,
            standard_process_isolation=standard_process_isolation,
            workspace_pin=RepositoryWorkspaceAuthority.pin_repository_subject,
            candidate_execution_factory=prepare_candidate,
        ),
    }
    _require_complete_runner_wiring(runners)
    return executor_pool, CapabilityExecutor(runners), content_store


def _require_complete_runner_wiring(
    runners: Mapping[CapabilityRunnerKind, CapabilityRunner],
) -> None:
    required = {definition.runner_kind for definition in capability_definitions()}
    configured = set(runners)
    if configured != required:
        missing = sorted(item.value for item in required - configured)
        extra = sorted(item.value for item in configured - required)
        raise AssertionError(
            "Production capability runner wiring must exactly cover registered capability families; "
            f"missing={missing}, extra={extra}"
        )


def _build_local_state_foundation(
    *, startup_purpose: RuntimeStartupPurpose = "application"
) -> _LocalStateFoundation:
    database = (
        LocalDatabase(read_only=True) if startup_purpose == "observation" else LocalDatabase()
    )
    paths = ApplicationStatePathLayout.from_database(database.path)
    if startup_purpose != "observation":
        require_pi_session_scratch_separation(
            Path(tempfile.gettempdir()).resolve(), paths.pi_sessions
        )
    league_folders = LeagueFolderStore()
    journal = Journal(database)
    execution = ExecutionCoordinator(database)
    state = LocalState(
        database,
        journal=journal,
        mutation_guard=DurableScopeMutationGuard(execution, journal),
        league_folders=league_folders,
    )
    if startup_purpose == "application" or (
        startup_purpose == "workflow" and database.initialized_new_state
    ):
        state.reconcile_league_folders()
    return _LocalStateFoundation(database, journal, execution, state, paths)


def _prove_startup_safety(
    state: LocalState,
    execution: ExecutionCoordinator,
    effect_attempts: RepositoryEffectAttemptStore,
    schedule_executions: ScheduleExecutionStore,
    reconciler: RepositoryReconciler,
    settlement: RepositoryEffectSettlement,
    *,
    recover: bool = True,
) -> tuple[RepositoryEffectRecovery, SystemInvariantAuditor, RuntimeSafetyService]:
    effect_recovery = RepositoryEffectRecovery(
        state.database,
        effect_attempts,
        state.journal,
        execution,
        reconciler,
        settlement,
    )
    if recover:
        effect_recovery.recover()
    auditor = SystemInvariantAuditor(
        state.database,
        state.journal,
        execution,
        effect_attempts,
        schedule_executions,
    )
    gate = RuntimeSafetyGate()
    service = RuntimeSafetyService(auditor, gate)
    service.refresh()
    return effect_recovery, auditor, service


def standard_local_profile(requested: bool | None, *, deployment_selected: bool) -> bool:
    """Own the ordinary local default; an explicit deployment selects strict execution."""
    return not deployment_selected if requested is None else requested


def build_runtime_foundation(
    *,
    fleet_provisioner: FleetPreworkProvisioner | None = None,
    standard_local: bool = False,
    terminal: CommandTerminal | None = None,
    standard_process_isolation: ProcessIsolationBackend | None = None,
    git_service: GitService | None = None,
    native_git_service: GitService | None = None,
    startup_purpose: RuntimeStartupPurpose = "application",
    run_resource_scope: ResolvedRunResourceScope | None = None,
    run_resource_envelope: RunResourceEnvelopeEvidence | None = None,
    run_concurrency: RunConcurrencyPolicy | None = None,
) -> RuntimeFoundation:
    """Compose the selected local or strict Fleet execution profile.

    Strict deployments enroll Runs through their independently verified
    provisioner. Ordinary local execution uses the same Fleet lifecycle with
    host process authority and makes no isolation or custody claim.
    """
    from oh_goon.core.enforcer_lace_trust import TrustProtocolError

    if startup_purpose not in {"application", "workflow", "observation"}:
        raise ValueError("Unknown runtime startup purpose")
    if fleet_provisioner is not None and type(fleet_provisioner) is not FleetPreworkProvisioner:
        raise TrustProtocolError(
            "production Fleet provisioner must be an explicit native authority"
        )
    if standard_local and fleet_provisioner is not None:
        raise TrustProtocolError("standard host execution cannot use deployment Fleet enrollment")
    if (run_resource_scope is None) != (run_resource_envelope is None):
        raise TrustProtocolError("Run resources require one complete observed native binding")
    if run_resource_scope is not None:
        from oh_goon.integrations.run_resource_envelope import verify_current_run_resource_scope

        if not standard_local or run_resource_envelope is None:
            raise TrustProtocolError("Run resources support ordinary local CLI execution only")
        current = verify_current_run_resource_scope(
            run_resource_scope, handoff_sha256=run_resource_envelope.handoff_sha256
        )
        if current != run_resource_envelope:
            raise TrustProtocolError("Run resource scope changed before runtime construction")
    # Repository evidence has one required producer in every execution profile.
    # Reject an unavailable runtime before opening state or recovering effects.
    require_hashmarks_environment()
    run_capacity = None
    if run_concurrency is not None:
        from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation
        from oh_goon.integrations.run_resource_envelope import capture_native_runtime_budget
        from oh_goon.services.fleet_plan_candidate import (
            capture_workspace_control_git_environment,
            workspace_control_git,
        )

        if (
            not standard_local
            or startup_purpose == "observation"
            or terminal is not None
            or run_resource_scope is not None
            or type(standard_process_isolation) is not BubblewrapProcessIsolation
        ):
            raise TrustProtocolError(
                "Two-Run capacity requires headless ordinary candidate execution "
                "with the selected Bubblewrap backend and native aggregate slice"
            )
        if git_service is None:
            git_service = workspace_control_git()
        elif capture_workspace_control_git_environment(git_service) is None:
            raise TrustProtocolError(
                "Two-Run capacity requires the canonical metadata Git owner; "
                "one repository's native Git binding cannot be shared by independent Runs"
            )
        # The native owner resolves and checks the complete selected budget
        # before state creation, recovery, source capture or worker admission.
        run_capacity = capture_native_runtime_budget(run_concurrency)
    local = _build_local_state_foundation(startup_purpose=startup_purpose)
    database = local.database
    state_paths = local.paths
    if standard_process_isolation is not None:
        from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation

        if isinstance(standard_process_isolation, BubblewrapProcessIsolation):
            standard_process_isolation.bind_application_state(
                private_paths=database.private_paths + state_paths.private_control_paths,
                read_only_paths=(state_paths.extensions, state_paths.plan_tools),
                pi_session_root=state_paths.pi_sessions,
            )
    lifecycle = RuntimeLifecycle()
    effect_attempts = RepositoryEffectAttemptStore(database)
    schedule_definitions = ScheduleDefinitionStore(database)
    schedule_executions = ScheduleExecutionStore(database)
    git = git_service or GitService()
    effect_settlement = RepositoryEffectSettlement(database, local.journal, effect_attempts)
    # Startup recovery settles attempts from *any* previously admitted
    # workspace, so it must not run through the new selection's
    # workspace-pinned Git runner: reconciling an attempt from another
    # repository would fail the sandbox cwd fence before any work is
    # admitted. Recovery uses the metadata-only host Git owner instead;
    # the selection-bound Git remains the execution owner below.
    from oh_goon.services.fleet_plan_candidate import (
        workspace_control_git as _workspace_control_git,
    )

    effect_reconciler = RepositoryReconciler(
        _workspace_control_git(
            GitService(
                executable=git.executable, default_timeout_seconds=git.default_timeout_seconds
            )
        )
    )
    effect_recovery, auditor, runtime_safety = _prove_startup_safety(
        local.state,
        local.execution,
        effect_attempts,
        schedule_executions,
        effect_reconciler,
        effect_settlement,
        recover=startup_purpose == "application",
    )
    if startup_purpose == "application":
        maintain_parallel_note_retention(database)
    diagnostics = DiagnosticRouter(
        (StderrDiagnosticSink(),)
        if startup_purpose == "observation"
        else (
            StderrDiagnosticSink(),
            JsonlDiagnosticSink(state_paths.diagnostics_log),
        )
    )
    database.set_recovery_observer(
        lambda event: diagnostics.emit(
            DiagnosticEvent(
                severity="WARNING" if event.outcome == "failed" else "INFO",
                source="sqlite_recovery",
                owner="LocalDatabase",
                operation=event.action,
                message=(
                    f"recovery kind={event.kind} reason={event.reason_code} outcome={event.outcome}"
                ),
                execution_affected=event.outcome == "failed",
                failure_class="execution_recovery",
            )
        )
    )
    supervisor = RunExecutionSupervisor(
        diagnostics=diagnostics,
        max_active_runs=run_concurrency.max_active_runs if run_concurrency is not None else 1,
    )
    inventory_identity: InventorySnapshotIdentity | None = None
    if fleet_provisioner is not None:
        from oh_goon.native_issuer.enforcer_lace_execution_environment_issuer import (
            _inventory_snapshot,
        )

        _, inventory_identity = _inventory_snapshot(fleet_provisioner.executor_inventory_file)
    configuration = (
        None
        if startup_purpose == "observation"
        else configured_executor_pool(control_state_root=state_paths.executor_control)
    )
    if fleet_provisioner is not None:
        _, current_identity = _inventory_snapshot(fleet_provisioner.executor_inventory_file)
        if current_identity != inventory_identity:
            raise TrustProtocolError("Executor inventory changed during runtime construction")
    path_authority = configuration.path_authority if configuration is not None else None
    extension_store = FleetExtensionStore(state_paths.extensions, path_authority=path_authority)
    tool_store = FleetToolStore(state_paths.plan_tools, path_authority=path_authority)
    live_output = GameTapeLiveOutputStore()
    executor_pool, capability_executor, content_store = _build_capability_runtime(
        database,
        local.journal,
        git,
        extension_store,
        tool_store,
        configuration=configuration,
        content_store_root=state_paths.content_store,
        run_parent=state_paths.run_workspaces,
        live_output=live_output,
        diagnostics=diagnostics,
        terminal=terminal,
        standard_process_isolation=standard_process_isolation,
        startup_purpose=startup_purpose,
    )
    repository_effects = RepositoryEffectExecution(
        capability_executor,
        local.journal,
        effect_attempts,
        git,
        effect_fence=RepositoryEffectFence(git),
        settlement=effect_settlement,
        state_paths=state_paths,
        agent_notes=AgentNotesStore(database, local.journal),
    )
    direct_operations = DirectEffectAdmission(
        local.journal,
        local.execution,
        effect_attempts,
        runtime_safety,
        repository_effects,
        git,
    )
    return RuntimeFoundation(
        database=database,
        state=local.state,
        execution=local.execution,
        lifecycle=lifecycle,
        schedule_definitions=schedule_definitions,
        schedule_executions=schedule_executions,
        effect_recovery=effect_recovery,
        auditor=auditor,
        runtime_safety=runtime_safety,
        supervisor=supervisor,
        executor_pool=executor_pool,
        content_store=content_store,
        repository_effects=repository_effects,
        direct_operations=direct_operations,
        extension_store=extension_store,
        tool_store=tool_store,
        live_output=live_output,
        diagnostics=diagnostics,
        fleet_provisioner=fleet_provisioner,
        require_authenticated_fleet=not standard_local,
        require_compiled_fleet_contract=not standard_local,
        standard_local_fleet=standard_local,
        terminal=terminal,
        standard_process_isolation=standard_process_isolation,
        git_service=git,
        native_git_service=native_git_service,
        startup_purpose=startup_purpose,
        run_resource_scope=run_resource_scope,
        run_resource_envelope=run_resource_envelope,
        run_capacity=run_capacity,
        executor_configuration=configuration,
        executor_inventory_identity=inventory_identity,
    )
