from __future__ import annotations

import json
import os
import shlex
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, TypedDict

import yaml

from oh_goon.core.agent_campaign_settlement import review_continuation_id, review_reuse_for
from oh_goon.core.agent_goal_progress import goal_stalled
from oh_goon.core.agent_provider_failover import minimum_phase_runs, provider_switch_for
from oh_goon.core.agent_provider_routes import (
    native_review_routes,
    native_route_digest,
    validate_failover_connections,
)
from oh_goon.core.agent_review_plan import agent_phase_role
from oh_goon.core.diagnostic_redaction import redact_diagnostic_text
from oh_goon.core.errors import (
    FleetPlanInvalid,
    InvalidRunTransition,
    RuntimeSafetyStale,
    ScheduleNotFound,
    StateConflict,
)
from oh_goon.core.execution_lock_identity import build_execution_lock, verify_execution_lock
from oh_goon.core.models.agent_campaign_control import AgentCampaignControlReceipt
from oh_goon.core.models.agent_goal import AgentGoalPolicy
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    PiNativeConfigurationMismatch,
    PiSessionHostPreflightUnavailable,
    PiSessionIntent,
    PiSessionUnavailable,
    ResolvedNativeAgent,
    require_pi_session_execution,
)
from oh_goon.core.models.agent_repair import (
    MAX_AGENT_CAMPAIGN_MESSAGE_CHARS,
    TRUNCATED_AGENT_CAMPAIGN_MESSAGE,
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignUnstartedSelection,
    AgentProviderSwitch,
    AgentRepairBudget,
    AgentRepairContext,
    AgentRepairResult,
)
from oh_goon.core.models.agent_repair import (
    AgentRepairStopReason as RepairStop,
)
from oh_goon.core.models.agent_review import MAX_REVIEW_BYTES, decode_agent_record
from oh_goon.core.models.branch_advance import is_branch_round_run_id
from oh_goon.core.models.caller_input_file import (
    CallerInputFileIdentity,
    ScheduledCallerFileReceipt,
)
from oh_goon.core.models.execution_identity import ExecutionIdentity
from oh_goon.core.models.execution_lock_models import ExecutionLock, LockedExternalArtifact
from oh_goon.core.models.fleet_plan import (
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    MAX_AGENT_TASK_CHARS,
    AgentPlanStep,
    ManagedExtension,
    ResolvedAgentStep,
    ResolvedFleetPlan,
    ResolvedPlanStep,
)
from oh_goon.core.models.fleet_plan_composition import PlanInputDefinition, PlanInputValue
from oh_goon.core.models.fleet_plan_diagnostics import (
    FleetPlanCheckReport,
    FleetPlanResolutionReport,
    FleetPlanSemanticDiff,
    PlanCallerOrigin,
)
from oh_goon.core.models.fleet_plan_evidence import (
    FleetPlanPreview,
)
from oh_goon.core.models.fleet_plan_execution_policy import FleetPlanRunLimits
from oh_goon.core.models.goon_plan_source import (
    FleetPlanSource,
    PlanFileSource,
    SharedPlanSource,
    TeamGoonSource,
)
from oh_goon.core.models.implementation_plan import (
    MilestoneSelection,
    PlanTaskExecution,
    milestone_binding,
)
from oh_goon.core.models.parallel_agent_work import (
    ParallelAgentWorkReadback,
    ParallelAgentWorkRequest,
)
from oh_goon.core.models.run import FleetRunDetail, FleetRunState
from oh_goon.core.models.run_configuration import RunAgentSelection
from oh_goon.core.models.schedule import (
    ScheduleCreate,
    ScheduleDefinition,
    ScheduleReplace,
)
from oh_goon.core.models.scheduling import SchedulingPriority
from oh_goon.core.models.source_authority import RepositorySourceAuthority
from oh_goon.core.models.target import AgentStepDeliveryReference, FleetPlanTarget
from oh_goon.core.path_authority import navigation_path
from oh_goon.core.product_identity import new_fleet_run_id
from oh_goon.core.run_identity import with_retained_project_deliveries
from oh_goon.core.time import utc_now
from oh_goon.core.vocabulary import FleetRunSource
from oh_goon.engine.command import CommandTerminal
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.engine.fleet_extensions import FleetExtensionStore
from oh_goon.engine.fleet_tools import FleetToolStore
from oh_goon.engine.git import GitService
from oh_goon.integrations.fleet_plan_preview import preview_plan
from oh_goon.integrations.fleet_plan_process_isolation import (
    ProcessIsolationBackend,
    require_native_workspace_runtime_separation,
)
from oh_goon.services.execution_lock_persistence import (
    LOCK_FILE_NAME,
    load_execution_lock,
    write_execution_lock,
)
from oh_goon.services.fleet_caller_file_freshness import require_caller_file_fresh
from oh_goon.services.fleet_plan_goal import freeze_goal, require_goal_files
from oh_goon.services.fleet_plan_input_inspection import InputInspection, InputInterfaceInspection
from oh_goon.services.fleet_plan_input_routing import CallerFileRoutingOrigin
from oh_goon.services.fleet_plan_preparation import prepare_declared_plan_runtimes
from oh_goon.services.fleet_plan_provider_failover import require_failover_credentials
from oh_goon.services.fleet_plan_recovery import (
    RepairRecoveryInspection,
    inspect_recovery,
    recovery_digest,
)
from oh_goon.services.fleet_plan_repair import (
    AgentReviewRepairCampaign,
    PassedRepairTest,
    repair_attempt_decision,
    validate_agent_repair_plan,
)
from oh_goon.services.fleet_plan_resolution_context import (
    AgentCaptureOptions,
    AgentConnectionSelection,
    PreparedAgentPlan,
)
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from oh_goon.services.fleet_plan_source_graph import FleetPlanSourceGraph
from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane
from oh_goon.services.schedules import ScheduleService


class _BranchAdvanceAdmission(TypedDict, total=False):
    branch_advance_id: str
    schedule_run_id: str


def require_native_task(task: str) -> None:
    if (
        type(task) is not str
        or not task.strip()
        or "\x00" in task
        or len(task) > MAX_AGENT_TASK_CHARS
    ):
        raise FleetPlanInvalid(
            f"Native task requires 1 to {MAX_AGENT_TASK_CHARS} authored characters without NUL"
        )
    try:
        task.encode("utf-8")
    except UnicodeError:
        raise FleetPlanInvalid("Native task must be valid UTF-8") from None


