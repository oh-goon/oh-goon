from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from oh_goon.core.execution_lock_identity import (
    build_execution_lock,
    canonical_external_identities,
)
from oh_goon.core.models.agent_continuation_receipt import AgentContinuationReceipt
from oh_goon.core.models.agent_repair import AgentRepairContext
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.branch_advance import is_branch_round_run_id
from oh_goon.core.models.caller_input_file import (
    CallerInputFileIdentity,
    ScheduledCallerFileReceipt,
)
from oh_goon.core.models.candidate_execution import CandidateWorkspaceAdmission
from oh_goon.core.models.execution_identity import (
    ExecutionIdentity,
    ResolvedExecutionReference,
)
from oh_goon.core.models.execution_lock_models import LockedExternalArtifact
from oh_goon.core.models.fleet_plan import ResolvedAgentStep, ResolvedCommandStep, ResolvedFleetPlan
from oh_goon.core.models.fleet_plan_execution_policy import VerificationExecutionPolicy
from oh_goon.core.models.fleet_plan_resources import CapturedProjectSource
from oh_goon.core.models.git_sources import LocalApplicationSource, LockedExecutionSource
from oh_goon.core.models.goon_plan_source import FleetPlanSource, PlanFileSource
from oh_goon.core.models.parallel_candidate_verification import (
    is_baseline_verifier_step_id,
    is_parallel_verifier_step_id,
)
from oh_goon.core.models.repository import ApplicationOwnerId, ApplicationSubject
from oh_goon.core.models.source_authority import RepositorySourceAuthority
from oh_goon.core.vocabulary import MigrationMode, UvRecipeId

_TASK_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


class UvRecipeTarget(ImmutableModel):
    """Typed UV command intent. Arguments are argv tokens; no shell parsing is used."""

    kind: Literal["recipe"]
    recipe: UvRecipeId
    task: str | None = None
    args: tuple[str, ...] = Field(default_factory=tuple, max_length=32)

    @field_validator("task")
    @classmethod
    def normalize_task(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def validate_task(self) -> UvRecipeTarget:
        if self.recipe is UvRecipeId.RUN_TASK:
            if not self.task or not _TASK_PATTERN.fullmatch(self.task):
                raise ValueError("uv run task must be one executable token (for example pytest)")
        elif self.task is not None or self.args:
            raise ValueError("Only RUN_TASK accepts task/args")
        return self


class MigrationTarget(ImmutableModel):
    """Adopt-UV migration intent. Source manager is derived per repository."""

    kind: Literal["migration"]
    mode: MigrationMode = MigrationMode.ADOPT


class AgentStepDeliveryReference(ImmutableModel):
    step_id: str = Field(min_length=1, max_length=240)
    handoff_identity: str = Field(min_length=1, max_length=160)
    delivery_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    reference_id: str = Field(min_length=1, max_length=160)


class GoonProjectDeliveryReference(ImmutableModel):
    project_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_repository_id: str = Field(min_length=1, max_length=160)
    reference_id: str = Field(min_length=1, max_length=160)

    @property
    def owner_id(self) -> str:
        return self.owner_repository_id


class ApplicationDeliveryReference(ImmutableModel):
    project_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_application_id: ApplicationOwnerId
    reference_id: str = Field(pattern=r"^ref-[0-9a-f]{32}$")

    @property
    def owner_id(self) -> str:
        return self.owner_application_id


ProjectDelivery = GoonProjectDeliveryReference | ApplicationDeliveryReference


def application_project(plan: ResolvedFleetPlan) -> CapturedProjectSource:
    """Require one application and one execution policy across the ordered graph."""
    if (
        not isinstance(plan.execution, VerificationExecutionPolicy)
        or plan.native_agent is not None
        or plan.requirements
        or any(item.requirements for item in plan.imports)
        or plan.skill_sources
    ):
        raise ValueError("An application requires a verification Plan without repository inputs")
    first = plan.steps[0]
    if (
        not isinstance(first, ResolvedCommandStep)
        or first.project_source is None
        or first.project_source.application is None
    ):
        raise ValueError("Application Runs require an independent command source")
    project = first.project_source
    for step in plan.steps:
        if (
            not isinstance(step, ResolvedCommandStep)
            or step.project_source != project
            or step.uv != first.uv
            or step.workspace.publish
            or step.workspace.source.kind != "repository"
            or step.capabilities.egress.mode != "none"
            or step.capabilities.nested_strict_execution
        ):
            raise ValueError("All Steps must select the same independent application and runtime")
    pins = tuple(pin for pin in plan.execution_sources if pin.kind == "application")
    origin = project.application
    if isinstance(origin, LockedExecutionSource):
        if pins != (origin,) or first.uv is None or not origin.public_transport:
            raise ValueError("Application requires one pinned public Git source and native uv")
    elif pins:
        raise ValueError("Local application cannot inherit a Git pin")
    return project


class FleetPlanTarget(ImmutableModel):
    """Verified immutable execution target; constructed once before admission and transported unchanged."""

    kind: Literal["fleet_plan"]
    plan: ResolvedFleetPlan
    source: FleetPlanSource
    identity: ExecutionIdentity
    application: ApplicationSubject | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    lock_artifacts: tuple[LockedExternalArtifact, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    agent_deliveries: tuple[AgentStepDeliveryReference, ...] = ()
    project_deliveries: tuple[ProjectDelivery, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    agent_repair: AgentRepairContext | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    caller_input_file: CallerInputFileIdentity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    scheduled_caller_file: ScheduledCallerFileReceipt | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reviewed_repository_source: RepositorySourceAuthority | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    retained_review_run_id: str | None = Field(
        default=None, min_length=1, max_length=160, exclude_if=lambda value: value is None
    )
    agent_continuation: AgentContinuationReceipt | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    candidate_workspace: CandidateWorkspaceAdmission | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("lock_artifacts")
    @classmethod
    def normalize_lock_artifacts(
        cls, value: tuple[LockedExternalArtifact, ...]
    ) -> tuple[LockedExternalArtifact, ...]:
        return canonical_external_identities(value)

    @model_validator(mode="after")
    def validate_execution_identity(self) -> FleetPlanTarget:
        self.require_execution_identity()
        return self

    def require_execution_identity(self) -> None:
        expected = build_execution_lock(self.plan, external_identities=self.lock_artifacts).digest
        if self.identity.digest != expected:
            raise ValueError(
                "Fleet Plan execution identity does not match the resolved Plan semantics"
            )
        caller_file = self.caller_input_file or self.scheduled_caller_file
        if self.application is not None:
            project = application_project(self.plan)
            if (
                self.application.execution_digest != expected
                or self.application.subject_id
                != ApplicationSubject.owner_id(self.application.fleet_run_id)
                or not isinstance(self.source, PlanFileSource)
                or self.caller_input_file is None
                or not self.lock_artifacts
                or self.candidate_workspace is not None
                or self.reviewed_repository_source is not None
                or self.agent_repair is not None
                or self.agent_continuation is not None
                or isinstance(project.application, LocalApplicationSource)
                != (self.application.local_instance_id is not None)
                or any(
                    not isinstance(d, ApplicationDeliveryReference)
                    or d.owner_id != self.application.subject_id
                    for d in self.project_deliveries
                )
            ):
                raise ValueError(
                    "Application subject differs from its Run, source or execution lock"
                )
        elif any(isinstance(d, ApplicationDeliveryReference) for d in self.project_deliveries):
            raise ValueError("Repository Plan cannot consume an application Run's delivery")
        if self.lock_artifacts and caller_file is not None:
            matching = [
                item for item in self.lock_artifacts if item.path == caller_file.relative_path
            ]
            if len(matching) != 1 or matching[0].digest != f"sha256:{caller_file.sha256}":
                raise ValueError("Caller source does not match the locked external artifact")
        configuration = self.plan.configuration
        if configuration is not None:
            caller_file = self.caller_input_file or self.scheduled_caller_file
            if configuration.caller_file_sha256 is not None and (
                caller_file is None or configuration.caller_file_sha256 != caller_file.sha256
            ):
                raise ValueError("Plan configuration caller source does not match target")
            if (
                configuration.root_source_sha256 is not None
                and configuration.root_source_sha256 != self.source.sha256
            ):
                raise ValueError("Plan configuration evidence belongs to a different source")
            sources = {item.import_id: item.source_sha256 for item in self.plan.imports}
            for entry in configuration.entries:
                expected_source = (
                    self.source.sha256 if entry.scope is None else sources.get(entry.scope)
                )
                if expected_source is None or (
                    entry.source_sha256 is not None and entry.source_sha256 != expected_source
                ):
                    raise ValueError("Plan configuration occurrence source does not match target")
                binding = entry.binding
                if binding.source_sha256 is not None:
                    parent_source = (
                        self.source.sha256
                        if binding.parent_scope is None
                        else sources.get(binding.parent_scope)
                    )
                    if binding.source_sha256 != parent_source:
                        raise ValueError("Plan configuration binding source does not match target")
        expected_agent = {
            step.step_id: (step.handoff_identity, step.delivery_sha256)
            for step in self.plan.steps
            if isinstance(step, ResolvedAgentStep)
        }
        found = {
            item.step_id: (item.handoff_identity, item.delivery_sha256)
            for item in self.agent_deliveries
        }
        if len(found) != len(self.agent_deliveries) or found != expected_agent:
            raise ValueError("Fleet Agent source reference does not match original Plan Step")
        projects = {
            step.project_source.content_sha256
            for step in self.plan.steps
            if isinstance(step, ResolvedCommandStep) and step.project_source is not None
        }
        project_references = {
            (item.owner_id, item.project_sha256) for item in self.project_deliveries
        }
        if len(project_references) != len(self.project_deliveries) or any(
            item.project_sha256 not in projects for item in self.project_deliveries
        ):
            raise ValueError("Python Goon source references differ from resolved packages")
        if (
            self.agent_repair is not None
            and self.agent_repair.phase is None
            and len(expected_agent) != 1
        ):
            raise ValueError("repair admission requires one original Agent Step")
        if self.caller_input_file is not None and self.scheduled_caller_file is not None:
            raise ValueError(
                "live caller source and scheduled snapshot custody are mutually exclusive"
            )
        if (
            self.scheduled_caller_file is not None
            and self.scheduled_caller_file.execution_digest != self.identity.digest
        ):
            raise ValueError(
                "scheduled caller source is not bound to this resolved execution target"
            )
        if self.retained_review_run_id is not None and self.reviewed_repository_source is None:
            raise ValueError("Retained review provenance requires the original repository source")
        self.require_candidate_native_intent()
        continuation = self.agent_continuation
        if continuation is not None:
            review = continuation.review
            native = self.plan.native_agent
            agents = [step for step in self.plan.steps if isinstance(step, ResolvedAgentStep)]
            if (
                self.agent_repair is not None
                or self.reviewed_repository_source != review.source_authority
                or native is None
                or native.agent != review.implementation
                or native.profile_name != review.profile
                or native.interactive
                or native.profile.sandbox_owner != "harness"
                or len(agents) != 1
                or not self.plan.steps
                or self.plan.steps[0] != agents[0]
                or agents[0].workload.harness != "native"
                or agents[0].workload.role != "report"
                or agents[0].task_sha256 != continuation.feedback_sha256
                or len(self.plan.steps) != len(review.verification) + 1
            ):
                raise ValueError("Continuation receipt differs from fresh native Run authority")
            for selected, argv, timeout in zip(
                self.plan.steps[1:], review.verification, review.verification_timeouts, strict=True
            ):
                if not isinstance(selected, ResolvedCommandStep) or selected != ResolvedCommandStep(
                    step_id=selected.step_id, argv=argv, timeout_seconds=timeout
                ):
                    raise ValueError("Continuation verification differs from its reviewed commands")

    def require_candidate_native_intent(self) -> None:
        """One original candidate-shape rule, also used before concurrent planning."""
        candidate = self.candidate_workspace
        if candidate is not None:
            native = self.plan.native_agent
            steps = self.plan.steps
            if is_branch_round_run_id(candidate.fleet_run_id):
                if (
                    candidate.parallel_work_id is not None
                    or len(steps) != 3
                    or not isinstance(baseline := steps[0], ResolvedCommandStep)
                    or not is_baseline_verifier_step_id(baseline.step_id)
                    or baseline.project_source is not None
                    or not isinstance(final := steps[2], ResolvedCommandStep)
                    or not is_parallel_verifier_step_id(final.step_id)
                    or final.argv != baseline.argv
                ):
                    raise ValueError("Writable branch candidate requires its two frozen checks")
                steps = steps[1:]
            if (
                self.agent_repair is not None
                or native is None
                or native.agent != "pi"
                or native.interactive
                or native.profile.backend != "bubblewrap"
                or native.profile.sandbox_owner != "harness"
                or native.connection is None
                or native.definition.arguments
                or native.definition.configuration_directory is not None
                or not steps
                or not isinstance(steps[0], ResolvedAgentStep)
                or steps[0].workload.harness != "native"
                or steps[0].workload.role != "report"
                or any(
                    not isinstance(step, ResolvedCommandStep) or step.project_source is not None
                    for step in steps[1:]
                )
                or self.reviewed_repository_source != candidate.source
            ):
                raise ValueError("Candidate execution requires its explicit isolated native intent")

    @property
    def execution_digest(self) -> str:
        return self.identity.digest

    @property
    def execution_reference(self) -> ResolvedExecutionReference:
        return ResolvedExecutionReference(
            plan_id=self.plan.plan_id,
            plan_name=self.plan.name,
            source=self.source,
            identity=self.identity,
        )


type OperationTarget = Annotated[
    UvRecipeTarget | MigrationTarget | FleetPlanTarget,
    Field(discriminator="kind"),
]