def _native_prior_context(
    value: str | None, *, read_only: bool, timeout_seconds: float, verification_count: int
) -> str | None:
    """Explicit prior memory is untrusted data, never admission or permission."""
    if value is None:
        return None
    if type(value) is not str:
        raise FleetPlanInvalid("Prior Run handoff must be UTF-8 JSON text")
    try:
        prior = decode_agent_record(value)
        context = json.dumps(
            {
                "authority": "UNTRUSTED_PRIOR_RUN_CONTEXT",
                "permission_authority": "NONE; fresh source capture and phase admission required",
                "current_run": {
                    "repository_access": "read_only" if read_only else "write",
                    "agent_step_timeout_seconds": timeout_seconds,
                    "pending_verification_count": verification_count,
                },
                "prior_run_handoff": prior,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        if len(context.encode("utf-8")) > MAX_REVIEW_BYTES:
            raise ValueError("oversize")
    except (TypeError, ValueError, UnicodeError, RecursionError, FleetPlanInvalid):
        raise FleetPlanInvalid(
            "Prior Run handoff must be a complete UTF-8 JSON object within 65536 bytes"
        ) from None
    return context


if TYPE_CHECKING:
    from oh_goon.core.models.agent_continuation import (
        AgentContinuationInspection,
        AgentContinuationReceipt,
        AgentContinuationRequest,
        AgentContinuationResult,
    )
    from oh_goon.core.models.agent_source import FrozenAgentStepHandoff
    from oh_goon.core.models.candidate_execution import CandidateWorkspaceAdmission
    from oh_goon.core.models.candidate_workspace import CandidateRunInspection
    from oh_goon.core.models.parallel_candidate_verification import (
        ParallelCandidateExport,
        ParallelCandidateVerification,
    )
    from oh_goon.core.models.run_resources import RunConcurrencyPolicy
    from oh_goon.integrations.fleet_content_store import FleetContentStore
    from oh_goon.runtime.database import LocalDatabase
    from oh_goon.services.repositories import RepositoryService


class FleetPlanService:
    """Resolve declarative inputs once, then submit only typed plan intent to Fleet."""

    def __init__(
        self,
        resolver: FleetPlanResolver,
        runs: FleetRunControlPlane,
        schedules: ScheduleService,
        extensions: FleetExtensionStore,
        tools: FleetToolStore,
        *,
        content_store: FleetContentStore | None = None,
        standard_local_fleet: bool = False,
        terminal: CommandTerminal | None = None,
        standard_process_isolation: ProcessIsolationBackend | None = None,
        git_service: GitService | None = None,
        native_git_service: GitService | None = None,
        repositories: RepositoryService | None = None,
        workspace_database: LocalDatabase | None = None,
        run_concurrency: RunConcurrencyPolicy | None = None,
    ) -> None:
        self._resolver = resolver
        self._runs = runs
        self._schedules = schedules
        self._extensions = extensions
        self._tools = tools
        self._content_store = content_store
        self._standard_local_fleet = standard_local_fleet
        self._terminal = terminal
        self._standard_process_isolation = standard_process_isolation
        self._git_service = git_service
        self._native_git_service = (
            native_git_service if native_git_service is not None else git_service
        )
        self._repositories = repositories
        self._workspace_database = workspace_database
        self._run_concurrency = run_concurrency

    def inspect_agent_continuation(
        self,
        campaign_or_run_id: str,
        *,
        implementation: str | None = None,
        profile: str | None = None,
        config_file: str | None = None,
    ) -> AgentContinuationInspection:
        from oh_goon.services.fleet_plan_continuation import inspect_agent_continuation

        return inspect_agent_continuation(
            self,
            campaign_or_run_id,
            implementation=implementation,
            profile=profile,
            config_file=config_file,
        )

    def continue_agent_campaign(
        self, campaign_or_run_id: str, request: AgentContinuationRequest
    ) -> AgentContinuationResult:
        from oh_goon.services.fleet_plan_continuation import continue_agent_campaign

        return continue_agent_campaign(self, campaign_or_run_id, request)

    def require_cli_plan_preparation(self, fleet_run_id: str | None) -> None:
        """CLI ingress preflight without manufacturing a Plan or execution authority."""
        self.require_plan_ingress_preparation(fleet_run_id)

    def inspect_candidate_run(self, fleet_run_id: str) -> CandidateRunInspection:
        from oh_goon.services.fleet_plan_candidate import inspect_candidate_run

        if self._workspace_database is None:
            raise FleetPlanInvalid("Candidate inspection requires its original workspace owner")
        return inspect_candidate_run(
            fleet_run_id, database=self._workspace_database, detail=self._runs.get(fleet_run_id)
        )

    def verify_parallel_candidate(self, fleet_run_id: str) -> ParallelCandidateVerification:
        from oh_goon.services.parallel_candidate_verification import verify_parallel_candidate

        if self._workspace_database is None:
            raise FleetPlanInvalid("Verification readback requires the original workspace owner")
        return verify_parallel_candidate(
            self._runs.get(fleet_run_id),
            database=self._workspace_database,
            git=self._git_service,
        )

    def export_parallel_candidate(
        self, fleet_run_id: str, *, checkpoint_id: str, destination: Path
    ) -> ParallelCandidateExport:
        from oh_goon.services.parallel_candidate_verification import export_parallel_candidate

        if self._workspace_database is None or self._content_store is None:
            raise FleetPlanInvalid(
                "Candidate export requires original workspace and artifact owners"
            )
        return export_parallel_candidate(
            self._runs.get(fleet_run_id),
            database=self._workspace_database,
            content_store=self._content_store,
            checkpoint_id=checkpoint_id,
            destination=destination,
            git=self._git_service,
        )

    def retire_candidate_run(
        self,
        fleet_run_id: str,
        *,
        expected_state_version: int,
        authorize: bool,
        reconcile: bool = False,
    ) -> CandidateRunInspection:
        from oh_goon.services.fleet_plan_candidate import retire_candidate_run

        if (
            self._workspace_database is None
            or authorize is not True
            or type(expected_state_version) is not int
            or expected_state_version < 1
            or type(reconcile) is not bool
        ):
            raise FleetPlanInvalid(
                "Candidate retirement requires explicit authorization and the observed version"
            )
        return retire_candidate_run(
            fleet_run_id,
            database=self._workspace_database,
            detail=self._runs.get(fleet_run_id),
            expected_state_version=expected_state_version,
            reconcile=reconcile,
            git=self._git_service,
        )

    def start_parallel_agent_work(
        self,
        request: ParallelAgentWorkRequest,
        *,
        selected: tuple[ResolvedNativeAgent, ResolvedNativeAgent],
    ) -> ParallelAgentWorkReadback:
        from oh_goon.services.fleet_plan_parallel_agents import start_parallel_agent_work

        return start_parallel_agent_work(self, request, selected=selected)

    def start_writable_round(
        self,
        *,
        advance_id: str,
        selected: ResolvedNativeAgent,
        workspace: Path,
        skill: Path | None,
        task: str,
        schedule_run_id: str | None = None,
    ) -> FleetRunState:
        from oh_goon.services.fleet_plan_writable_round import start_writable_round

        return start_writable_round(
            self,
            advance_id=advance_id,
            selected=selected,
            workspace=workspace,
            skill=skill,
            task=task,
            schedule_run_id=schedule_run_id,
        )

    def require_writable_round_runtime(
        self, selected: ResolvedNativeAgent, workspace: Path
    ) -> None:
        """Check the configured serial native runtime before a scheduled Git effect."""
        from oh_goon.integrations.fleet_plan_process_isolation import NativeProfileCommandRunner
        from oh_goon.services.fleet_plan_candidate import require_native_candidate_selection

        require_native_candidate_selection(selected)
        if (
            not self._standard_local_fleet
            or self._workspace_database is None
            or self._repositories is None
            or self._run_concurrency is not None
            or selected.session != PiSessionIntent(mode="ephemeral")
            or self._native_git_service is None
            or type(self._native_git_service.command_runner) is not NativeProfileCommandRunner
        ):
            raise FleetPlanInvalid(
                "Scheduled writable rounds require the original serial Pi runtime"
            )
        self._prepare_native_agent(selected, workspace, read_only_workspace=True)

    def _checked_prior_context(
        self,
        value: str | None,
        repository_id: str,
        receipt: AgentContinuationReceipt | None,
        *,
        read_only: bool,
        timeout_seconds: float,
        verification_count: int,
    ) -> str | None:
        """Check the selected historical bytes against the Journal before new effects."""
        from oh_goon.core.projections.run_handoff import native_handoff

        context = _native_prior_context(
            value,
            read_only=read_only,
            timeout_seconds=timeout_seconds,
            verification_count=verification_count,
        )
        if context is None:
            if receipt is not None:
                raise FleetPlanInvalid("Campaign continuation requires original Run feedback")
            return None
        prior = json.loads(context)["prior_run_handoff"]
        if receipt is None:
            run_id = prior.get("fleet_run_id")
            if (
                not isinstance(run_id, str)
                or not run_id
                or prior.get("schema") != "oh-goon.native-handoff/v1"
            ):
                raise FleetPlanInvalid("Prior Run handoff must identify an original Run")
            expected = native_handoff(
                self._runs.get(run_id), run_id=run_id, repository_id=repository_id
            )
        else:
            from oh_goon.services.fleet_plan_continuation import campaign_handoff, reviewed_campaign

            review = receipt.review
            if review.repository_id != repository_id:
                raise FleetPlanInvalid("Continuation handoff differs from the inspected campaign")
            campaign, children = reviewed_campaign(self, review)
            expected = json.loads(campaign_handoff(campaign, children))
        # JSON booleans and numbers must not compare equal through Python coercion.
        if json.dumps(prior, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise FleetPlanInvalid("Prior Run handoff is stale or differs from Journal evidence")
        return context

    def run_native_agent(
        self,
        *,
        selected: ResolvedNativeAgent,
        workspace: Path,
        skill: Path | None,
        task: str,
        verification: tuple[tuple[str, ...], ...] = (),
        verification_timeouts: tuple[float | None, ...] = (),
        role: str = "report",
        fleet_run_id: str | None = None,
        prior_context: str | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
        expected_repository_instance_ids: dict[str, str] | None = None,
        continuation_receipt: AgentContinuationReceipt | None = None,
        candidate: bool = False,
        parallel_work_id: str | None = None,
        expected_candidate_base_revision: str | None = None,
        expected_candidate_branch: str | None = None,
        branch_advance_id: str | None = None,
        schedule_run_id: str | None = None,
    ) -> FleetRunState:
        """Author one ordinary native-workload Plan and admit it through Fleet.

        The temporary YAML is ordinary authoring input, compiled/captured once.
        Its resolved target and exact frozen source remain with the existing
        content/Run owners; this convenience owns no process or workflow loop.
        """
        read_only_agent = role != "report" or selected.continues_pi_session
        if not read_only_agent and selected.profile.native_model is not None:
            raise FleetPlanInvalid(
                "Use agents/implement-review with repair.write_roots and --authorize-repair for native edits"
            )
        if type(candidate) is not bool:
            raise FleetPlanInvalid("Candidate selection requires an explicit boolean")
        require_native_task(task)
        if schedule_run_id is not None and branch_advance_id is None:
            raise FleetPlanInvalid(
                "Scheduled writable Run requires its original branch advancement"
            )
        branch_arguments: _BranchAdvanceAdmission = {}
        reserved_round_id = fleet_run_id is not None and is_branch_round_run_id(fleet_run_id)
        if branch_advance_id is not None or reserved_round_id:
            from oh_goon.services.fleet_plan_writable_round import require_writable_round_source

            if (
                branch_advance_id is None
                or fleet_run_id is None
                or not reserved_round_id
                or not candidate
                or role != "report"
                or verification
                or verification_timeouts
                or any(
                    value is not None
                    for value in (
                        parallel_work_id,
                        reviewed_repository_source,
                        expected_repository_instance_ids,
                        expected_candidate_base_revision,
                        expected_candidate_branch,
                        prior_context,
                        continuation_receipt,
                    )
                )
            ):
                raise FleetPlanInvalid(
                    "Writable branch Run requires its original advancement inputs"
                )
            prepared, reviewed_repository_source, verifier = require_writable_round_source(
                self,
                advance_id=branch_advance_id,
                fleet_run_id=fleet_run_id,
                selected=selected,
                workspace=workspace,
                skill=skill,
                task=task,
                schedule_run_id=schedule_run_id,
            )
            branch_arguments["branch_advance_id"] = branch_advance_id
            if schedule_run_id is not None:
                branch_arguments["schedule_run_id"] = schedule_run_id
            verification = (verifier.argv,)
            expected_candidate_base_revision = prepared.commit
            expected_repository_instance_ids = {
                prepared.repository_id: reviewed_repository_source.subject_instance_id
            }
        if expected_candidate_branch is not None and (
            not candidate or expected_candidate_base_revision is None
        ):
            raise FleetPlanInvalid("Named candidate source requires its exact Git base")
        if parallel_work_id is not None and (
            not candidate
            or self._run_concurrency is None
            or fleet_run_id is None
            or reviewed_repository_source is None
            or expected_repository_instance_ids is None
            or expected_candidate_base_revision is None
            or expected_candidate_branch is not None
            or skill is not None
            or prior_context is not None
            or continuation_receipt is not None
            or len(verification) != 1
            or verification_timeouts
        ):
            raise FleetPlanInvalid(
                "Parallel work requires its exact concurrent candidate authority"
            )
        require_pi_session_execution(
            selected.session,
            agent=selected.agent,
            interactive=selected.interactive,
            handoff=prior_context is not None or continuation_receipt is not None,
            profile=selected.profile,
            definition=selected.definition,
        )
        if selected.uses_persistent_pi_session and (candidate or self._run_concurrency is not None):
            raise PiSessionUnavailable(
                "Persistent Pi sessions require a direct repository in a serial runtime"
            )
        if not self._standard_local_fleet or self._content_store is None:
            raise FleetPlanInvalid("Native Agent hosting requires ordinary Fleet execution")
        from oh_goon.core.product_identity import repository_id

        logical_repository_id = repository_id(workspace)
        context = self._checked_prior_context(
            prior_context,
            logical_repository_id,
            continuation_receipt,
            read_only=read_only_agent,
            timeout_seconds=selected.profile.timeout_seconds,
            verification_count=len(verification),
        )
        if verification_timeouts and len(verification_timeouts) != len(verification):
            raise FleetPlanInvalid("Native verification timeouts must match selected commands")
        if any(timeout != DEFAULT_COMMAND_TIMEOUT_SECONDS for timeout in verification_timeouts):
            raise FleetPlanInvalid(
                "Native verification requires the backend default command timeout"
            )
        self.require_plan_ingress_preparation(fleet_run_id)
        workspace = workspace.resolve(strict=True)
        registered_workspace = workspace
        if role not in {"report", "review"}:
            raise FleetPlanInvalid("Adjudication/proposal requires the original bounded campaign")
        if selected.interactive and (self._terminal is None or role != "report"):
            raise FleetPlanInvalid("Interactive Agent requires its original terminal transport")
        if selected.profile.sandbox_owner == "execution_backend" and role == "report":
            raise FleetPlanInvalid(
                "Protected native coding requires the read-only proposal and separately admitted scoped apply workflow"
            )
        candidate_admission: CandidateWorkspaceAdmission | None = None
        capture_git = self._native_git_service
        try:
            if candidate:
                from oh_goon.integrations.fleet_plan_process_isolation import (
                    require_native_workspace_scope,
                )
                from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority
                from oh_goon.services.fleet_plan_candidate import (
                    prepare_candidate_workspace,
                    require_native_candidate_selection,
                    workspace_control_git,
                )

                if (
                    self._workspace_database is None
                    or self._repositories is None
                    or role != "report"
                ):
                    raise FleetPlanInvalid(
                        "Candidate execution requires its registered workspace owner"
                    )
                require_native_candidate_selection(selected)
                if expected_repository_instance_ids is not None and set(
                    expected_repository_instance_ids
                ) != {logical_repository_id}:
                    raise FleetPlanInvalid(
                        "Candidate execution requires one exact registered subject"
                    )
                if self._run_concurrency is not None and any(
                    value is not None for value in selected.profile.resources.model_dump().values()
                ):
                    raise FleetPlanInvalid(
                        "Two-Run candidate resources use their admitted worker scopes; "
                        "an independently selected Step scope is unsupported"
                    )
                selected = self._prepare_native_agent(
                    selected,
                    workspace,
                    read_only_workspace=True,
                    allow_candidate_metadata=self._run_concurrency is not None,
                )
                fleet_run_id = fleet_run_id or new_fleet_run_id()
                candidate_git = (
                    self._native_git_service if schedule_run_id is not None else self._git_service
                )
                candidate_admission = prepare_candidate_workspace(
                    database=self._workspace_database,
                    repositories=self._repositories,
                    fleet_run_id=fleet_run_id,
                    repository_id=logical_repository_id,
                    git=candidate_git,
                    expected_source=reviewed_repository_source,
                    expected_subject=(expected_repository_instance_ids or {}).get(
                        logical_repository_id
                    ),
                    expected_base_revision=expected_candidate_base_revision,
                    expected_source_branch=expected_candidate_branch,
                    parallel_work_id=parallel_work_id,
                    validate_candidate_path=lambda path: require_native_workspace_scope(
                        path, selected
                    ),
                )
                workspace = RepositoryWorkspaceAuthority(self._workspace_database).physical_path(
                    candidate_admission.workspace
                )
                reviewed_repository_source = candidate_admission.source
                expected_repository_instance_ids = {
                    logical_repository_id: candidate_admission.source.subject_instance_id
                }
                capture_git = workspace_control_git(candidate_git)
            else:
                selected = self._prepare_native_agent(
                    selected, workspace, read_only_workspace=read_only_agent and not verification
                )

            with TemporaryDirectory(prefix="oh-goon-native-plan-") as temporary:
                root = Path(temporary)
                package = root / "catalog/agents/session"
                package.mkdir(parents=True)
                if skill is None:
                    selected_skill = root / "skills/oh-goon/native"
                    selected_skill.mkdir(parents=True)
                    (selected_skill / "SKILL.md").write_text(
                        "# Native coding workload\n\nFollow the supplied task within the approved "
                        "workspace. Report incomplete work and failures accurately. Native verification "
                        "results remain separate from agent claims.\n",
                        encoding="utf-8",
                    )
                else:
                    selected_skill = skill.resolve(strict=True)
                    if selected_skill.is_file():
                        if selected_skill.name != "SKILL.md":
                            raise FleetPlanInvalid("Select the canonical SKILL.md or its directory")
                        selected_skill = selected_skill.parent
                recipients = list(selected.disclosure_recipients)
                steps = [
                    {
                        "id": "native-agent",
                        "uses": "agent",
                        "harness": "native",
                        "role": role,
                        "task": task,
                        "timeout_seconds": selected.profile.timeout_seconds,
                        "requested_effects": {
                            "repository_access": "read_only" if read_only_agent else "write",
                            "recipients": recipients,
                        },
                    },
                    *(
                        {"id": f"verify-{index}", "run": shlex.join(argv)}
                        for index, argv in enumerate(verification, 1)
                    ),
                ]
                if branch_advance_id is not None:
                    from oh_goon.core.models.parallel_candidate_verification import (
                        BASELINE_VERIFIER_STEP_ID,
                    )

                    steps.insert(
                        0,
                        {"id": BASELINE_VERIFIER_STEP_ID, "run": shlex.join(verification[0])},
                    )
                payload = {
                    "inputs": {
                        "repo": {"type": "repository_reference"},
                        "skill": {"type": "skill_reference"},
                        "acceptance": {"type": "acceptance_profile"},
                    },
                    "steps": steps,
                }
                (package / "goon.yml").write_text(yaml.safe_dump(payload), encoding="utf-8")
                (package / "README.md").write_text("# agents/session\n", encoding="utf-8")
                plan_path = root / "plan.yml"
                plan_path.write_text(
                    yaml.safe_dump({"goons": [{"import": "agents/session", "from": "catalog"}]}),
                    encoding="utf-8",
                )
                plan, deliveries, source_sha = self._resolver.resolve_frozen_agents(
                    plan_path,
                    inputs={
                        "repo": f"local:{workspace.parent.name}/{workspace.name}",
                        "skill": f"local:{selected_skill.parent.name}/{selected_skill.name}",
                        "acceptance": "native-coding",
                    },
                    repository_root=workspace.parent.parent,
                    skill_root=selected_skill.parent.parent,
                    allowed_acceptance=("native-coding",),
                    native_agent=selected,
                    repository=workspace,
                    git_service=capture_git,
                )
                if context is not None:
                    plan = ResolvedFleetPlan.create(
                        name=plan.name,
                        description=plan.description,
                        execution=plan.execution,
                        steps=tuple(
                            step.model_copy(update={"review_context": context})
                            if isinstance(step, ResolvedAgentStep)
                            else step
                            for step in plan.steps
                        ),
                        requirements=plan.requirements,
                        imports=plan.imports,
                        step_sources=plan.step_sources,
                        skill_sources=plan.skill_sources,
                        configuration=plan.configuration,
                        native_agent=plan.native_agent,
                    )
                write_execution_lock(root / LOCK_FILE_NAME, build_execution_lock(plan))
                if branch_advance_id is not None:
                    from oh_goon.services.fleet_plan_candidate import (
                        require_branch_round_candidate,
                        require_current_branch_round_tip,
                    )

                    assert self._workspace_database is not None
                    assert candidate_admission is not None and capture_git is not None
                    receipt = require_branch_round_candidate(
                        self._workspace_database,
                        candidate_admission,
                        repository=registered_workspace,
                    )
                    require_current_branch_round_tip(receipt, git=capture_git)
                target = self._agent_target(
                    plan,
                    deliveries,
                    source_sha,
                    logical_repository_id,
                    reviewed_repository_source=reviewed_repository_source,
                    continuation_receipt=continuation_receipt,
                    candidate_workspace=candidate_admission,
                )
                return self._runs.start_prepared_plan(
                    target,
                    repository_ids={logical_repository_id},
                    all_repositories=False,
                    fleet_run_id=fleet_run_id,
                    source=FleetRunSource.SCHEDULED
                    if schedule_run_id is not None
                    else FleetRunSource.MANUAL,
                    created_agent_deliveries=target.agent_deliveries,
                    expected_repository_instance_ids=expected_repository_instance_ids,
                    **branch_arguments,
                )

        except BaseException as error:
            if candidate_admission is not None:
                from oh_goon.services.fleet_plan_candidate import release_unadmitted_candidate

                assert self._workspace_database is not None and fleet_run_id is not None
                try:
                    release_unadmitted_candidate(
                        candidate_admission,
                        database=self._workspace_database,
                        fleet_run_id=fleet_run_id,
                    )
                except Exception as cleanup_error:
                    error.add_note(
                        f"Unadmitted candidate cleanup is unverified; preserve workspace "
                        f"{candidate_admission.workspace.workspace_id}: {cleanup_error}"
                    )
            raise

    def _require_native_git_scope(self) -> None:
        if (
            self._native_git_service is None
            or self._native_git_service.command_runner is None
            or self._native_git_service.observation_runner is None
        ):
            raise FleetPlanInvalid(
                "Native isolation requires the runtime's scoped Git execution boundary"
            )

    def _prepare_native_agent(
        self,
        selected: ResolvedNativeAgent,
        workspace: Path,
        *,
        read_only_workspace: bool = False,
        allow_candidate_metadata: bool = False,
    ) -> ResolvedNativeAgent:
        """Bind and preflight the original backend before any native Run admission."""
        from oh_goon.integrations.agent_provider_client import require_provider_key_file_separation

        require_provider_key_file_separation(selected.connection, (workspace,))
        if selected.uses_persistent_pi_session:
            from oh_goon.runtime.pi_session_storage import require_pi_session_repository

            if self._run_concurrency is not None:
                raise PiSessionUnavailable("Persistent Pi sessions require a serial runtime")
            if selected.pi_runtime is None:
                raise PiNativeConfigurationMismatch(
                    "Persistent Pi requires a resolved release bundle"
                )
            require_pi_session_repository(workspace)
        if selected.connection is not None:
            selected.connection.selection.require_history_authorization()
        from oh_goon.integrations.fleet_plan_bubblewrap_isolation import (
            BubblewrapMountPreflightUnavailable,
            BubblewrapProcessIsolation,
        )
        from oh_goon.integrations.fleet_plan_native_steps import require_native_agent_compatibility
        from oh_goon.integrations.fleet_plan_process_isolation import (
            NativeProfileCommandRunner,
            StandardIsolatedProcessRequest,
            native_catalog_mounts,
            native_runtime_read_only_mounts,
        )
        from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority

        protected = selected.profile.sandbox_owner == "execution_backend"
        read_only_workspace = read_only_workspace or protected
        require_native_agent_compatibility(
            selected,
            role="review" if read_only_workspace else "report",
            terminal_available=self._terminal is not None,
        )
        require_native_workspace_runtime_separation(
            workspace, read_only_workspace=read_only_workspace
        )
        if selected.profile.codex_service is not None:
            from oh_goon.integrations.agent_native_execution import (
                require_codex_authentication_home_separation,
                verify_native_agent_executable,
            )

            service = selected.profile.codex_service
            home = Path(service.home)
            if not home.is_absolute() or ".." in home.parts:
                raise FleetPlanInvalid("Codex service requires an explicit native state directory")
            try:
                home = home.resolve(strict=True)
                if not home.is_dir():
                    raise OSError("not a directory")
            except (OSError, RuntimeError):
                raise FleetPlanInvalid("Codex service state directory is unavailable") from None
            require_codex_authentication_home_separation(
                home,
                (
                    workspace,
                    Path(selected.definition.executable or ""),
                    *(Path(root) for root in selected.definition.runtime_roots),
                ),
            )
            selected = replace(
                selected,
                profile=selected.profile.model_copy(
                    update={"codex_service": service.model_copy(update={"home": str(home)})}
                ),
            )
            verify_native_agent_executable(selected)
        if selected.profile.codex_login is not None:
            home = Path(selected.profile.codex_login.home)
            if workspace.is_relative_to(home) or home.is_relative_to(workspace):
                raise FleetPlanInvalid("Codex authentication home must be outside the workspace")
        if (
            read_only_workspace
            and selected.profile.backend != "bubblewrap"
            and selected.profile.codex_service is None
        ):
            raise FleetPlanInvalid("Native read-only phases require the selected isolated backend")
        backend = self._standard_process_isolation
        metadata_git = False
        if allow_candidate_metadata:
            from oh_goon.services.fleet_plan_candidate import (
                capture_workspace_control_git_environment,
            )

            if self._run_concurrency is None:
                raise FleetPlanInvalid("Candidate metadata requires admitted runtime capacity")
            metadata_git = (
                self._git_service is not None
                and capture_workspace_control_git_environment(self._git_service) is not None
            )
        if selected.profile.backend == "bubblewrap":
            if not metadata_git:
                self._require_native_git_scope()
            if not isinstance(backend, BubblewrapProcessIsolation):
                raise FleetPlanInvalid("The selected ordinary isolation backend is unavailable")
            identity = backend.configuration_identity()
            if selected.backend_configuration_id not in (None, identity):
                raise FleetPlanInvalid(
                    "Native selection differs from the resolved isolation backend"
                )
            selected = replace(selected, backend_configuration_id=identity)
        elif any(value is not None for value in selected.profile.resources.model_dump().values()):
            raise FleetPlanInvalid("Local Agent resource caps require a capable isolated profile")
        git_runner = (
            self._native_git_service.command_runner
            if self._native_git_service is not None
            else None
        )
        if type(git_runner) is NativeProfileCommandRunner and (
            git_runner.repository != workspace or git_runner.native_agent != selected
        ):
            raise FleetPlanInvalid(
                "Native Git differs from the resolved workspace or agent selection"
            )
        if selected.profile.backend == "bubblewrap":
            assert isinstance(backend, BubblewrapProcessIsolation)
            with RepositoryWorkspaceAuthority.pin_repository_subject(workspace) as require_current:
                request = StandardIsolatedProcessRequest(
                    workspace=workspace,
                    argv=(selected.definition.executable or "",),
                    cwd=workspace,
                    env={},
                    backend_configuration_id=selected.backend_configuration_id or "",
                    require_workspace_current=require_current,
                    read_only_mounts=native_runtime_read_only_mounts(workspace, selected),
                    resources=selected.profile.resources,
                    read_only_workspace=read_only_workspace,
                    protected_execution=protected,
                    private_configuration_directory=(
                        Path(selected.definition.configuration_directory)
                        if selected.definition.configuration_directory is not None
                        else None
                    ),
                )
                try:
                    backend.require_standard_available(request)
                    if selected.profile.native_model is not None:
                        from oh_goon.integrations.agent_native_execution import (
                            native_catalog_command,
                        )

                        command = native_catalog_command(selected)
                        backend.require_standard_available(
                            replace(
                                request,
                                catalog_agent=selected,
                                argv=command.argv,
                                env=dict(command.environment),
                                host_network=True,
                                read_only_workspace=True,
                                protected_execution=True,
                                read_only_mounts=native_catalog_mounts(selected),
                            )
                        )
                except BubblewrapMountPreflightUnavailable as exc:
                    if not selected.uses_persistent_pi_session:
                        raise
                    raise PiSessionHostPreflightUnavailable() from exc
        return selected

    def require_plan_ingress_preparation(self, fleet_run_id: str | None) -> None:
        """Pre-resolution Run enrollment for CLI/HTTP; final admission is separate."""
        self._runs.require_plan_ingress_preparation(fleet_run_id)

    def prepare_agent_plan(
        self,
        plan_path: Path,
        *,
        selection: RunAgentSelection,
        repository: Path,
        inputs: dict[str, PlanInputValue],
        root_expected_name: str,
        require_review_phases: bool | None = None,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> PreparedAgentPlan:
        """Capture an explicit HTTP selection with the same canonical Agent resolver as CLI."""
        from oh_goon.runtime.agent_providers import (
            agent_providers_path,
            load_agent_providers,
            resolve_native_agent,
            resolved_provider_catalog,
        )

        if not self._standard_local_fleet or self._content_store is None:
            raise FleetPlanInvalid("Agent Plans require ordinary local Fleet execution")
        if cancel_requested is not None and cancel_requested():
            raise OperationCancelledError("Agent preparation cancelled")
        try:
            selected_inputs = selection.caller_inputs(inputs)
        except ValueError as exc:
            raise FleetPlanInvalid(str(exc)) from exc
        roots = []
        for value in (selection.repository_root, selection.skill_root):
            path = Path(value)
            try:
                if not path.is_absolute() or ".." in path.parts:
                    raise ValueError("absolute root required")
                resolved = path.resolve(strict=True)
                if not resolved.is_dir() or resolved != path:
                    raise ValueError("direct directory required")
            except (OSError, RuntimeError, ValueError):
                raise FleetPlanInvalid(
                    "Shared Agent repository/Skill roots require existing absolute directories without symlinks"
                ) from None
            roots.append(resolved)
        graph = self._resolver.analyze_source(plan_path, root_expected_name=root_expected_name)
        session = graph.validate_agent_selection(
            native_selected=selection.implementation is not None,
            native_implementation=selection.implementation,
            model_selected=selection.model_profile is not None,
            require_review_phases=require_review_phases,
        )
        if session is not None and session.persistent:
            raise PiSessionUnavailable(
                "Persistent Pi sessions require a directly selected repository Run"
            )
        native = None
        connection = None
        if selection.implementation is not None:
            config_path = agent_providers_path(os.environ)
            catalog = resolved_provider_catalog(config_path, missing_ok=True)
            assert selection.profile is not None
            native = resolve_native_agent(
                catalog.config,
                selection.implementation,
                selection.profile,
                native_model=selection.native_model,
                workspace=repository,
                environment=os.environ,
                session=session,
                providers_catalog_sha256=catalog.revision,
            )
            read_only_workspace = all(
                step.requested_effects.repository_access == "read_only"
                for owner, identifier in graph.agent_step_sources()
                for step in graph.node(owner).compiled.steps
                if isinstance(step, AgentPlanStep) and step.step_id == identifier
            )
            native = self._prepare_native_agent(
                native, repository, read_only_workspace=read_only_workspace
            )
        elif selection.model_profile is not None:
            connection = AgentConnection.select(
                load_agent_providers(agent_providers_path(os.environ)), selection.model_profile
            )
        if cancel_requested is not None and cancel_requested():
            raise OperationCancelledError("Agent preparation cancelled")
        skill_lock_path = roots[1] / LOCK_FILE_NAME
        locked_skills = (
            load_execution_lock(skill_lock_path).skill_sources
            if os.path.lexists(skill_lock_path)
            else ()
        )
        options: AgentCaptureOptions = dict(
            inputs=selected_inputs,
            repository_root=roots[0],
            skill_root=roots[1],
            allowed_acceptance=graph.acceptance_profiles(selection.acceptance),
            extensions_path=None,
            cancel_requested=cancel_requested,
            connection=connection,
            locked_skills=locked_skills,
            native_agent=native,
            repository=repository,
            git_service=self._native_git_service if native is not None else self._git_service,
            source_graph=graph,
            require_review_phases=require_review_phases,
            root_expected_name=root_expected_name,
        )
        plan, handoffs, source_sha256 = self._resolver.resolve_frozen_agents(plan_path, **options)
        captured = roots[0] / next(
            iter(handoffs.values())
        ).source.repository_reference.removeprefix("local:")
        if captured.resolve(strict=True) != repository.resolve(strict=True):
            raise FleetPlanInvalid("Captured Agent repository differs from the selected Team")
        # The selected Skill pins travel with this capture and every later campaign capture.
        options["locked_skills"] = plan.skill_sources
        return PreparedAgentPlan(plan, handoffs, source_sha256, repository, options)

    def run_prepared_agent(
        self,
        prepared: PreparedAgentPlan,
        *,
        source: SharedPlanSource,
        expected_plan_id: str,
        expected_execution_digest: str,
        repository_ids: set[str],
        expected_repository_instance_ids: dict[str, str],
        fleet_run_id: str | None,
        requested_priority: SchedulingPriority,
    ) -> FleetRunState:
        self.require_plan_ingress_preparation(fleet_run_id)
        self._require_reviewed_agent(
            prepared,
            source,
            expected_plan_id,
            expected_execution_digest,
            repository_ids,
            expected_repository_instance_ids,
        )
        from oh_goon.core.agent_review_plan import agent_review_phases

        if agent_review_phases(prepared.plan) or any(
            agent_phase_role(step) in ("adjudication", "proposal") for step in prepared.plan.steps
        ):
            raise FleetPlanInvalid(
                "Phase-classified Agent Plans require an explicitly authorized bounded repair"
            )
        target = self._agent_target(
            prepared.plan,
            prepared.handoffs,
            prepared.source_sha256,
            next(iter(repository_ids)),
            source=source,
        )
        return self._runs.start_prepared_plan(
            target,
            repository_ids=repository_ids,
            fleet_run_id=fleet_run_id,
            expected_repository_instance_ids=expected_repository_instance_ids,
            requested_priority=requested_priority,
            source=FleetRunSource.SHARED_RUN,
            created_agent_deliveries=target.agent_deliveries,
        )

    def _require_reviewed_agent(
        self,
        prepared: PreparedAgentPlan,
        source: SharedPlanSource,
        expected_plan_id: str,
        expected_execution_digest: str,
        repository_ids: set[str],
        expected_repository_instance_ids: dict[str, str],
    ) -> None:
        from oh_goon.core.product_identity import repository_id, repository_subject_instance_id

        if (
            repository_ids != {repository_id(prepared.repository)}
            or set(expected_repository_instance_ids) != repository_ids
            or expected_repository_instance_ids[repository_id(prepared.repository)]
            != repository_subject_instance_id(prepared.repository)
        ):
            raise FleetPlanInvalid("Agent Team instance changed after preview")
        if source.sha256 != prepared.source_sha256:
            raise FleetPlanInvalid("Shared Agent source changed after review")
        _require_expected_plan_identity(prepared.plan, expected_plan_id)
        if build_execution_lock(prepared.plan).digest != expected_execution_digest:
            raise FleetPlanInvalid("Agent execution identity changed after preview; preview again")

    def resolve(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
        root_expected_name: str | None = None,
    ) -> ResolvedFleetPlan:
        return self._resolver.resolve(
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            root_expected_name=root_expected_name,
        )

    def resolve_with_source(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
        root_expected_name: str | None = None,
    ) -> tuple[ResolvedFleetPlan, str]:
        return self._resolver.resolve_with_source(
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            root_expected_name=root_expected_name,
        )

    def input_definitions(
        self,
        plan_path: Path,
        *,
        root_expected_name: str | None = None,
    ) -> tuple[PlanInputDefinition, ...]:
        return self._resolver.input_definitions(plan_path, root_expected_name=root_expected_name)

    def input_definitions_with_source(
        self,
        plan_path: Path,
        *,
        root_expected_name: str | None = None,
    ) -> tuple[tuple[PlanInputDefinition, ...], str]:
        return self._resolver.input_definitions_with_source(
            plan_path, root_expected_name=root_expected_name
        )

    def inspect_inputs_with_source(
        self,
        plan_path: Path,
        *,
        root_expected_name: str | None = None,
    ) -> tuple[tuple[InputInspection, ...], str]:
        """Thin read-only adapter for the canonical resolver's single source cut."""
        return self._resolver.inspect_inputs_with_source(
            plan_path, root_expected_name=root_expected_name
        )

    def inspect_input_interface_with_source(
        self,
        plan_path: Path,
        *,
        root_expected_name: str | None = None,
    ) -> tuple[InputInterfaceInspection, str]:
        return self._resolver.inspect_input_interface_with_source(
            plan_path, root_expected_name=root_expected_name
        )

    def lock(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
        output: Path | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        caller_input_file: CallerInputFileIdentity | None = None,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
    ) -> ExecutionLock:
        return generate_execution_lock(
            self._resolver,
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            output=output,
            external_artifacts=external_artifacts,
            caller_input_file=caller_input_file,
            source_graph=source_graph,
            repository=repository,
        )

    def resolve_locked(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None,
        inputs: dict[str, PlanInputValue] | None,
        lock_path: Path | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
    ) -> tuple[ResolvedFleetPlan, str, str]:
        plan, source_sha256, lock = _resolve_locked_execution(
            self._resolver,
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            lock_path=lock_path,
            external_artifacts=external_artifacts,
            source_graph=source_graph,
            repository=repository,
        )
        return plan, source_sha256, lock.digest

    def prepare_execution_target(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
        source: FleetPlanSource | None = None,
        expected_plan_id: str | None = None,
        root_expected_name: str | None = None,
        lock_path: Path | None = None,
        caller_input_file: CallerInputFileIdentity | None = None,
        caller_input_origins: Mapping[str, PlanCallerOrigin] | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        repository_goon: bool = False,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
    ) -> FleetPlanTarget:
        """Authoritative execution-entry boundary: resolve once, verify, then freeze target."""
        return prepare_execution_target(
            self._resolver,
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            source=source,
            expected_plan_id=expected_plan_id,
            root_expected_name=root_expected_name,
            lock_path=lock_path,
            caller_input_file=caller_input_file,
            caller_input_origins=caller_input_origins,
            external_artifacts=external_artifacts,
            repository_goon=repository_goon,
            source_graph=source_graph,
            repository=repository,
        )

    def prepare_reviewed_execution_target(
        self,
        plan_path: Path,
        *,
        expected_execution_digest: str,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
        source: FleetPlanSource | None = None,
        expected_plan_id: str | None = None,
        root_expected_name: str | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        source_graph: FleetPlanSourceGraph | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
    ) -> FleetPlanTarget:
        return prepare_reviewed_execution_target(
            self._resolver,
            plan_path,
            expected_execution_digest=expected_execution_digest,
            extensions_path=extensions_path,
            inputs=inputs,
            source=source,
            expected_plan_id=expected_plan_id,
            root_expected_name=root_expected_name,
            external_artifacts=external_artifacts,
            source_graph=source_graph,
            reviewed_repository_source=reviewed_repository_source,
        )

    def explain(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
    ) -> FleetPlanResolutionReport:
        return self._resolver.explain(plan_path, extensions_path=extensions_path, inputs=inputs)

    def explain_routing(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
        caller_file: CallerFileRoutingOrigin | None = None,
    ) -> dict[str, object]:
        """Thin adapter; the canonical resolver owns all values and source cuts."""
        return self._resolver.explain_routing(
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            caller_file=caller_file,
        )

    def check(
        self,
        root: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
    ) -> FleetPlanCheckReport:
        return self._resolver.check(root, extensions_path=extensions_path, inputs=inputs)

    def diff(
        self,
        before_path: Path,
        after_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
    ) -> FleetPlanSemanticDiff:
        return self._resolver.diff(
            before_path, after_path, extensions_path=extensions_path, inputs=inputs
        )

    def prepare(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
    ) -> tuple[ResolvedFleetPlan, tuple[ManagedExtension, ...]]:
        """Acquire declared runtimes, then return the exact runnable resolved plan."""
        source_graph = self._resolver.analyze_source(plan_path)
        imported = prepare_declared_plan_runtimes(
            source_graph,
            extensions_path=extensions_path,
            extensions=self._extensions,
            tools=self._tools,
        )
        return (
            self._resolver.resolve_source_graph(
                source_graph, extensions_path=extensions_path, inputs=inputs
            ),
            imported,
        )

    def preview(
        self,
        plan_path: Path,
        repository: Path,
        *,
        extensions_path: Path | None = None,
        inputs: dict[str, PlanInputValue] | None = None,
    ) -> FleetPlanPreview:
        return self._resolver.preview(
            plan_path, repository, extensions_path=extensions_path, inputs=inputs
        )

    def preview_resolved(self, plan: ResolvedFleetPlan, repository: Path) -> FleetPlanPreview:
        return preview_plan(repository, plan)

    def run(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None = None,
        repository_ids: set[str] | None = None,
        all_repositories: bool = False,
        fleet_run_id: str | None = None,
        requested_priority: SchedulingPriority = SchedulingPriority.NORMAL,
        inputs: dict[str, PlanInputValue] | None = None,
        source: FleetPlanSource | None = None,
        expected_plan_id: str | None = None,
        expected_repository_instance_ids: dict[str, str] | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
        root_expected_name: str | None = None,
        lock_path: Path | None = None,
        caller_input_file: CallerInputFileIdentity | None = None,
        caller_input_origins: Mapping[str, PlanCallerOrigin] | None = None,
        agent_repository_root: Path | None = None,
        agent_skill_root: Path | None = None,
        allowed_agent_acceptance: tuple[str, ...] = (),
        agent_handoff: "FrozenAgentStepHandoff | None" = None,
        agent_connection: AgentConnectionSelection | None = None,
        native_agent: ResolvedNativeAgent | None = None,
        native_workspace: Path | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        repository_goon: bool = False,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
    ) -> FleetRunState:
        # RUN-7: Python/service ingress must not bypass the same original
        # enrolled-Run pre-resolution cut as CLI/HTTP. This checks membership
        # only; the Fleet lifecycle still owns final admission and revocation.
        self.require_plan_ingress_preparation(fleet_run_id)

        if repository is not None:
            from oh_goon.core.product_identity import repository_id as identify_context_repository

            if all_repositories or repository_ids != {identify_context_repository(repository)}:
                raise FleetPlanInvalid("Resolution repository differs from selected Run scope")
            if native_workspace is not None and repository.resolve() != native_workspace.resolve():
                raise FleetPlanInvalid(
                    "Native workspace differs from selected resolution repository"
                )
        if source_graph is not None:
            _selected_source_graph(self._resolver, plan_path, source_graph=source_graph)
        if repository_goon:
            from oh_goon.core.product_identity import repository_id as identify_source_repository

            if (
                plan_path.name != "goon.yml"
                or all_repositories
                or repository_ids != {identify_source_repository(plan_path.parent)}
            ):
                raise FleetPlanInvalid(
                    "Repository Goon source requires the exact selected repository root goon.yml"
                )
        if caller_input_file is not None:
            require_caller_file_fresh(caller_input_file)
        if native_workspace is not None and native_agent is None:
            raise FleetPlanInvalid("A native workspace requires its frozen native selection")
        agent_selected = bool(
            agent_repository_root
            or agent_skill_root
            or allowed_agent_acceptance
            or agent_handoff is not None
            or native_agent is not None
        )
        if agent_selected:
            if native_agent is not None:
                if (
                    native_workspace is None
                    or agent_connection is not None
                    or agent_handoff is not None
                ):
                    raise FleetPlanInvalid(
                        "Native Plan requires one explicit workspace and its frozen native selection"
                    )
                native_workspace = native_workspace.resolve(strict=True)
                source_graph = _selected_source_graph(
                    self._resolver, plan_path, source_graph=source_graph
                )
                session = source_graph.validate_agent_selection(
                    native_selected=True,
                    native_implementation=native_agent.agent,
                    require_review_phases=False,
                )
                if session is not None and session != native_agent.session:
                    raise FleetPlanInvalid(
                        "Authored Pi session differs from the resolved native selection"
                    )
                read_only_workspace = all(
                    step.requested_effects.repository_access == "read_only"
                    for owner, identifier in source_graph.agent_step_sources()
                    for step in source_graph.node(owner).compiled.steps
                    if isinstance(step, AgentPlanStep) and step.step_id == identifier
                )
                # These are fixed authored effects from the same captured graph
                # passed to resolution below, not a second source interpretation.
                native_agent = self._prepare_native_agent(
                    native_agent, native_workspace, read_only_workspace=read_only_workspace
                )
            if (
                not self._standard_local_fleet
                or self._content_store is None
                or agent_repository_root is None
                or agent_skill_root is None
                or not allowed_agent_acceptance
                or all_repositories
                or repository_ids is None
                or len(repository_ids) != 1
                or source is not None
                or root_expected_name is not None
            ):
                raise FleetPlanInvalid(
                    "standard-local Agent requires explicit single-repository scope, "
                    "repository/Skill roots and acceptance profile"
                )
            lock = load_execution_lock(lock_path or (plan_path.parent / LOCK_FILE_NAME))
            handoff: FrozenAgentStepHandoff | dict[str, FrozenAgentStepHandoff]
            if agent_handoff is None:
                plan, handoff, source_sha256 = self._resolver.resolve_frozen_agents(
                    plan_path,
                    inputs=inputs or {},
                    repository_root=agent_repository_root,
                    skill_root=agent_skill_root,
                    allowed_acceptance=allowed_agent_acceptance,
                    extensions_path=extensions_path,
                    connection=agent_connection,
                    locked_skills=lock.skill_sources,
                    require_review_phases=False,
                    source_graph=source_graph,
                    native_agent=native_agent,
                    repository=native_workspace if native_agent is not None else repository,
                    git_service=self._native_git_service if native_agent is not None else None,
                )
            else:
                plan, handoff, source_sha256 = self._resolver.resolve_frozen_agent(
                    plan_path,
                    inputs=inputs or {},
                    repository_root=agent_repository_root,
                    skill_root=agent_skill_root,
                    allowed_acceptance=allowed_agent_acceptance,
                    extensions_path=extensions_path,
                    handoff=agent_handoff,
                    locked_skills=lock.skill_sources,
                    source_graph=source_graph,
                )
            from oh_goon.core.agent_review_plan import agent_review_phases

            if agent_review_phases(plan):
                raise FleetPlanInvalid(
                    "phase-classified Agent Plans require explicit review-pass, write-scope and deadline budgets"
                )
            if any(agent_phase_role(step) in ("adjudication", "proposal") for step in plan.steps):
                raise FleetPlanInvalid(
                    "adjudication and repair Agents require a review-repair loop"
                )
            if expected_plan_id is not None and expected_plan_id != plan.plan_id:
                raise FleetPlanInvalid("Agent Plan identity changed after review")
            from oh_goon.core.product_identity import repository_id

            handoffs = handoff.values() if isinstance(handoff, dict) else [handoff]
            if native_workspace is not None:
                # Every evidence scope must be contained in the one
                # explicit native workspace; scopes may differ per
                # occurrence. Identity is the workspace itself.
                for h in handoffs:
                    captured_path = (
                        agent_repository_root / h.source.repository_reference.removeprefix("local:")
                    ).resolve(strict=True)
                    if captured_path != native_workspace and not captured_path.is_relative_to(
                        native_workspace
                    ):
                        raise FleetPlanInvalid(
                            "Captured Agent repository differs from the explicit native workspace"
                        )
                repo_path = native_workspace
            else:
                repo_path = agent_repository_root / next(
                    iter(handoffs)
                ).source.repository_reference.removeprefix("local:")
            if native_agent is not None and native_workspace is not None:
                assert isinstance(handoff, dict)
                require_native_workspace_runtime_separation(
                    native_workspace,
                    read_only_workspace=all(
                        isinstance(step, ResolvedAgentStep)
                        and handoff[step.step_id].requested_effects.repository_access == "read_only"
                        for step in plan.steps
                    ),
                )
            owner = next(iter(repository_ids))
            if repository_id(repo_path) != owner:
                raise FleetPlanInvalid(
                    "frozen Agent repository differs from selected Fleet repository"
                )
            verify_execution_lock(
                build_execution_lock(plan, external_artifacts=external_artifacts), lock
            )
            target = self._agent_target(
                plan,
                handoff,
                source_sha256,
                owner,
                caller_input_file=caller_input_file,
                repository_goon=repository_goon,
                lock_artifacts=lock.external,
            )
        else:
            target = self.prepare_execution_target(
                plan_path,
                extensions_path=extensions_path,
                inputs=inputs,
                source=source,
                expected_plan_id=expected_plan_id,
                root_expected_name=root_expected_name,
                lock_path=lock_path,
                caller_input_file=caller_input_file,
                caller_input_origins=caller_input_origins,
                external_artifacts=external_artifacts,
                repository_goon=repository_goon,
                source_graph=source_graph,
                repository=repository,
            )
        if agent_selected and target.plan.configuration is not None and caller_input_origins:
            target = target.model_copy(
                update={
                    "plan": target.plan.model_copy(
                        update={
                            "configuration": target.plan.configuration.with_caller_origins(
                                caller_input_origins
                            )
                        }
                    )
                }
            )
        if caller_input_file is not None:
            require_caller_file_fresh(caller_input_file)
        if reviewed_repository_source is not None:
            target = target.model_copy(
                update={"reviewed_repository_source": reviewed_repository_source}
            )
        if source_graph is not None and source_graph.application_target:
            from oh_goon.core.models.repository import ApplicationSubject

            if (
                not self._standard_local_fleet
                or agent_selected
                or repository is not None
                or repository_ids is not None
                or all_repositories
                or expected_repository_instance_ids is not None
                or caller_input_file is None
                or source_graph.application_target != caller_input_file
                or reviewed_repository_source is not None
                or lock_path != caller_input_file.caller_root / LOCK_FILE_NAME
            ):
                raise FleetPlanInvalid("Application execution requires a manual locked local Plan")
            fleet_run_id = fleet_run_id or new_fleet_run_id()
            subject = ApplicationSubject(
                subject_id=ApplicationSubject.owner_id(fleet_run_id),
                fleet_run_id=fleet_run_id,
                execution_digest=target.identity.digest,
                local_instance_id=source_graph.projects()[0].local_instance_id,
            )
            target = target.model_copy(update={"application": subject})
            target.require_execution_identity()
        invocation_source = target.source
        return self._runs.start_prepared_plan(
            target,
            repository_ids=repository_ids,
            all_repositories=all_repositories,
            fleet_run_id=fleet_run_id,
            requested_priority=requested_priority,
            expected_repository_instance_ids=expected_repository_instance_ids,
            source=(
                FleetRunSource.CICD
                if isinstance(invocation_source, TeamGoonSource)
                else FleetRunSource.SHARED_RUN
                if isinstance(invocation_source, SharedPlanSource)
                else FleetRunSource.MANUAL
            ),
            created_agent_deliveries=target.agent_deliveries if agent_selected else (),
        )

    def _agent_target(
        self,
        plan: ResolvedFleetPlan,
        handoff: FrozenAgentStepHandoff | dict[str, FrozenAgentStepHandoff],
        source_sha256: str,
        owner: str,
        *,
        repair: AgentRepairContext | None = None,
        caller_input_file: CallerInputFileIdentity | None = None,
        repository_goon: bool = False,
        lock_artifacts: tuple[LockedExternalArtifact, ...] = (),
        source: SharedPlanSource | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
        continuation_receipt: AgentContinuationReceipt | None = None,
        candidate_workspace: CandidateWorkspaceAdmission | None = None,
    ) -> FleetPlanTarget:
        if self._content_store is None:
            raise FleetPlanInvalid("frozen Agent delivery requires an available content store")
        if caller_input_file is not None and plan.configuration is not None:
            plan = plan.model_copy(
                update={
                    "configuration": plan.configuration.with_caller_origins(
                        {}, caller_file_sha256=caller_input_file.sha256
                    )
                }
            )
        agents = [step for step in plan.steps if isinstance(step, ResolvedAgentStep)]
        deliveries = (
            handoff if isinstance(handoff, dict) else {agent.step_id: handoff for agent in agents}
        )
        references: list[AgentStepDeliveryReference] = []
        try:
            for agent in agents:
                packet = deliveries[agent.step_id].encode_prework_delivery()
                stored = self._content_store.put_frozen_bytes(packet, owner_repository_id=owner)
                references.append(
                    AgentStepDeliveryReference(
                        step_id=agent.step_id,
                        handoff_identity=agent.handoff_identity,
                        delivery_sha256=agent.delivery_sha256,
                        reference_id=stored.reference_id,
                    )
                )
            return FleetPlanTarget(
                kind="fleet_plan",
                plan=plan,
                source=source
                or (TeamGoonSource if repository_goon else PlanFileSource)(sha256=source_sha256),
                identity=ExecutionIdentity(
                    digest=build_execution_lock(plan, external_identities=lock_artifacts).digest
                ),
                lock_artifacts=lock_artifacts,
                agent_deliveries=tuple(references),
                agent_repair=repair,
                caller_input_file=caller_input_file,
                reviewed_repository_source=reviewed_repository_source,
                agent_continuation=continuation_receipt,
                candidate_workspace=candidate_workspace,
            )
        except Exception as error:
            for reference in references:
                try:
                    self._content_store.release_reference(
                        reference.reference_id, owner_repository_id=owner
                    )
                except Exception as cleanup_error:
                    error.add_note(f"unadmitted Agent source cleanup failed: {cleanup_error}")
            raise

    def inspect_repair_recovery(self, campaign_id: str) -> RepairRecoveryInspection:
        """Report the recorded boundary without claiming it or preparing execution."""
        retained, details, approval = self._runs.repair_recovery_evidence(campaign_id)
        return inspect_recovery(
            retained,
            details,
            approved=approval is not None,
            now=utc_now(),
        )

    def repair(
        self,
        plan_path: Path,
        *,
        budget: AgentRepairBudget,
        automatic_recovery: bool = False,
        failover_connections: tuple[AgentConnection, ...] = (),
        failover_models: tuple[str, ...] = (),
        resume_review: bool = False,
        milestones: AgentGoalPolicy | None = None,
        milestone: MilestoneSelection | None = None,
        repository_id: str,
        inputs: dict[str, PlanInputValue],
        agent_repository_root: Path,
        agent_skill_root: Path,
        allowed_agent_acceptance: tuple[str, ...],
        fleet_run_id: str | None = None,
        lock_path: Path | None = None,
        extensions_path: Path | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        requested_priority: SchedulingPriority = SchedulingPriority.NORMAL,
        review_write_roots: tuple[str, ...] | None = None,
        agent_connection: AgentConnection | None = None,
        native_agent: ResolvedNativeAgent | None = None,
        native_workspace: Path | None = None,
        caller_input_file: CallerInputFileIdentity | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        repository_goon: bool = False,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
        agent_selection: RunAgentSelection | None = None,
        root_expected_name: str | None = None,
        reviewed_source: SharedPlanSource | None = None,
        expected_plan_id: str | None = None,
        expected_execution_digest: str | None = None,
        expected_repository_instance_ids: dict[str, str] | None = None,
    ) -> AgentRepairResult:
        """Bounded caller-authorized repair, using only original separately admitted Runs.

        The original lock reviews the first source. Subsequent captures are permitted
        only by this frozen budget and unchanged original Plan/Skill configuration.
        No execution lock is rewritten and no independent runner/journal is created.
        """
        selected_repository = repository
        repair_id = fleet_run_id or new_fleet_run_id()
        if automatic_recovery and (
            automatic_recovery is not True
            or not fleet_run_id
            or not fleet_run_id.strip()
            or review_write_roots is None
            or agent_selection is not None
        ):
            raise FleetPlanInvalid(
                "Automatic recovery requires an explicitly named local review–repair campaign"
            )
        native_routes: tuple[ResolvedNativeAgent, ...] = ()
        reuse = None
        parent_approval = None
        if resume_review or failover_models:
            if (
                not automatic_recovery
                or not failover_models
                or failover_connections
                or milestones
                or milestone
                or native_agent is None
                or agent_connection is not None
                or type(resume_review) is not bool
            ):
                raise FleetPlanInvalid(
                    "Native review alternatives require supervised native repair with explicit free models"
                )
            if resume_review:
                parent, original_runs, parent_approval = self._runs.repair_recovery_evidence(
                    repair_id
                )
                if (
                    parent.intent is None
                    or not parent_approval
                    or (
                        parent.intent.budget != budget
                        or parent.intent.write_roots != review_write_roots
                        or parent.intent.repository_id != repository_id
                    )
                ):
                    raise FleetPlanInvalid(
                        "Original review authority, budget or repository changed"
                    )
                repair_id = review_continuation_id(parent)
        routes: tuple[AgentConnection, ...] = ()
        if milestones is not None:
            if not automatic_recovery or type(milestones) is not AgentGoalPolicy:
                raise FleetPlanInvalid("Milestones require a supervised local repair campaign")
            milestones = AgentGoalPolicy.model_validate(milestones.model_dump())
        if failover_connections:
            if not automatic_recovery or agent_connection is None or native_agent is not None:
                raise FleetPlanInvalid(
                    "Provider failover requires a supervised direct provider campaign"
                )
            agent_connection = agent_connection.model_copy(deep=True)
            routes = (
                agent_connection,
                *validate_failover_connections(agent_connection, failover_connections),
            )
            require_failover_credentials(routes)
        if native_workspace is not None and native_agent is None:
            raise FleetPlanInvalid("A native workspace requires its frozen native selection")
        self.require_plan_ingress_preparation(repair_id)
        if agent_selection is not None:
            if (
                native_agent is not None
                or native_workspace is not None
                or agent_connection is not None
            ):
                raise FleetPlanInvalid(
                    "Shared Agent selection cannot be mixed with resolved provider authority"
                )
            if (
                reviewed_source is None
                or expected_plan_id is None
                or expected_execution_digest is None
                or expected_repository_instance_ids is None
                or selected_repository is None
                or root_expected_name is None
            ):
                raise FleetPlanInvalid(
                    "Reviewed Agent repair requires complete source and target authority"
                )
        elif any(
            value is not None
            for value in (
                reviewed_source,
                expected_plan_id,
                expected_execution_digest,
            )
        ):
            raise FleetPlanInvalid("Reviewed Agent repair requires its exact captured selection")
        if selected_repository is not None:
            from oh_goon.core.product_identity import repository_id as identify_context_repository

            if identify_context_repository(selected_repository) != repository_id:
                raise FleetPlanInvalid("Resolution repository differs from selected repair scope")
            if (
                native_workspace is not None
                and selected_repository.resolve() != native_workspace.resolve()
            ):
                raise FleetPlanInvalid(
                    "Native workspace differs from selected resolution repository"
                )
        if source_graph is not None:
            _selected_source_graph(self._resolver, plan_path, source_graph=source_graph)
        if repository_goon:
            from oh_goon.core.product_identity import repository_id as identify_source_repository

            if (
                plan_path.name != "goon.yml"
                or identify_source_repository(plan_path.parent) != repository_id
            ):
                raise FleetPlanInvalid(
                    "Repository Goon repair requires the exact selected repository root goon.yml"
                )
        if caller_input_file is not None:
            require_caller_file_fresh(caller_input_file)
        if not self._standard_local_fleet or self._content_store is None:
            raise FleetPlanInvalid(
                "bounded Agent repair requires explicit standard-local execution"
            )
        if native_agent is not None:
            if native_agent.uses_persistent_pi_session:
                raise PiSessionUnavailable("Persistent Pi sessions require a standalone fresh Run")
            if review_write_roots is None:
                raise FleetPlanInvalid("Native repair requires the complete review campaign")
            if native_workspace is None or agent_connection is not None:
                raise FleetPlanInvalid(
                    "Native repair requires one explicit workspace and its frozen native selection"
                )
            require_pi_session_execution(
                native_agent.session, agent=native_agent.agent, interactive=native_agent.interactive
            )
            if native_agent.profile.backend == "bubblewrap":
                self._require_native_git_scope()
            native_workspace = native_workspace.resolve(strict=True)
            # A campaign contains a later writable apply phase even though its
            # reasoning phases must retain read-only preflight semantics.
            require_native_workspace_runtime_separation(native_workspace, read_only_workspace=False)
        content_store = self._content_store
        if type(budget) is not AgentRepairBudget:
            raise FleetPlanInvalid("repair requires explicit typed attempt and deadline limits")
        budget = AgentRepairBudget.model_validate(budget.model_dump())
        selected_inputs = dict(inputs)
        accepted = tuple(allowed_agent_acceptance)
        deadline_at = utc_now() + timedelta(seconds=budget.timeout_seconds)
        deadline = time.monotonic() + budget.timeout_seconds
        attempts: list[FleetRunDetail] = []
        prior = None
        pending_decision = False
        pending_switch: AgentProviderSwitch | None = None
        approval = None
        supervision_revision = 0
        if automatic_recovery:
            checkpoint, children, approval = self._runs.repair_recovery_evidence(repair_id)
            if checkpoint.terminal_decision is None:
                supervision_revision = self._runs.require_supervision(repair_id)
            if checkpoint.records:
                prior = checkpoint
                attempts.extend(children)
        if prior is not None:
            intent = prior.intent
            if (
                intent is None
                or intent.campaign_id != repair_id
                or intent.repository_id != repository_id
                or approval is None
            ):
                raise FleetPlanInvalid("Campaign was not approved for automatic recovery")
            if budget != intent.budget or review_write_roots != intent.write_roots:
                raise FleetPlanInvalid("Recovery changed campaign limits or write authority")
            if prior.terminal_decision is None:
                deadline_at = intent.deadline_at
                deadline = min(
                    deadline, time.monotonic() + (deadline_at - utc_now()).total_seconds()
                )
            inspection = inspect_recovery(prior, tuple(attempts), approved=True, now=utc_now())
            if inspection.action == "observe":
                self._runs.observe_campaign_worker(
                    repair_id,
                    expected_revision=prior.latest_revision,
                    deadline=deadline,
                    cancelled=cancel_requested,
                )
                # Exit is only a wake-up. A terminal receipt from the original owner
                # and the same campaign revision are required before taking custody.
                current, children, current_approval = self._runs.repair_recovery_evidence(repair_id)
                if current.records != prior.records or current_approval != approval:
                    raise FleetPlanInvalid("Campaign changed while observing the original worker")
                prior = current
                attempts = list(children)
                inspection = inspect_recovery(prior, children, approved=True, now=utc_now())
            if inspection.action in {"observe", "blocked"}:
                raise FleetPlanInvalid(inspection.reason)
            pending_decision = inspection.action == "decide" and inspection.next_phase is not None
            last_fact = prior.records[-1].fact
            if isinstance(last_fact, AgentCampaignDecision):
                pending_switch = last_fact.provider_switch
        campaign_revision: int | None = None
        campaign: AgentReviewRepairCampaign | None = None
        maximum_runs = budget.max_attempts
        current_selection: AgentCampaignUnstartedSelection | None = None
        redaction_steps: tuple[ResolvedPlanStep, ...] = ()
        passed_test_step_id: str | None = None
        from oh_goon.runtime.journal import CampaignControlConflict, CampaignSupervisionStopped

        def latest_control() -> AgentCampaignControlReceipt | None:
            if not automatic_recovery or campaign_revision is None:
                return None
            return self._runs.agent_campaign_control(repair_id)

        def operator_cancelled() -> bool:
            receipt = latest_control()
            return receipt is not None and receipt.action == "cancel"

        def stop_requested() -> RepairStop | None:
            if cancel_requested is not None and cancel_requested():
                return RepairStop.CANCELLED
            if time.monotonic() >= deadline or (automatic_recovery and utc_now() >= deadline_at):
                return RepairStop.TIMED_OUT
            if (
                campaign is not None
                and campaign.goal
                and campaign.progress
                and goal_stalled(campaign.goal, campaign.progress, utc_now())
            ):
                return RepairStop.NO_PROGRESS
            return None

        def commit_policy(
            reason: RepairStop | None,
            message: str = "",
            *,
            next_phase: str | None = None,
            provider_switch: AgentProviderSwitch | None = None,
        ) -> None:
            nonlocal campaign_revision
            assert campaign_revision is not None
            retained, consumed, unresolved = self._runs.campaign_decision_inputs(repair_id)
            last_child = (
                retained.phases[-1].fleet_run_id
                if retained.phases and retained.records[-1].fact == retained.phases[-1]
                else None
            )
            from oh_goon.integrations.fleet_plan_secret_redaction import redact_host_secret_text

            for step in redaction_steps:
                message = redact_host_secret_text(step, message)
            message = redact_diagnostic_text(message)
            if len(message) > MAX_AGENT_CAMPAIGN_MESSAGE_CHARS:
                message = TRUNCATED_AGENT_CAMPAIGN_MESSAGE
            # The predecessor and outcome bind this retry identity to one policy decision.
            import hashlib

            decision = AgentCampaignDecision(
                campaign_id=repair_id,
                recorded_at=utc_now() if automatic_recovery else None,
                expected_revision=campaign_revision,
                decision_id=hashlib.sha256(
                    f"{repair_id}:{campaign_revision}:{reason or next_phase}".encode()
                ).hexdigest(),
                phase_ordinal=len(retained.phases),
                remaining_runs=maximum_runs - len(retained.phases),
                consumed_runs=tuple(consumed),
                verified_execution_digest=build_execution_lock(
                    campaign.original, external_identities=lock.external
                ).digest
                if campaign is not None and reason is RepairStop.CONVERGED and milestone is not None
                else None,
                unresolved_run_ids=tuple(unresolved),
                candidate_identity=campaign.candidate_identity if campaign is not None else None,
                scope_identity=campaign.scope_identity if campaign is not None else None,
                next_phase=next_phase,
                next_step_ids=tuple(step.step_id for step in campaign.plan.steps)
                if reason is None and campaign is not None
                else tuple(step.step_id for step in plan.steps)
                if reason is None
                else (),
                unstarted_selection=current_selection if reason is not None else None,
                stop_reason=reason,
                goal_progress=campaign.progress
                if campaign and campaign.progress and campaign.progress.fleet_run_id == last_child
                else None,
                goal_proposal=campaign.proposal
                if campaign and last_child and campaign.review_run_id == last_child
                else None,
                provider_switch=provider_switch,
                regression_recovery=campaign.regression_recovery
                if reason is None and campaign is not None and provider_switch is None
                else None,
                passed_test_step_id=passed_test_step_id
                if reason is RepairStop.TEST_PASSED
                else None,
                message=message,
            )
            committed = self._runs.commit_agent_campaign_decision(decision)
            campaign_revision = committed.latest_revision

        def result(reason: RepairStop, message: str = "") -> AgentRepairResult:
            if reason is RepairStop.SUPERVISION_DISABLED:
                message = (
                    "Supervision stopped. Inspect the original Runs before any fresh approval."
                )
            if campaign and campaign.goal and not message:
                if reason is RepairStop.NO_PROGRESS:
                    message = "No verified gain. Reconsider the unmet checks or write scope."
                elif reason is RepairStop.ATTEMPTS_EXHAUSTED:
                    message = "No remaining repair cycle. Review the unmet checks before admitting more work."
            if campaign_revision is not None:
                if reason in {RepairStop.CONVERGED, RepairStop.TEST_PASSED}:
                    reason = stop_requested() or (
                        RepairStop.CANCELLED if operator_cancelled() else reason
                    )
                try:
                    commit_policy(reason, message)
                except CampaignSupervisionStopped:
                    return result(RepairStop.SUPERVISION_DISABLED)
                except CampaignControlConflict:
                    if not operator_cancelled():
                        raise
                    commit_policy(RepairStop.CANCELLED)
                return self._runs.agent_campaign_result(repair_id)
            return AgentRepairResult(
                repair_id,
                budget,
                reason,
                tuple(attempts),
                redact_diagnostic_text(message),
            )

        def release_unadmitted(target: FleetPlanTarget) -> str:
            message = ""
            for delivery in target.agent_deliveries:
                try:
                    content_store.release_reference(
                        delivery.reference_id,
                        owner_repository_id=repository_id,
                    )
                except Exception as cleanup_error:
                    message = f"{message}; unadmitted source cleanup failed: {cleanup_error}"
            return message

        def discard_unadmitted_source(
            target: FleetPlanTarget, reason: RepairStop, message: str = ""
        ) -> AgentRepairResult:
            return result(reason, message + release_unadmitted(target))

        if (stop := stop_requested()) is not None:
            return result(stop)
        prepared_agent_plan = None
        if agent_selection is not None:
            assert selected_repository is not None and root_expected_name is not None
            try:
                prepared_agent_plan = self.prepare_agent_plan(
                    plan_path,
                    selection=agent_selection,
                    repository=selected_repository,
                    inputs=selected_inputs,
                    root_expected_name=root_expected_name,
                    require_review_phases=review_write_roots is not None,
                    cancel_requested=lambda: stop_requested() is not None,
                )
            except OperationCancelledError:
                return result(stop_requested() or RepairStop.CANCELLED)
            if (stop := stop_requested()) is not None:
                return result(stop)
            assert reviewed_source is not None
            assert expected_plan_id is not None and expected_execution_digest is not None
            assert expected_repository_instance_ids is not None
            self._require_reviewed_agent(
                prepared_agent_plan,
                reviewed_source,
                expected_plan_id,
                expected_execution_digest,
                {repository_id},
                expected_repository_instance_ids,
            )
            selected_inputs = prepared_agent_plan.capture_options["inputs"]
            agent_repository_root = prepared_agent_plan.capture_options["repository_root"]
            agent_skill_root = prepared_agent_plan.capture_options["skill_root"]
            accepted = prepared_agent_plan.capture_options["allowed_acceptance"]
            native_agent = prepared_agent_plan.capture_options.get("native_agent")
            if native_agent is not None:
                native_workspace = prepared_agent_plan.repository
                require_native_workspace_runtime_separation(
                    native_workspace, read_only_workspace=False
                )
        lock = (
            build_execution_lock(prepared_agent_plan.plan)
            if prepared_agent_plan is not None
            else load_execution_lock(lock_path or (plan_path.parent / LOCK_FILE_NAME))
        )
        if prior is not None and (
            prior.intent is None or lock.digest != prior.intent.original_execution_digest
        ):
            raise FleetPlanInvalid("Recovery requires the original execution lock")
        capture_options: AgentCaptureOptions = dict(
            inputs=selected_inputs,
            repository_root=agent_repository_root,
            skill_root=agent_skill_root,
            allowed_acceptance=accepted,
            extensions_path=extensions_path,
            cancel_requested=lambda: stop_requested() is not None,
            connection=AgentConnection.model_validate(agent_connection.model_dump())
            if agent_connection is not None
            else None,
            locked_skills=lock.skill_sources,
            locked_sources=lock.execution_sources,
            require_review_phases=review_write_roots is not None,
            blind_snapshot=getattr(lock, "blind_snapshot", False),
            source_graph=source_graph,
            native_agent=native_agent,
            repository=native_workspace if native_agent is not None else selected_repository,
            git_service=self._native_git_service if native_agent is not None else None,
        )
        if prepared_agent_plan is not None:
            capture_options = prepared_agent_plan.capture_options.copy()
            capture_options["cancel_requested"] = lambda: stop_requested() is not None
            source_graph = capture_options.get("source_graph")
        target_handoff: FrozenAgentStepHandoff | dict[str, FrozenAgentStepHandoff]
        try:
            if prepared_agent_plan is None and source_graph is None:
                source_graph = self._resolver.analyze_source(
                    plan_path,
                    root_expected_name=root_expected_name,
                    locked_sources=lock.execution_sources,
                    cancel_requested=capture_options["cancel_requested"],
                )
                capture_options["source_graph"] = source_graph
            if prepared_agent_plan is None and native_agent is not None:
                assert source_graph is not None and native_workspace is not None
                session = source_graph.validate_agent_selection(
                    native_selected=True,
                    native_implementation=native_agent.agent,
                    require_review_phases=True,
                )
                if session is not None and session != native_agent.session:
                    raise FleetPlanInvalid(
                        "Authored Pi session differs from the resolved native selection"
                    )
                if (stop := stop_requested()) is not None:
                    return result(stop)
                native_agent = self._prepare_native_agent(
                    native_agent, native_workspace, read_only_workspace=True
                )
                capture_options["native_agent"] = native_agent
                if failover_models:
                    from oh_goon.runtime.agent_providers import require_native_review_catalog

                    native_routes = native_review_routes(native_agent, failover_models)
                    require_native_review_catalog(native_agent, failover_models)
                    if resume_review:
                        native_routes = native_routes[1:]
                        reuse = review_reuse_for(
                            parent, original_runs, native_route_digest(native_routes[0])
                        )
            if review_write_roots is not None:
                plan, handoffs, source_sha = (
                    (
                        prepared_agent_plan.plan,
                        prepared_agent_plan.handoffs,
                        prepared_agent_plan.source_sha256,
                    )
                    if prepared_agent_plan is not None
                    else self._resolver.resolve_frozen_agents(plan_path, **capture_options)
                )
                campaign = AgentReviewRepairCampaign(
                    plan,
                    handoffs,
                    resolver=self._resolver,
                    plan_path=plan_path,
                    capture_options=capture_options,
                    passes=budget.max_attempts,
                    write_roots=review_write_roots,
                    lock_artifacts=lock.external,
                    provider_connections=routes,
                    native_routes=native_routes,
                    review_only=resume_review,
                )
                target_handoff = handoffs
            else:
                plan, single_handoff, source_sha = self._resolver.resolve_frozen_agent(
                    plan_path,
                    inputs=selected_inputs,
                    repository_root=agent_repository_root,
                    skill_root=agent_skill_root,
                    allowed_acceptance=accepted,
                    extensions_path=extensions_path,
                    cancel_requested=capture_options["cancel_requested"],
                    locked_skills=lock.skill_sources,
                    source_graph=source_graph,
                )
                target_handoff = single_handoff
        except OperationCancelledError:
            return result(stop_requested() or RepairStop.CANCELLED)
        from oh_goon.core.product_identity import repository_id as identify_repository

        repository_handoff = (
            next(iter(target_handoff.values()))
            if isinstance(target_handoff, dict)
            else target_handoff
        )
        repository = (
            agent_repository_root
            / repository_handoff.source.repository_reference.removeprefix("local:")
        )
        if native_workspace is not None and repository.resolve(strict=True) != native_workspace:
            raise FleetPlanInvalid(
                "Captured repair repository differs from the explicit native workspace"
            )
        if identify_repository(repository) != repository_id:
            raise FleetPlanInvalid("repair capture differs from selected Fleet repository")
        steps = validate_agent_repair_plan(plan, single_handoff) if campaign is None else None
        original_lock = build_execution_lock(plan, external_artifacts=external_artifacts)
        if prior is None and not resume_review:
            verify_execution_lock(original_lock, lock)
        elif original_lock.external != lock.external:
            raise FleetPlanInvalid("Recovery changed the approved external inputs")
        maximum_runs = (
            budget.max_attempts if campaign is None else 4 * (budget.max_attempts - 1) + 2
        )
        if campaign is not None and campaign.implement_first:
            if milestones is not None or routes:
                raise FleetPlanInvalid(
                    "Implementation phases cannot select goal repair or provider switching"
                )
            maximum_runs = len(campaign.phases)
        if native_routes:
            maximum_runs = (
                len(native_routes) if resume_review else maximum_runs + len(native_routes) - 1
            )
            if maximum_runs > 160:
                raise FleetPlanInvalid("Native review alternatives exceed the campaign Run limit")
            if reuse is not None:
                assert (
                    campaign is not None and parent.intent is not None and native_agent is not None
                )
                failed_context = parent.phases[-1].context
                if (
                    (campaign.candidate_identity, campaign.scope_identity)
                    != (failed_context.candidate_identity, failed_context.scope_identity)
                    or parent.intent.original_execution_digest != lock.digest
                    or bool(
                        set(parent.intent.provider_routes).intersection(campaign.provider_routes)
                    )
                    or (
                        not parent.intent.provider_routes
                        and native_route_digest(native_agent) != reuse.switch.from_digest
                    )
                ):
                    raise FleetPlanInvalid(
                        "Review continuation requires the original verified source, scope, model and lock"
                    )
                if reuse.switch.not_before >= deadline_at and prior is None:
                    raise FleetPlanInvalid(
                        "The native review retry delay exceeds this fresh authorization window"
                    )
                campaign.original_digest = lock.digest
        if milestones is not None:
            assert campaign is not None
            objective = selected_inputs.get("goal")
            if not isinstance(objective, str) or not objective.strip():
                raise FleetPlanInvalid("Milestones require an explicit goal input")
            campaign.start_goal(
                freeze_goal(
                    plan,
                    campaign.handoffs,
                    policy=milestones,
                    objective=objective,
                    write_roots=campaign.write_roots,
                    repository=repository,
                )
            )
            maximum_runs += 1  # The initial measurement has no write or review pass.
        binding_for_phase = None
        if milestone is not None:
            implementation_plan = milestone.plan
            phase_id = milestone.phase_id
            if campaign is None or milestones is not None or automatic_recovery:
                raise FleetPlanInvalid(
                    "Implementation milestones require a selected review campaign"
                )
            phase = next((p for p in implementation_plan.phases if p.id == phase_id), None)
            if phase is None or not phase.scope or budget.timeout_seconds > phase.timeout_seconds:
                raise FleetPlanInvalid("Missing phase, scope or incompatible campaign deadline")
            if phase.verification_scope == "final" and not milestone.allow_final_qualification:
                raise FleetPlanInvalid("Final qualification requires explicit authorization")
            from oh_goon.runtime.plan_templates import PlanTemplateStore
            from oh_goon.runtime.template_discovery import template_package

            checks = phase.verification_checks
            if len(checks) == 1 and checks[0].kind == "plan":
                _, selected_plan = template_package(
                    PlanTemplateStore().root, checks[0].name, source_name="plan.yml", kind="Plan"
                )
                if (selected_plan / "plan.yml").resolve() != plan_path.resolve():
                    raise FleetPlanInvalid(
                        "The selected Plan differs from the declared milestone check"
                    )
            else:
                verification = set(campaign.phases["verification"])
                imports = tuple(
                    PlanTaskExecution(kind="goon", name=i.name)
                    for i in plan.imports
                    if i.phase == "verification"
                )
                if not verification or not checks or checks != imports:
                    raise FleetPlanInvalid(
                        "Milestone checks differ from the selected verification Goons"
                    )
            available = self._runs.accepted_milestones(
                implementation_plan,
                repository_id=repository_id,
                candidate=campaign.candidate_identity,
            )
            binding_for_phase = milestone_binding(
                implementation_plan,
                phase,
                {
                    key: item.terminal_decision.decision_id
                    for key, item in available.items()
                    if item.terminal_decision is not None
                },
            )
            previous_acceptance = available.get(phase.id)
            if (
                previous_acceptance
                and previous_acceptance.terminal_decision
                and previous_acceptance.terminal_decision.verified_execution_digest
                == original_lock.digest
            ):
                return self._runs.agent_campaign_result(previous_acceptance.campaign_id)
            campaign.verification_outputs = phase.verification_outputs
            campaign.milestone_context = {
                "objective": implementation_plan.objective,
                "verification": phase.verification,
                "scope": phase.scope,
                "acceptance": [task.acceptance for task in phase.tasks],
            }
        redaction_steps = plan.steps
        original_digest = lock.digest
        from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority

        def advance_phase(detail: FleetRunDetail) -> AgentRepairResult | None:
            nonlocal pending_switch
            assert campaign is not None
            if operator_cancelled():
                return result(RepairStop.CANCELLED)
            try:
                if automatic_recovery:
                    self._runs.require_supervision(repair_id)
                require_same_subject()
                if campaign.goal is not None:
                    require_goal_files(campaign.goal, repository)
                if campaign.provider_routes and detail.outcome.value == "ATTENTION_REQUIRED":
                    switch = provider_switch_for(
                        self._runs.campaign_journal(repair_id),
                        detail,
                        successor_run_id=new_fleet_run_id(),
                    )
                    if switch is not None:
                        if (stop := stop_requested()) is not None:
                            return result(stop)
                        commit_policy(None, next_phase=campaign.phase, provider_switch=switch)
                        campaign.select_successor(switch)
                        pending_switch = switch
                        return None
                decision = campaign.advance(detail)
                if campaign.goal is not None:
                    require_goal_files(campaign.goal, repository)
                require_same_subject()
            except CampaignSupervisionStopped:
                return result(RepairStop.SUPERVISION_DISABLED)
            except CampaignControlConflict:
                if operator_cancelled():
                    return result(RepairStop.CANCELLED)
                raise
            except OperationCancelledError:
                return result(stop_requested() or RepairStop.CANCELLED)
            except (OSError, FleetPlanInvalid, ValueError) as exc:
                return result(RepairStop.SOURCE_CHANGED, str(exc))
            if decision is not None:
                return result(decision, campaign.message)
            if automatic_recovery and (stop := stop_requested()) is not None:
                return result(stop)
            if (campaign.provider_routes or campaign.goal) and maximum_runs - len(
                attempts
            ) < minimum_phase_runs(campaign.phase, implement_first=campaign.implement_first):
                return result(RepairStop.ATTEMPTS_EXHAUSTED)
            try:
                commit_policy(None, next_phase=campaign.phase)
            except CampaignSupervisionStopped:
                return result(RepairStop.SUPERVISION_DISABLED)
            except CampaignControlConflict:
                if operator_cancelled():
                    return result(RepairStop.CANCELLED)
                raise
            return None

        with RepositoryWorkspaceAuthority.pin_repository_subject(
            repository
        ) as require_same_subject:
            binding = None
            if automatic_recovery:
                assert campaign is not None
                if reuse is not None:
                    assert parent.intent is not None
                    if parent_approval != recovery_digest(
                        campaign,
                        repository=repository,
                        lock=lock,
                        caller=caller_input_file,
                        priority=requested_priority,
                        repository_goon=repository_goon,
                        approved_routes=parent.intent.provider_routes,
                    ):
                        raise FleetPlanInvalid(
                            "Review continuation changed the original execution configuration"
                        )
                binding = recovery_digest(
                    campaign,
                    repository=repository,
                    lock=lock,
                    caller=caller_input_file,
                    priority=requested_priority,
                    repository_goon=repository_goon,
                )
            if prior is not None:
                assert campaign is not None and binding is not None
                if binding != approval:
                    raise FleetPlanInvalid(
                        "Recovery changed the approved repository or execution configuration"
                    )
                terminal = prior.terminal_decision
                if terminal is not None:
                    if (terminal.candidate_identity, terminal.scope_identity) != (
                        campaign.candidate_identity,
                        campaign.scope_identity,
                    ):
                        raise FleetPlanInvalid(
                            "Current source differs from the terminal campaign candidate"
                        )
                    require_same_subject()
                    return self._runs.agent_campaign_result(repair_id)
                campaign.restore(prior, tuple(attempts))
                require_same_subject()
                plan = campaign.plan
                if (stop := stop_requested()) is not None and stop is not RepairStop.NO_PROGRESS:
                    return result(stop)
                claimed = self._runs.claim_agent_campaign(
                    repair_id, expected_revision=prior.latest_revision, recovery_digest=binding
                )
                campaign_revision = claimed.latest_revision
                if stop is RepairStop.NO_PROGRESS:
                    return result(stop)
                if pending_decision:
                    if (finished := advance_phase(attempts[-1])) is not None:
                        return finished
                    plan, target_handoff = campaign.plan, campaign.handoffs
            else:
                if campaign is not None:
                    plan = campaign.plan
                if automatic_recovery:
                    require_same_subject()
                goal_summary = goal_sha = None
                provider_labels: tuple[str, ...] = ()
                if automatic_recovery:
                    from oh_goon.services.fleet_plan_recovery import supervised_preview

                    assert campaign is not None
                    goal_summary, goal_sha, provider_labels = supervised_preview(campaign)
                initial = AgentCampaignIntent(
                    campaign_id=repair_id,
                    repository_id=repository_id,
                    original_execution_digest=original_digest,
                    budget=budget,
                    maximum_runs=maximum_runs,
                    deadline_at=deadline_at,
                    milestone=binding_for_phase,
                    initial_phase=campaign.phase if campaign is not None else "repair",
                    review_reuse=reuse,
                    initial_step_ids=tuple(step.step_id for step in plan.steps),
                    goal_summary=goal_summary,
                    goal_sha256=goal_sha,
                    provider_labels=provider_labels,
                    goal=campaign.goal if campaign is not None else None,
                    provider_routes=campaign.provider_routes if campaign is not None else (),
                    candidate_identity=campaign.candidate_identity
                    if campaign is not None
                    else None,
                    scope_identity=campaign.scope_identity if campaign is not None else None,
                    write_roots=campaign.write_roots if campaign is not None else (),
                )
                retained_intent = (
                    self._runs.begin_agent_campaign(
                        initial, recovery_digest=binding, supervision_revision=supervision_revision
                    )
                    if binding is not None
                    else self._runs.begin_agent_campaign(initial)
                )
                campaign_revision = retained_intent.latest_revision
            limits = FleetPlanRunLimits(
                deadline_at=deadline_at,
                step_timeout_seconds=budget.step_timeout_seconds,
                verification_reserve_seconds=budget.verification_reserve_seconds,
                settlement_reserve_seconds=budget.settlement_reserve_seconds,
            )
            if reuse is not None and not attempts:
                pending_switch = reuse.switch
            validated_control: int | None = None
            while len(attempts) < maximum_runs:
                ordinal = len(attempts) + 1
                if (stop := stop_requested()) is not None:
                    return result(stop)
                if automatic_recovery:
                    assert campaign is not None and binding is not None
                    try:
                        while True:
                            receipt = latest_control()
                            if receipt and receipt.action == "cancel":
                                return result(RepairStop.CANCELLED)
                            self._runs.require_supervision(repair_id)
                            delay = (
                                (pending_switch.not_before - utc_now()).total_seconds()
                                if pending_switch
                                else 0
                            )
                            if (not receipt or receipt.action != "pause") and delay <= 0:
                                break
                            if (stop := stop_requested()) is not None:
                                return result(stop)
                            time.sleep(min(delay, 0.1) if delay > 0 else 0.1)
                        resumed = receipt is not None and receipt.revision != validated_control
                        if pending_switch is not None or resumed:
                            require_same_subject()
                            campaign.revalidate_successor()
                            target_handoff = campaign.handoffs
                        if resumed:
                            assert receipt is not None
                            current_lock = load_execution_lock(
                                lock_path or (plan_path.parent / LOCK_FILE_NAME)
                            )
                            if binding != recovery_digest(
                                campaign,
                                repository=repository,
                                lock=current_lock,
                                caller=caller_input_file,
                                priority=requested_priority,
                                repository_goon=repository_goon,
                            ):
                                raise FleetPlanInvalid(
                                    "Resume changed the original campaign authority"
                                )
                            validated_control = receipt.revision
                    except CampaignSupervisionStopped:
                        return result(RepairStop.SUPERVISION_DISABLED)
                    except (KeyboardInterrupt, OperationCancelledError):
                        return result(stop_requested() or RepairStop.CANCELLED)
                    except (OSError, FleetPlanInvalid, ValueError) as exc:
                        return result(RepairStop.SOURCE_CHANGED, str(exc))
                try:
                    require_same_subject()
                except (OSError, FleetPlanInvalid) as exc:
                    return result(RepairStop.SOURCE_CHANGED, str(exc))
                # Recheck after pauses and recapture, before authorizing a child Run.
                if not limits.available_step_seconds(
                    campaign.phase if campaign else None,
                    now=utc_now(),
                    monotonic_remaining=deadline - time.monotonic(),
                ):
                    return result(
                        RepairStop.TIMED_OUT,
                        "Campaign deadline would consume verification/settlement reserve",
                    )
                repair_context = AgentRepairContext.model_validate(
                    {
                        "repair_id": repair_id,
                        "campaign_revision": campaign_revision,
                        "control_revision": validated_control,
                        "attempt": ordinal,
                        "max_attempts": maximum_runs,
                        "diagnosis": campaign.diagnosis
                        if campaign and campaign.phase == "repair"
                        else None,
                        **(
                            {
                                "phase": campaign.phase,
                                "review_pass": campaign.review_pass,
                                "original_execution_digest": campaign.original_digest,
                                "candidate_identity": campaign.candidate_identity,
                                "scope_identity": campaign.scope_identity,
                                "write_roots": campaign.write_roots,
                            }
                            if campaign is not None
                            else {}
                        ),
                        "limits": limits,
                        "previous_run_id": attempts[-1].run.fleet_run_id if attempts else None,
                    }
                )
                try:
                    if caller_input_file is not None:
                        require_caller_file_fresh(caller_input_file)
                    if campaign is not None:
                        if campaign.goal is not None:
                            require_goal_files(campaign.goal, repository)
                        plan = campaign.bind_admission(repair_context)
                        # The phase projects one shared bounded context for all its Agents.
                        if routes and isinstance(plan.steps[0], ResolvedAgentStep):
                            require_failover_credentials(
                                routes, context=plan.steps[0].review_context
                            )
                    target = self._agent_target(
                        plan,
                        target_handoff,
                        source_sha,
                        repository_id,
                        repair=repair_context,
                        caller_input_file=caller_input_file,
                        repository_goon=repository_goon,
                        lock_artifacts=lock.external,
                        source=reviewed_source,
                    )
                except (OSError, FleetPlanInvalid) as exc:
                    return result(RepairStop.EXECUTION_UNRESOLVED, str(exc))
                try:
                    require_same_subject()
                except (OSError, FleetPlanInvalid) as exc:
                    return discard_unadmitted_source(target, RepairStop.SOURCE_CHANGED, str(exc))
                try:
                    instances = self._runs.repository_instance_ids_for_prepared_plan(
                        target, repository_ids={repository_id}
                    )
                except Exception as exc:
                    return discard_unadmitted_source(
                        target, RepairStop.EXECUTION_UNRESOLVED, str(exc)
                    )
                try:
                    require_same_subject()
                    if campaign is not None and campaign.goal is not None:
                        require_goal_files(campaign.goal, repository)
                except (OSError, FleetPlanInvalid) as exc:
                    return discard_unadmitted_source(target, RepairStop.SOURCE_CHANGED, str(exc))
                if (stop := stop_requested()) is not None:
                    return discard_unadmitted_source(target, stop)
                selected_run_id = (
                    pending_switch.successor_run_id
                    if pending_switch is not None
                    else repair_id
                    if ordinal == 1
                    else new_fleet_run_id()
                )
                current_selection = AgentCampaignUnstartedSelection(
                    selected_run_id=selected_run_id,
                    phase_ordinal=ordinal,
                    phase=campaign.phase if campaign is not None else "repair",
                    selected_step_ids=tuple(step.step_id for step in target.plan.steps),
                )
                try:
                    started = self._runs.start_prepared_plan(
                        target,
                        repository_ids={repository_id},
                        fleet_run_id=selected_run_id,
                        expected_repository_instance_ids=(
                            expected_repository_instance_ids
                            if ordinal == 1 and expected_repository_instance_ids is not None
                            else instances
                        ),
                        requested_priority=requested_priority,
                        source=FleetRunSource.SHARED_RUN
                        if reviewed_source is not None
                        else (FleetRunSource.CICD if repository_goon else FleetRunSource.MANUAL),
                    )
                    if not isinstance(started.target, FleetPlanTarget):
                        raise StateConflict("Admission response is not its selected Plan target")
                    target = with_retained_project_deliveries(target, started.target)
                    if started.fleet_run_id != selected_run_id or started.target.model_dump(
                        mode="json", exclude_computed_fields=True
                    ) != target.model_dump(mode="json", exclude_computed_fields=True):
                        raise StateConflict(
                            "Admission response differs from its exact selected Run/target"
                        )
                except Exception as exc:
                    # Missing observation is not proof of absent admission. The
                    # original Journal's atomic phase linkage owns that fact.
                    retained = self._runs.campaign_journal(repair_id)
                    linked = next(
                        (
                            phase
                            for phase in retained.phases
                            if phase.fleet_run_id == selected_run_id
                        ),
                        None,
                    )
                    if linked is None:
                        if automatic_recovery:
                            try:
                                self._runs.require_supervision(repair_id)
                            except CampaignSupervisionStopped:
                                return discard_unadmitted_source(
                                    target, RepairStop.SUPERVISION_DISABLED
                                )
                        if (
                            automatic_recovery
                            and isinstance(exc, (CampaignControlConflict, RuntimeSafetyStale))
                            and retained.controls
                            and retained.controls[-1].revision != validated_control
                        ):
                            # The writer rejected this selection before admission. Rebuild
                            # under the new control revision without charging another Run.
                            cleanup = release_unadmitted(target)
                            if cleanup:
                                return result(RepairStop.EXECUTION_UNRESOLVED, cleanup)
                            current_selection = None
                            continue
                        return discard_unadmitted_source(
                            target, RepairStop.EXECUTION_UNRESOLVED, str(exc)
                        )
                    campaign_revision = retained.latest_revision
                    current_selection = None
                    if (
                        linked.context != repair_context
                        or linked.execution_digest != target.execution_digest
                    ):
                        return result(
                            RepairStop.EXECUTION_UNRESOLVED,
                            "Admission linkage conflicts with the exact selected target",
                        )
                    try:
                        # Exact canonical linkage is sufficient to cancel the
                        # selected child even when its response/readback was lost.
                        try:
                            self._runs.cancel(selected_run_id)
                        except InvalidRunTransition:
                            pass
                        observed = self._runs.wait_for_terminal(selected_run_id)
                        if not isinstance(observed.run.target, FleetPlanTarget):
                            raise StateConflict(
                                "Admitted Run readback is not its selected Plan target"
                            )
                        target = with_retained_project_deliveries(target, observed.run.target)
                        if (
                            observed.run.fleet_run_id != selected_run_id
                            or observed.run.target.model_dump(
                                mode="json", exclude_computed_fields=True
                            )
                            != target.model_dump(mode="json", exclude_computed_fields=True)
                        ):
                            raise StateConflict(
                                "Admitted Run readback conflicts with its selected target"
                            )
                        attempts.append(observed)
                    except Exception as cleanup_error:
                        return result(
                            RepairStop.EXECUTION_UNRESOLVED,
                            f"{exc}; native cleanup/readback also failed: {cleanup_error}",
                        )
                    return result(RepairStop.EXECUTION_UNRESOLVED, str(exc))
                current_selection = None
                pending_switch = None
                campaign_revision = self._runs.campaign_journal(repair_id).latest_revision

                def cancel_current(started: FleetRunState = started) -> None:
                    try:
                        self._runs.cancel(started.fleet_run_id)
                    except InvalidRunTransition:
                        if not self._runs.get(started.fleet_run_id).run.status.terminal:
                            raise

                forced_stop: RepairStop | None = None
                try:
                    while True:
                        if forced_stop is None:
                            forced_stop = stop_requested() or (
                                RepairStop.CANCELLED if operator_cancelled() else None
                            )
                            if forced_stop is not None:
                                cancel_current()
                        try:
                            detail = self._runs.wait_for_terminal(started.fleet_run_id, timeout=0.1)
                            if (
                                detail.run.fleet_run_id != started.fleet_run_id
                                or not isinstance(detail.run.target, FleetPlanTarget)
                                or detail.run.target.model_dump(
                                    mode="json", exclude_computed_fields=True
                                )
                                != target.model_dump(mode="json", exclude_computed_fields=True)
                            ):
                                raise StateConflict(
                                    "repair result does not match its admitted Run/source"
                                )
                            break
                        except TimeoutError:
                            continue
                except KeyboardInterrupt:
                    cancel_current()
                    detail = self._runs.wait_for_terminal(started.fleet_run_id)
                    forced_stop = RepairStop.CANCELLED
                except Exception as exc:
                    # Never turn missing worker/terminal evidence into another repair.
                    # Keep the admitted ID even if durable readback itself is unavailable.
                    try:
                        observed = self._runs.get(started.fleet_run_id)
                        if not observed.run.status.terminal:
                            cancel_current()
                            observed = self._runs.wait_for_terminal(started.fleet_run_id)
                        attempts.append(observed)
                    except Exception as cleanup_error:
                        return result(
                            RepairStop.EXECUTION_UNRESOLVED,
                            f"{exc}; native cleanup/readback also failed: {cleanup_error}",
                        )
                    return result(RepairStop.EXECUTION_UNRESOLVED, str(exc))
                attempts.append(detail)
                if forced_stop is not None:
                    return result(forced_stop)
                if campaign is not None:
                    if (finished := advance_phase(detail)) is not None:
                        return finished
                    plan, target_handoff = campaign.plan, campaign.handoffs
                    continue
                assert steps is not None
                repair_decision = repair_attempt_decision(detail, steps)
                if isinstance(repair_decision, PassedRepairTest):
                    passed_test_step_id = repair_decision.step_id
                    return result(RepairStop.TEST_PASSED)
                if repair_decision is not None:
                    return result(repair_decision)
                if ordinal == budget.max_attempts:
                    return result(RepairStop.ATTEMPTS_EXHAUSTED)
                try:
                    require_same_subject()

                    def capture_cancelled() -> bool:
                        require_same_subject()
                        return stop_requested() is not None

                    single_handoff = self._resolver.recapture_agent_step_handoff(
                        plan_path,
                        previous_handoff=single_handoff,
                        expected_previous_handoff_identity=single_handoff.handoff_identity,
                        inputs=selected_inputs,
                        repository_root=agent_repository_root,
                        skill_root=agent_skill_root,
                        allowed_acceptance=accepted,
                        cancel_requested=capture_cancelled,
                        locked_skills=lock.skill_sources,
                        source_graph=source_graph,
                        locked_sources=plan.execution_sources,
                    )
                    require_same_subject()
                except OperationCancelledError:
                    return result(stop_requested() or RepairStop.CANCELLED)
                except (OSError, FleetPlanInvalid) as exc:
                    return result(RepairStop.SOURCE_CHANGED, str(exc))
                # All non-source semantics stay frozen. Rebuild only the Agent's source
                # binding through its original resolver and the canonical Plan constructor.
                from oh_goon.services.fleet_plan_step_resolution import (
                    resolve_delivered_agent_step,
                )

                rebound = resolve_delivered_agent_step(single_handoff).model_copy(
                    update={
                        "step_id": steps.agent.step_id,
                        "source_step_id": single_handoff.step_id,
                        "feedback_reference": steps.agent.feedback_reference,
                        "when": steps.agent.when,
                    }
                )
                plan = ResolvedFleetPlan.create(
                    name=plan.name,
                    description=plan.description,
                    execution=plan.execution,
                    steps=(steps.test, rebound, steps.apply, steps.retest),
                    requirements=plan.requirements,
                    skill_sources=plan.skill_sources,
                    execution_sources=plan.execution_sources,
                    imports=plan.imports,
                    step_sources=plan.step_sources,
                )
                steps = validate_agent_repair_plan(plan, single_handoff)
                target_handoff = single_handoff
                commit_policy(None, next_phase="repair")
        raise AssertionError("validated repair budget did not select a terminal decision")

    def run_reviewed(
        self,
        plan_path: Path,
        *,
        expected_execution_digest: str,
        repository_ids: set[str] | None = None,
        fleet_run_id: str | None = None,
        requested_priority: SchedulingPriority = SchedulingPriority.NORMAL,
        inputs: dict[str, PlanInputValue] | None = None,
        source: FleetPlanSource | None = None,
        expected_plan_id: str | None = None,
        expected_repository_instance_ids: dict[str, str] | None = None,
        root_expected_name: str | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        source_graph: FleetPlanSourceGraph | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
    ) -> FleetRunState:
        # Reviewed direct calls also cross the existing ingress before any
        # resolution/digest work. Do not grant authority from the review hash.
        self.require_plan_ingress_preparation(fleet_run_id)
        target = self.prepare_reviewed_execution_target(
            plan_path,
            expected_execution_digest=expected_execution_digest,
            inputs=inputs,
            source=source,
            expected_plan_id=expected_plan_id,
            root_expected_name=root_expected_name,
            external_artifacts=external_artifacts,
            source_graph=source_graph,
            reviewed_repository_source=reviewed_repository_source,
        )
        return self._runs.start_prepared_plan(
            target,
            repository_ids=repository_ids,
            all_repositories=False,
            fleet_run_id=fleet_run_id,
            requested_priority=requested_priority,
            expected_repository_instance_ids=expected_repository_instance_ids,
            source=FleetRunSource.SHARED_RUN
            if isinstance(target.source, SharedPlanSource)
            else FleetRunSource.MANUAL,
        )

    def repository_instance_ids_for_target(
        self,
        target: FleetPlanTarget,
        *,
        repository_ids: set[str],
        expected_repository_instance_ids: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Snapshot current repository instances for one prepared Fleet Plan target."""
        if expected_repository_instance_ids is not None:
            return self._runs.repository_instance_ids_for_prepared_plan(
                target,
                repository_ids=repository_ids,
                expected_repository_instance_ids=expected_repository_instance_ids,
            )
        return self._runs.repository_instance_ids_for_prepared_plan(
            target, repository_ids=repository_ids
        )

    def project_source_transport_for_target(
        self,
        target: FleetPlanTarget,
        *,
        repository_ids: set[str],
        expected_repository_instance_ids: dict[str, str] | None = None,
    ) -> AbstractContextManager[tuple[FleetPlanTarget, dict[str, str]]]:
        """Retain already-resolved Schedule source through the original Fleet owner."""
        return self._runs.project_source_transport_for_prepared_plan(
            target,
            repository_ids=repository_ids,
            expected_repository_instance_ids=expected_repository_instance_ids,
        )

    def schedule_retained_review(
        self,
        fleet_run_id: str,
        *,
        schedule_id: str,
        interval_minutes: int,
        name: str | None = None,
    ) -> ScheduleDefinition:
        """Schedule fresh executions of one successful, repository-bound native review."""
        from oh_goon.core.capability_registry import resolve_bound_capability_intent
        from oh_goon.core.file_digest import sha256_file_with_size
        from oh_goon.core.models.agent_source import MAX_PREWORK_PACKET_BYTES
        from oh_goon.core.models.fleet_plan import ResolvedNativeAgentWorkload
        from oh_goon.core.models.fleet_plan_evidence import CompletedPlanStepExecution
        from oh_goon.core.models.operation import FleetPlanOperationEvidence
        from oh_goon.core.vocabulary import FleetRunOutcome
        from oh_goon.integrations.agent_native_execution import verify_native_agent_executable
        from oh_goon.integrations.fleet_plan_preview import (
            require_repository_plan_admission_current,
        )

        content_store = self._content_store
        if not self._standard_local_fleet or content_store is None:
            raise FleetPlanInvalid("Retained review schedules require ordinary local execution")
        review = self._runs.get(fleet_run_id)
        target = review.run.target
        if (
            review.outcome is not FleetRunOutcome.SUCCESS
            or not isinstance(target, FleetPlanTarget)
            or len(review.run.targets) != 1
            or len(review.repository_admissions) != 1
            or len(review.operations) != 1
            or len(target.plan.steps) != 1
            or len(target.agent_deliveries) != 1
            or target.agent_repair is not None
            or target.agent_continuation is not None
            or target.candidate_workspace is not None
            or target.caller_input_file is not None
        ):
            raise FleetPlanInvalid(
                "Retained review schedules require one successful standalone repository Agent Run"
            )

        (step,) = target.plan.steps
        if (
            not isinstance(step, ResolvedAgentStep)
            or not isinstance(step.workload, ResolvedNativeAgentWorkload)
            or step.workload.role != "review"
            or step.review_context is not None
            or step.retry.max_attempts != 1
        ):
            raise FleetPlanInvalid(
                "Retained review schedules require one independent native review"
            )
        native = step.workload.native_agent
        if (
            native.agent != "pi"
            or native.session is None
            or native.session.mode != "ephemeral"
            or native.interactive
            or native.profile.backend != "bubblewrap"
        ):
            raise FleetPlanInvalid("Retained review schedules require headless ephemeral Pi")

        (repository,) = review.run.targets
        (admission,) = review.repository_admissions
        (operation,) = review.operations
        evidence = operation.evidence
        if (
            operation.repository != repository
            or admission.repository_id != repository.repository_id
            or not isinstance(evidence, FleetPlanOperationEvidence)
            or len(evidence.plan.steps) != 1
            or not isinstance(evidence.plan.steps[0], CompletedPlanStepExecution)
            or evidence.plan.steps[0].step_id != step.step_id
        ):
            raise FleetPlanInvalid(
                "Retained review is missing its original completed Step evidence"
            )

        source = admission.source_authority
        target = target.model_copy(
            update={
                "reviewed_repository_source": source,
                "retained_review_run_id": review.run.fleet_run_id,
            }
        )
        capability = resolve_bound_capability_intent(review.run.capability, target).definition
        if not capability.schedule_supported or not capability.fleet_supported:
            raise FleetPlanInvalid("Retained review capability does not support scheduling")
        instances = {repository.repository_id: source.subject_instance_id}
        request = _schedule_request(
            target,
            repository_ids={repository.repository_id},
            repository_instance_ids=instances,
            name=name,
            interval_minutes=interval_minutes,
        )
        (delivery,) = target.agent_deliveries
        content_store.preflight_reference_metadata(
            delivery.reference_id,
            owner_repository_id=repository.repository_id,
            expected_kind="file",
        )
        self.repository_instance_ids_for_target(
            target,
            repository_ids={repository.repository_id},
            expected_repository_instance_ids=instances,
        )
        require_repository_plan_admission_current(repository, target.plan, admission)
        verify_native_agent_executable(native)
        if self._prepare_native_agent(native, repository.path, read_only_workspace=True) != native:
            raise FleetPlanInvalid("Retained review differs from the selected native runtime")

        with content_store.acquire_lease(
            delivery.reference_id,
            owner_repository_id=repository.repository_id,
            expected_kind="file",
        ):
            retained = content_store.get(
                delivery.reference_id,
                owner_repository_id=repository.repository_id,
                expected_kind="file",
            )
            if retained.identity.byte_count > MAX_PREWORK_PACKET_BYTES:
                raise FleetPlanInvalid("Retained Agent delivery exceeds its original packet budget")
            digest, size = sha256_file_with_size(retained.path)
            if digest != delivery.delivery_sha256 or size != retained.identity.byte_count:
                raise FleetPlanInvalid("Retained Agent delivery changed before Schedule creation")
            return self._schedules.create_prepared(schedule_id, request)

    def _prepare_scheduled_target(
        self,
        plan_path: Path,
        *,
        extensions_path: Path | None,
        inputs: dict[str, PlanInputValue] | None,
        caller_input_file: CallerInputFileIdentity | None,
        caller_input_origins: Mapping[str, PlanCallerOrigin] | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        lock_path: Path | None = None,
        repository_goon: bool = False,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
    ) -> FleetPlanTarget:
        """Freeze caller-selected values once; future occurrences own no caller file.

        The existing resolver validates values. The only observed file is the
        same CLI-selected source, proven fresh before/after target construction.
        """
        if caller_input_file is not None:
            require_caller_file_fresh(caller_input_file)
        target = self.prepare_execution_target(
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            caller_input_file=caller_input_file,
            caller_input_origins=caller_input_origins,
            external_artifacts=external_artifacts,
            lock_path=lock_path,
            repository_goon=repository_goon,
            source_graph=source_graph,
            repository=repository,
        )
        if reviewed_repository_source is not None:
            target = target.model_copy(
                update={"reviewed_repository_source": reviewed_repository_source}
            )
        if caller_input_file is None:
            return target
        # A scheduled occurrence must not require the creator's filesystem.
        # Reconstruct/validate the immutable target without a live-file pointer.
        frozen = ScheduledCallerFileReceipt(
            relative_path=caller_input_file.relative_path,
            sha256=caller_input_file.sha256,
            execution_digest=target.identity.digest,
        )
        sealed = FleetPlanTarget.model_validate(
            {
                **target.model_dump(exclude={"plan", "caller_input_file", "scheduled_caller_file"}),
                "plan": target.plan,
                "scheduled_caller_file": frozen.model_dump(),
            }
        )
        require_caller_file_fresh(caller_input_file)
        return sealed

    def schedule(
        self,
        plan_path: Path,
        *,
        schedule_id: str,
        extensions_path: Path | None = None,
        repository_ids: set[str],
        name: str | None = None,
        interval_minutes: int,
        inputs: dict[str, PlanInputValue] | None = None,
        caller_input_file: CallerInputFileIdentity | None = None,
        caller_input_origins: Mapping[str, PlanCallerOrigin] | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        lock_path: Path | None = None,
        repository_goon: bool = False,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
        expected_repository_instance_ids: dict[str, str] | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
    ) -> ScheduleDefinition:
        """Resolve once, then persist one Schedule target set for the exact Plan."""
        if repository is not None:
            from oh_goon.core.product_identity import repository_id as identify_context_repository

            if repository_ids != {identify_context_repository(repository)}:
                raise FleetPlanInvalid("Resolution repository differs from selected Schedule scope")
        target = self._prepare_scheduled_target(
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            caller_input_file=caller_input_file,
            caller_input_origins=caller_input_origins,
            external_artifacts=external_artifacts,
            lock_path=lock_path,
            repository_goon=repository_goon,
            source_graph=source_graph,
            repository=repository,
            reviewed_repository_source=reviewed_repository_source,
        )
        package_sources = any(getattr(step, "project_source", None) for step in target.plan.steps)
        if package_sources:
            try:
                current = self._schedules.definition(schedule_id)
            except ScheduleNotFound:
                current = None
            if current is not None and current.repository_ids == tuple(sorted(repository_ids)):
                target = with_retained_project_deliveries(target, current.target)
        transport = (
            self.project_source_transport_for_target(
                target,
                repository_ids=repository_ids,
                expected_repository_instance_ids=expected_repository_instance_ids,
            )
            if package_sources
            else nullcontext(
                (
                    target,
                    self.repository_instance_ids_for_target(
                        target,
                        repository_ids=repository_ids,
                        expected_repository_instance_ids=expected_repository_instance_ids,
                    ),
                )
            )
        )
        with transport as (target, repository_instance_ids):
            return self._schedules.create_prepared(
                schedule_id,
                _schedule_request(
                    target,
                    repository_ids=repository_ids,
                    repository_instance_ids=repository_instance_ids,
                    name=name,
                    interval_minutes=interval_minutes,
                ),
            )

    def reschedule(
        self,
        plan_path: Path,
        *,
        schedule_id: str,
        extensions_path: Path | None = None,
        repository_ids: set[str],
        name: str | None = None,
        interval_minutes: int,
        inputs: dict[str, PlanInputValue] | None = None,
        caller_input_file: CallerInputFileIdentity | None = None,
        caller_input_origins: Mapping[str, PlanCallerOrigin] | None = None,
        external_artifacts: tuple[tuple[str, bytes], ...] = (),
        lock_path: Path | None = None,
        repository_goon: bool = False,
        source_graph: FleetPlanSourceGraph | None = None,
        repository: Path | None = None,
        expected_repository_instance_ids: dict[str, str] | None = None,
        reviewed_repository_source: RepositorySourceAuthority | None = None,
    ) -> ScheduleDefinition:
        """CAS an existing Schedule target set onto a newly resolved immutable Plan."""
        current = self._schedules.definition(schedule_id)
        if repository is not None:
            from oh_goon.core.product_identity import repository_id as identify_context_repository

            if repository_ids != {identify_context_repository(repository)}:
                raise FleetPlanInvalid("Resolution repository differs from selected Schedule scope")
        target = self._prepare_scheduled_target(
            plan_path,
            extensions_path=extensions_path,
            inputs=inputs,
            caller_input_file=caller_input_file,
            caller_input_origins=caller_input_origins,
            external_artifacts=external_artifacts,
            lock_path=lock_path,
            repository_goon=repository_goon,
            source_graph=source_graph,
            repository=repository,
            reviewed_repository_source=reviewed_repository_source,
        )
        package_sources = any(getattr(step, "project_source", None) for step in target.plan.steps)
        if package_sources and current.repository_ids == tuple(sorted(repository_ids)):
            target = with_retained_project_deliveries(target, current.target)
        transport = (
            self.project_source_transport_for_target(
                target,
                repository_ids=repository_ids,
                expected_repository_instance_ids=expected_repository_instance_ids,
            )
            if package_sources
            else nullcontext(
                (
                    target,
                    self.repository_instance_ids_for_target(
                        target,
                        repository_ids=repository_ids,
                        expected_repository_instance_ids=expected_repository_instance_ids,
                    ),
                )
            )
        )
        with transport as (target, repository_instance_ids):
            desired = _schedule_request(
                target,
                repository_ids=repository_ids,
                repository_instance_ids=repository_instance_ids,
                name=name,
                interval_minutes=interval_minutes,
            )
            if _definition_matches(current, desired):
                return current
            return self._schedules.replace_prepared(
                schedule_id,
                ScheduleReplace(
                    generation_id=current.generation_id,
                    record_version=current.record_version,
                    **desired.model_dump(),
                ),
            )


def _selected_source_graph(
    resolver: FleetPlanResolver,
    plan_path: Path,
    *,
    source_graph: FleetPlanSourceGraph | None,
    root_expected_name: str | None = None,
) -> FleetPlanSourceGraph:
    if source_graph is None:
        return resolver.analyze_source(plan_path, root_expected_name=root_expected_name)
    if source_graph.root.path != navigation_path(plan_path):
        raise FleetPlanInvalid("Captured source graph belongs to a different selected source")
    if root_expected_name is not None and source_graph.root.compiled.name != root_expected_name:
        raise FleetPlanInvalid("Captured source graph differs from the selected root identity")
    return source_graph


def generate_execution_lock(
    resolver: FleetPlanResolver,
    plan_path: Path,
    *,
    extensions_path: Path | None,
    inputs: dict[str, PlanInputValue] | None,
    output: Path | None,
    external_artifacts: tuple[tuple[str, bytes], ...] = (),
    caller_input_file: CallerInputFileIdentity | None = None,
    source_graph: FleetPlanSourceGraph | None = None,
    repository: Path | None = None,
) -> ExecutionLock:
    if caller_input_file is not None:
        require_caller_file_fresh(caller_input_file)
    graph = _selected_source_graph(resolver, plan_path, source_graph=source_graph)
    plan = resolver.resolve_source_graph(
        graph, extensions_path=extensions_path, inputs=inputs, repository=repository
    )
    lock = build_execution_lock(plan, external_artifacts=external_artifacts)
    destination = output or (plan_path.parent / LOCK_FILE_NAME)
    if caller_input_file is not None:
        require_caller_file_fresh(caller_input_file)
    try:
        write_execution_lock(destination, lock)
    except OSError as exc:
        raise FleetPlanInvalid(f"Cannot write execution lock {destination}: {exc}") from exc
    return lock


def _resolve_locked_execution(
    resolver: FleetPlanResolver,
    plan_path: Path,
    *,
    extensions_path: Path | None,
    inputs: dict[str, PlanInputValue] | None,
    root_expected_name: str | None = None,
    lock_path: Path | None = None,
    external_artifacts: tuple[tuple[str, bytes], ...] = (),
    source_graph: FleetPlanSourceGraph | None = None,
    repository: Path | None = None,
) -> tuple[ResolvedFleetPlan, str, ExecutionLock]:
    graph = _selected_source_graph(
        resolver, plan_path, source_graph=source_graph, root_expected_name=root_expected_name
    )
    plan = resolver.resolve_source_graph(
        graph, extensions_path=extensions_path, inputs=inputs, repository=repository
    )
    actual = load_execution_lock(lock_path or (plan_path.parent / LOCK_FILE_NAME))
    expected = build_execution_lock(plan, external_artifacts=external_artifacts)
    verify_execution_lock(expected, actual)
    if graph.root.source_sha256 is None:
        raise FleetPlanInvalid("Fleet plan source fingerprint is unavailable")
    return plan, graph.root.source_sha256, actual


def prepare_reviewed_execution_target(
    resolver: FleetPlanResolver,
    plan_path: Path,
    *,
    expected_execution_digest: str,
    extensions_path: Path | None = None,
    inputs: dict[str, PlanInputValue] | None = None,
    source: FleetPlanSource | None = None,
    expected_plan_id: str | None = None,
    root_expected_name: str | None = None,
    external_artifacts: tuple[tuple[str, bytes], ...] = (),
    source_graph: FleetPlanSourceGraph | None = None,
    reviewed_repository_source: RepositorySourceAuthority | None = None,
) -> FleetPlanTarget:
    graph = _selected_source_graph(
        resolver, plan_path, source_graph=source_graph, root_expected_name=root_expected_name
    )
    plan = resolver.resolve_source_graph(graph, extensions_path=extensions_path, inputs=inputs)
    lock = build_execution_lock(plan, external_artifacts=external_artifacts)
    if lock.digest != expected_execution_digest:
        raise FleetPlanInvalid(
            "Fleet plan execution identity changed after preview; preview the exact plan again before execution"
        )
    if graph.root.source_sha256 is None:
        raise FleetPlanInvalid("Fleet plan source fingerprint is unavailable")
    source_sha256 = graph.root.source_sha256
    if source is not None and source.sha256 != source_sha256:
        raise FleetPlanInvalid(
            "Fleet plan source identity does not match the exact bytes resolved for execution"
        )
    _require_expected_plan_identity(plan, expected_plan_id)
    return FleetPlanTarget(
        kind="fleet_plan",
        plan=plan,
        source=source or PlanFileSource(sha256=source_sha256),
        identity=ExecutionIdentity(digest=lock.digest),
        lock_artifacts=lock.external,
        reviewed_repository_source=reviewed_repository_source,
    )


def prepare_execution_target(
    resolver: FleetPlanResolver,
    plan_path: Path,
    *,
    extensions_path: Path | None = None,
    inputs: dict[str, PlanInputValue] | None = None,
    source: FleetPlanSource | None = None,
    expected_plan_id: str | None = None,
    root_expected_name: str | None = None,
    lock_path: Path | None = None,
    caller_input_file: CallerInputFileIdentity | None = None,
    caller_input_origins: Mapping[str, PlanCallerOrigin] | None = None,
    external_artifacts: tuple[tuple[str, bytes], ...] = (),
    repository_goon: bool = False,
    source_graph: FleetPlanSourceGraph | None = None,
    repository: Path | None = None,
) -> FleetPlanTarget:
    """Resolve and verify one locked source into the only admissible Plan target shape."""
    if repository_goon and (
        plan_path.name != "goon.yml"
        or (source is not None and not isinstance(source, TeamGoonSource))
    ):
        raise FleetPlanInvalid("Repository Goon source requires its exact root goon.yml authority")
    if caller_input_file is not None:
        require_caller_file_fresh(caller_input_file)
    plan, source_sha256, verified_lock = _resolve_locked_execution(
        resolver,
        plan_path,
        extensions_path=extensions_path,
        inputs=inputs,
        root_expected_name=root_expected_name,
        lock_path=lock_path,
        external_artifacts=external_artifacts,
        source_graph=source_graph,
        repository=repository,
    )
    if source is not None and source.sha256 != source_sha256:
        raise FleetPlanInvalid(
            "Fleet plan source identity does not match the exact bytes resolved for execution"
        )
    _require_expected_plan_identity(plan, expected_plan_id)
    if plan.configuration is not None and (caller_input_origins or caller_input_file is not None):
        plan = plan.model_copy(
            update={
                "configuration": plan.configuration.with_caller_origins(
                    caller_input_origins or {},
                    caller_file_sha256=caller_input_file.sha256 if caller_input_file else None,
                )
            }
        )
    if caller_input_file is not None:
        require_caller_file_fresh(caller_input_file)
    return FleetPlanTarget(
        kind="fleet_plan",
        plan=plan,
        source=source
        or (TeamGoonSource if repository_goon else PlanFileSource)(sha256=source_sha256),
        identity=ExecutionIdentity(digest=verified_lock.digest),
        lock_artifacts=verified_lock.external,
        caller_input_file=caller_input_file,
    )


def _require_expected_plan_identity(plan: ResolvedFleetPlan, expected_plan_id: str | None) -> None:
    if expected_plan_id is not None and plan.plan_id != expected_plan_id:
        raise FleetPlanInvalid(
            "Fleet plan changed after preview; preview the exact plan again before execution"
        )


def _resolve_plan_source(
    resolver: FleetPlanResolver,
    plan_path: Path,
    *,
    extensions_path: Path | None,
    inputs: dict[str, PlanInputValue] | None,
    source: FleetPlanSource | None = None,
) -> tuple[ResolvedFleetPlan, FleetPlanSource]:
    plan, source_sha256 = resolver.resolve_with_source(
        plan_path, extensions_path=extensions_path, inputs=inputs
    )
    if source is not None and source.sha256 != source_sha256:
        raise FleetPlanInvalid(
            "Fleet plan source identity does not match the exact bytes resolved for execution"
        )
    return plan, source or PlanFileSource(sha256=source_sha256)


def _schedule_request(
    target: FleetPlanTarget,
    *,
    repository_ids: set[str],
    repository_instance_ids: dict[str, str],
    name: str | None,
    interval_minutes: int,
) -> ScheduleCreate:
    return ScheduleCreate(
        name=name or target.plan.name,
        repository_ids=tuple(sorted(repository_ids)),
        repository_instance_ids=repository_instance_ids,
        target=target,
        interval_minutes=interval_minutes,
    )


def _definition_matches(definition: ScheduleDefinition, desired: ScheduleCreate) -> bool:
    return (
        ScheduleCreate(
            name=definition.name,
            repository_ids=definition.repository_ids,
            repository_instance_ids=definition.repository_instance_ids,
            target=definition.target,
            interval_minutes=definition.interval_minutes,
            state=definition.state,
        )
        == desired
    )
