"""Repair workload admission and stop decisions from original Fleet evidence."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from oh_goon.core.agent_campaign_settlement import (
    campaign_successor,
    missing_verification_outputs,
    phase_reviews,
    regression_feedback_context,
    regression_recovery,
)
from oh_goon.core.agent_campaign_settlement import (
    completed_phase_steps as completed_phase_steps,
)
from oh_goon.core.agent_goal_progress import goal_context, measured_progress, require_goal_proposal
from oh_goon.core.agent_provider_failover import provider_switch_error
from oh_goon.core.agent_provider_routes import native_route_digest
from oh_goon.core.agent_review_plan import agent_review_phases
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.execution_lock_identity import build_execution_lock
from oh_goon.core.fleet_plan_output_refs import step_output_reference
from oh_goon.core.models.agent_goal import AgentGoalIntent, AgentGoalProgress, AgentGoalProposal
from oh_goon.core.models.agent_providers import AgentConnection, ResolvedNativeAgent
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignReadback,
    AgentProviderSwitch,
    AgentRegressionRecovery,
    AgentRepairContext,
    provider_connection_digest,
)
from oh_goon.core.models.agent_repair import AgentRepairStopReason as Stop
from oh_goon.core.models.agent_review import (
    AgentAdjudicationRecord,
    AgentReviewRecord,
    review_scope,
    review_wire_record,
)
from oh_goon.core.models.agent_source import FrozenAgentStepHandoff
from oh_goon.core.models.diagnosis import DiagnosisRecord
from oh_goon.core.models.execution_lock_models import LockedExternalArtifact
from oh_goon.core.models.fleet_observation import AgentReviewObservation
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedCommandStep,
    ResolvedFleetPlan,
    ResolvedPlanStep,
    StepStatusCondition,
)
from oh_goon.core.models.fleet_plan_evidence import (
    FailedPlanStepTeardownEvidence,
    PlanStepExecution,
)
from oh_goon.core.models.fleet_plan_execution_policy import ExecutionPurpose
from oh_goon.core.models.fleet_plan_step_contract import (
    EmptyPlanCacheSource,
    RepositoryWorkspaceSource,
)
from oh_goon.core.models.fleet_plan_step_primitives import (
    PlanStreamOutput,
    StepFailurePolicy,
    StepLifecycle,
)
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.path_authority import repository_relative_parts
from oh_goon.integrations.agent_patch_apply import parse_apply_arguments, validate_write_roots
from oh_goon.services.fleet_plan_provider_failover import validate_failover_handoffs
from oh_goon.services.fleet_plan_resolution_context import AgentCaptureOptions
from oh_goon.services.fleet_plan_step_resolution import resolve_delivered_agent_step

if TYPE_CHECKING:
    from oh_goon.services.fleet_plan_resolver import FleetPlanResolver


@dataclass(frozen=True, slots=True)
class AgentRepairSteps:
    test: ResolvedCommandStep
    agent: ResolvedAgentStep
    apply: ResolvedCommandStep
    retest: ResolvedCommandStep
    feedback_name: str
    allowed_path: str


@dataclass(frozen=True, slots=True)
class PassedRepairTest:
    """The failure-driven policy's exact accepted native test occurrence."""

    step_id: str


def _requires_status(step: ResolvedPlanStep, source: str, status: str) -> bool:
    return (
        isinstance(step.when, StepStatusCondition)
        and step.when.step_id == source
        and step.when.statuses == (status,)
    )


def _apply_selection(argv: tuple[str, ...]) -> argparse.Namespace:
    """Admit the direct CLI or explicit locked uv project invocation used by source installs.

    This is a workload allowlist. Native uv still owns project/environment resolution.
    Directory-changing and arbitrary wrapper commands are not repair apply authority.
    """
    if Path(argv[0]).name == "oh-goon":
        application = argv[1:]
    elif Path(argv[0]).name == "uv" and argv[1:2] == ("run",):
        index = 2
        project = False
        switches = set()
        while index < len(argv):
            token = argv[index]
            if token == "--project" and not project and index + 1 < len(argv):
                project = True
                index += 2
            elif token in {"--offline", "--frozen", "--no-sync"} and token not in switches:
                switches.add(token)
                index += 1
            else:
                break
        if not project or switches != {"--offline", "--frozen", "--no-sync"}:
            raise FleetPlanInvalid(
                "repair uv apply requires an explicit offline, frozen, no-sync project"
            )
        if index >= len(argv) or argv[index] != "oh-goon":
            raise FleetPlanInvalid("repair apply must select the original oh-goon CLI")
        application = argv[index + 1 :]
    else:
        raise FleetPlanInvalid("repair apply must select the original oh-goon CLI")
    if application[:2] != ("agent", "apply"):
        raise FleetPlanInvalid("repair apply must select the original agent apply command")
    return parse_apply_arguments(application[2:])


def validate_agent_repair_plan(
    plan: ResolvedFleetPlan, handoff: FrozenAgentStepHandoff
) -> AgentRepairSteps:
    if plan.execution.purpose is ExecutionPurpose.CICD:
        raise FleetPlanInvalid(
            "automatic repair uses the selected standard-local execution profile"
        )
    if len(plan.steps) != 4:
        raise FleetPlanInvalid("repair requires exactly test, proposal, apply and retest Steps")
    test, agent, apply, retest = plan.steps
    if (
        type(test) is not ResolvedCommandStep
        or type(apply) is not ResolvedCommandStep
        or type(retest) is not ResolvedCommandStep
        or not isinstance(agent, ResolvedAgentStep)
        or agent.workload.harness != "local-model-proposal"
    ):
        raise FleetPlanInvalid(
            "repair requires native command, proposal Agent, apply and native retest"
        )
    if any(
        step.retry.max_attempts != 1
        or step.lifecycle is not StepLifecycle.NORMAL
        or step.working_directory != "."
        or getattr(step, "uv", None) is not None
        or not isinstance(step.workspace.source, RepositoryWorkspaceSource)
        or not isinstance(step.cache.source, EmptyPlanCacheSource)
        or step.workspace.publish
        or step.cache.publish
        or step.artifacts
        for step in (test, agent, apply, retest)
    ):
        raise FleetPlanInvalid(
            "repair Steps require single attempts in the selected repository workspace"
        )
    if (
        test.when is not None
        or test.on_failure is not StepFailurePolicy.CONTINUE
        or retest.on_failure is not StepFailurePolicy.CONTINUE
        or test.success_codes != (0,)
        or retest.success_codes != (0,)
        or not _requires_status(agent, test.step_id, "FAILED")
        or not _requires_status(apply, agent.step_id, "COMPLETED")
        or not _requires_status(retest, apply.step_id, "COMPLETED")
        or apply.on_failure is not StepFailurePolicy.STOP
        or apply.success_codes != (0,)
    ):
        raise FleetPlanInvalid(
            "repair requires explicit failure-only proposal and successful apply/retest dependencies"
        )
    reference = step_output_reference(agent.feedback_reference or "")
    if reference is None or reference[0] != test.step_id:
        raise FleetPlanInvalid("repair Agent must select its exact failed native test diagnostic")
    for producer in (test, retest):
        if (
            len(producer.outputs) != 1
            or not isinstance(producer.outputs[0], PlanStreamOutput)
            or producer.outputs[0].name != reference[1]
            or producer.outputs[0].max_bytes > 2048
        ):
            raise FleetPlanInvalid(
                "repair tests require one bounded native stream diagnostic of at most 2048 bytes"
            )
    selected = _apply_selection(apply.argv)
    if (
        step_output_reference(selected.proposal) != (agent.step_id, "proposal")
        or selected.expected_handoff_identity is not None
    ):
        raise FleetPlanInvalid("repair apply must consume this attempt's original proposal output")
    path = selected.expected_path
    repository_relative_parts(path, label="repair allowed write path")
    if path not in {member.path for member in handoff.source.repository.members}:
        raise FleetPlanInvalid("repair apply path is not an original captured repository member")
    return AgentRepairSteps(test, agent, apply, retest, reference[1], path)


def repair_attempt_decision(
    detail: FleetRunDetail, steps: AgentRepairSteps
) -> Stop | PassedRepairTest | None:
    """None means the exact failed retest permits another caller-budgeted attempt."""
    if getattr(getattr(detail.run, "failure", None), "code", None) == "OPERATION_DEADLINE_EXPIRED":
        return Stop.TIMED_OUT
    if detail.run.status.value in {"CANCELLED", "CANCELLING"}:
        return Stop.CANCELLED
    if detail.run.status.value != "COMPLETED" or len(detail.operations) != 1:
        return Stop.EXECUTION_UNRESOLVED
    evidence = detail.operations[0].evidence
    result = getattr(evidence, "plan", None)
    if result is None or tuple(item.step_id for item in result.steps) != (
        steps.test.step_id,
        steps.agent.step_id,
        steps.apply.step_id,
        steps.retest.step_id,
    ):
        return Stop.EXECUTION_UNRESOLVED
    target = detail.run.target
    if not isinstance(target, FleetPlanTarget) or result.plan_id != target.plan.plan_id:
        return Stop.EXECUTION_UNRESOLVED
    for step in result.steps:
        if isinstance(step.teardown, FailedPlanStepTeardownEvidence):
            return Stop.EXECUTION_UNRESOLVED
        needs_native_proof = step.status == "COMPLETED" or (
            step.status == "FAILED" and step.step_id in {steps.test.step_id, steps.retest.step_id}
        )
        if needs_native_proof and len(step.attempts) != 1:
            return Stop.EXECUTION_UNRESOLVED
        if step.settlement.outcome == "TIMED_OUT":
            return Stop.TIMED_OUT
        if step.settlement.outcome == "CANCELLED":
            return Stop.CANCELLED
        if step.settlement.outcome == "OUTPUT_LIMITED":
            return Stop.FEEDBACK_UNAVAILABLE
        if needs_native_proof and (
            step.settlement.cleanup != "VERIFIED"
            or step.settlement.outcome not in {"SUCCESS", "FAILED"}
        ):
            return Stop.EXECUTION_UNRESOLVED
    test, agent, apply, retest = result.steps
    if test.status == "COMPLETED" and test.returncode == 0:
        return (
            PassedRepairTest(test.step_id)
            if all(step.status == "SKIPPED" for step in (agent, apply, retest))
            else Stop.EXECUTION_UNRESOLVED
        )
    if not _has_feedback(test, steps.feedback_name):
        return Stop.FEEDBACK_UNAVAILABLE
    if agent.status != "COMPLETED" or agent.returncode != 0:
        return Stop.PROPOSAL_FAILED
    if apply.status != "COMPLETED" or apply.returncode != 0:
        return Stop.APPLY_FAILED
    if retest.status == "COMPLETED" and retest.returncode == 0:
        return PassedRepairTest(retest.step_id)
    if retest.status != "FAILED" or not retest.attempts:
        return Stop.EXECUTION_UNRESOLVED
    if not _has_feedback(retest, steps.feedback_name):
        return Stop.FEEDBACK_UNAVAILABLE
    return None


def diagnosis_from_adjudication(
    adjudication: AgentAdjudicationRecord,
    reviews: tuple[AgentReviewRecord, ...],
    *,
    failure_ref: str,
    reproduction_ref: str,
    candidate_ref: str,
    write_roots: tuple[str, ...],
) -> DiagnosisRecord | None:
    """Bind a verified adjudication to a confirmed repair diagnosis.

    Review-driven repair has no failed Run: the adjudication Run is
    the failure_ref and the review Run is the reproduction. Only
    repair-admitted findings contribute, and the proposed scope is
    the write roots actually containing their evidence, so the
    existing diagnosis gate still confines write authority.
    Returns None when no admitted finding evidence falls inside the
    authorized write roots; the gate then fails closed.
    """
    admitted = {
        (d.reviewer, d.finding_id) for d in adjudication.dispositions if d.decision == "repair"
    }
    if not admitted:
        return None
    roots: set[str] = set()
    evidence_refs: list[str] = []
    for review in reviews:
        for finding in review.findings:
            if (review.reviewer, finding.finding_id) not in admitted:
                continue
            evidence_refs.append(finding.finding_id)
            for item in finding.evidence:
                rel = item.path.removeprefix("repo/")
                for root in write_roots:
                    if rel == root or rel.startswith(root.rstrip("/") + "/"):
                        roots.add(root)
    if not roots:
        return None
    expectations = " ".join(entry.regression_expectation for entry in adjudication.queue)[:2000]
    return DiagnosisRecord(
        failure_ref=failure_ref,
        candidate_ref=candidate_ref,
        classification="product",
        reproduction_ref=reproduction_ref,
        evidence_refs=tuple(evidence_refs[:32]),
        responsible_owner="campaign-adjudication",
        proposed_scope=tuple(sorted(roots)),
        disposition="confirmed",
        expected_verification=expectations or "Regression review of admitted findings.",
    )


def _has_feedback(step: PlanStepExecution, name: str) -> bool:
    return any(output.name == name and 0 < output.byte_count <= 2048 for output in step.outputs)


class AgentReviewRepairCampaign:
    """Phase selection policy for the existing bounded Fleet repair driver.

    This owner never launches processes or Runs. Every selected phase is returned
    to the same original admission/wait/cancellation path as failure-driven repair.
    """

    def __init__(
        self,
        plan: ResolvedFleetPlan,
        handoffs: dict[str, FrozenAgentStepHandoff],
        *,
        resolver: FleetPlanResolver,
        plan_path: Path,
        capture_options: AgentCaptureOptions,
        passes: int,
        write_roots: tuple[str, ...],
        lock_artifacts: tuple[LockedExternalArtifact, ...] = (),
        provider_connections: tuple[AgentConnection, ...] = (),
        native_routes: tuple[ResolvedNativeAgent, ...] = (),
        review_only: bool = False,
    ) -> None:
        self.original = plan
        self.provider_connections = provider_connections
        self.native_routes = native_routes
        self.provider_routes = (
            tuple(native_route_digest(n) for n in native_routes)
            if native_routes
            else tuple(provider_connection_digest(c) for c in provider_connections)
        )
        self.provider_index = 0
        validate_failover_handoffs(handoffs, provider_connections[1:])
        self.handoffs = handoffs
        self.resolver = resolver
        self.plan_path = plan_path
        self.capture_options: AgentCaptureOptions = {
            **capture_options,
            "locked_skills": plan.skill_sources,
            "locked_sources": plan.execution_sources,
        }
        self.passes = passes
        self.write_roots = validate_write_roots(write_roots)
        self.phases = agent_review_phases(plan)
        if not self.phases:
            raise FleetPlanInvalid(
                "--review-passes requires a completely phase-classified Agent Plan"
            )
        self.implement_first = "implementation" in self.phases
        if (
            len(
                {(h.source.repository.content_identity, review_scope(h)) for h in handoffs.values()}
            )
            != 1
        ):
            raise FleetPlanInvalid("Campaign phases must share one candidate and scope")
        self.verification_outputs: tuple[str, ...] = ()
        self.milestone_context: dict[str, Any] | None = None
        if review_only and (not self.implement_first or not native_routes):
            raise FleetPlanInvalid("Review continuation requires the original implementation Plan")
        initial_phase = "review" if review_only else next(iter(self.phases))
        self.review_pass = 1
        self.goal: AgentGoalIntent | None = None
        self.progress: AgentGoalProgress | None = None
        self.proposal: AgentGoalProposal | None = None
        self.review_run_id: str | None = None
        self.diagnosis: DiagnosisRecord | None = None
        self.message = ""
        self.reviews: tuple[AgentReviewRecord, ...] = ()
        self.adjudication: AgentAdjudicationRecord | None = None
        self.regression_recovery: AgentRegressionRecovery | None = None
        self.regression_feedback: dict[str, Any] | None = None
        self.history = {self.candidate_identity}
        self.finding_history: set[tuple[tuple[str, str], ...]] = set()
        self.original_digest = build_execution_lock(plan, external_identities=lock_artifacts).digest
        self._validate_apply()
        # Prove each projection before any phase effects, including native argv
        # bounds and references that must stay inside their owning phase Run.
        try:
            for phase in self.phases:
                self.phase = phase
                self._select_phase()
        except ValidationError as exc:
            raise FleetPlanInvalid(
                "Agent phase projections must retain valid local dependencies"
            ) from exc
        self.phase = initial_phase
        self.plan = self._select_phase()

    def start_goal(self, goal: AgentGoalIntent) -> None:
        """Measure the locked initial source before any Agent receives the task."""
        self.goal = goal
        self.phase = "regression"
        self.plan = self._select_phase()

    @property
    def candidate_identity(self) -> str:
        return next(iter(self.handoffs.values())).source.repository.content_identity

    @property
    def scope_identity(self) -> str:
        return review_scope(next(iter(self.handoffs.values())))

    def _validate_apply(self) -> None:
        for step in self.original.steps:
            if isinstance(step, ResolvedAgentStep) and step.workload.harness == "native":
                native_selection = step.workload.native_agent
                if (
                    native_selection is None
                    or (
                        native_selection.profile.backend != "bubblewrap"
                        and native_selection.profile.codex_service is None
                    )
                    or native_selection.interactive
                ):
                    raise FleetPlanInvalid(
                        "native review phases require headless isolated read-only Agent execution"
                    )
        if any(
            not isinstance(step.workspace.source, RepositoryWorkspaceSource)
            or not isinstance(step.cache.source, EmptyPlanCacheSource)
            for step in self.original.steps
        ):
            raise FleetPlanInvalid(
                "Agent phases require the admitted repository workspace and empty cache"
            )

        if self.implement_first:
            writer = self.handoffs[self.phases["implementation"][0]]
            native = self.original.native_agent
            if (
                native is None
                or native.profile.backend != "bubblewrap"
                or native.profile.sandbox_owner != "harness"
                or writer.requested_effects.repository_access != "write"
                or self.passes != 1
            ):
                raise FleetPlanInvalid("Implementation requires one writable isolated native pass")
            return
        proposal, apply = (
            next(s for s in self.original.steps if s.step_id == identifier)
            for identifier in self.phases["repair"]
        )
        if not isinstance(apply, ResolvedCommandStep):
            raise FleetPlanInvalid("repair apply requires an explicit native command Step")
        selected = _apply_selection(apply.argv)
        if (
            step_output_reference(selected.proposal) != (proposal.step_id, "proposal")
            or selected.write_roots != ["@admitted"]
            or selected.expected_candidate_identity != "@candidate"
            or selected.expected_handoff_identity is not None
            or selected.expected_path is not None
            or apply.working_directory != "."
            or apply.success_codes != (0,)
        ):
            raise FleetPlanInvalid(
                "repair must consume its own proposal through native batch apply with @admitted roots and @candidate identity"
            )

    def bind_admission(self, admission: AgentRepairContext) -> ResolvedFleetPlan:
        """Bind the current Run's limits and check membership before locking its phase."""
        if (
            admission.phase != self.phase
            or admission.review_pass != self.review_pass
            or admission.original_execution_digest != self.original_digest
            or admission.candidate_identity != self.candidate_identity
            or admission.scope_identity != self.scope_identity
            or admission.write_roots != self.write_roots
        ):
            raise FleetPlanInvalid("Campaign context differs from its selected phase")
        if admission.phase == "repair" and (
            self.diagnosis is None
            or admission.diagnosis != self.diagnosis
            or self.diagnosis.candidate_ref != admission.candidate_identity
        ):
            raise FleetPlanInvalid("Repair requires the accepted diagnosis for this candidate")
        self.plan = self._select_phase(admission)
        return self.plan

    def select_successor(self, switch: AgentProviderSwitch) -> None:
        """Only fold a Journal decision. Keep the approved original capture intact."""
        if self.provider_routes[self.provider_index : self.provider_index + 2] != (
            switch.from_digest,
            switch.to_digest,
        ):
            raise FleetPlanInvalid("Provider switch differs from the frozen recipient order")
        self.provider_index += 1

    def revalidate_successor(self) -> None:
        self._recapture(require_unchanged=True)
        validate_failover_handoffs(self.handoffs, self.provider_connections[1:])

    def _select_phase(self, admission: AgentRepairContext | None = None) -> ResolvedFleetPlan:
        members = set(self.phases[self.phase])
        selected_native = (
            self.native_routes[self.provider_index]
            if self.native_routes and self.phase == "review"
            else self.original.native_agent
        )
        reviews = []
        # Command-only phases consume no Agent context. After apply their
        # candidate intentionally differs from the preceding review source.
        if self.phase in ("adjudicate", "repair"):
            for record in self.reviews:
                handoff = self.handoffs.get(record.reviewer)
                if handoff is None:
                    raise FleetPlanInvalid("review context lacks its original source handoff")
                reviews.append(review_wire_record(record, handoff, record.reviewer))
        context_data: dict[str, Any] = {
            "candidate_identity": self.candidate_identity,
            "scope_identity": self.scope_identity,
            "write_roots": self.write_roots,
            "reviews": reviews,
            "adjudication": self.adjudication.model_dump(mode="json")
            if self.adjudication
            else None,
        }
        # Failed-regression feedback follows the fresh cycle
        # (review, adjudicate, repair, regression) until a changed
        # repair clears it; verification starts blind.
        if self.regression_feedback is not None and self.phase in {
            "review",
            "adjudicate",
            "repair",
            "regression",
        }:
            context_data["regression_feedback"] = self.regression_feedback
        if self.milestone_context is not None:
            context_data["milestone"] = self.milestone_context
        if self.goal is not None and self.phase in {"review", "adjudicate", "repair"}:
            if self.progress is None or self.progress.candidate_identity != self.candidate_identity:
                raise FleetPlanInvalid("Missing goal measurements for this exact candidate")
            context_data["goal"] = goal_context(self.goal, self.progress, self.proposal)
        if admission is not None and self.phase in {"review", "adjudicate", "repair"}:
            context_data["campaign"] = admission.observation(
                maximum_review_passes=self.passes,
                regression=self.phases.get("regression", ()),
                verification=self.phases["verification"],
            )
        context = json.dumps(
            context_data,
            separators=(",", ":"),
        )
        if len(context.encode()) > 65536:
            raise FleetPlanInvalid("combined review evidence exceeds the phase context budget")
        steps = []
        for step in self.original.steps:
            if step.step_id not in members:
                continue
            if isinstance(step, ResolvedAgentStep):
                if self.native_routes and self.phase == "review":
                    if step.workload.harness != "native":
                        raise FleetPlanInvalid(
                            "Native review switching cannot replace a different harness"
                        )
                    step = step.model_copy(
                        update={
                            "workload": step.workload.model_copy(
                                update={"native_agent": selected_native}
                            )
                        }
                    )
                elif self.provider_index:
                    replacement = resolve_delivered_agent_step(
                        self.handoffs[step.step_id],
                        connection=self.provider_connections[self.provider_index],
                    )
                    step = step.model_copy(update={"workload": replacement.workload})
                step = step.model_copy(update={"review_context": context})
            elif self.phase == "repair":
                if not isinstance(step, ResolvedCommandStep):
                    raise FleetPlanInvalid("repair effects require an explicit native command Step")
                argv = []
                for token in step.argv:
                    if token == "@admitted":
                        argv.append(self.write_roots[0])
                        for root in self.write_roots[1:]:
                            argv.extend(("--write-root", root))
                    else:
                        argv.append(self.candidate_identity if token == "@candidate" else token)
                try:
                    step = ResolvedCommandStep.model_validate(
                        {**step.model_dump(), "argv": tuple(argv)}
                    )
                except ValidationError as exc:
                    raise FleetPlanInvalid(
                        "native repair apply exceeds its command argument contract; narrow write roots"
                    ) from exc
            steps.append(step)
        imports = tuple(
            edge.model_copy(
                update={"phase": None, "step_ids": tuple(s for s in edge.step_ids if s in members)}
            )
            for edge in self.original.imports
            if members.intersection(edge.step_ids)
        )
        configuration = self.original.configuration
        if configuration is not None:
            scopes = {edge.import_id for edge in imports}
            entries = tuple(
                entry
                for entry in configuration.entries
                if entry.scope is None or entry.scope in scopes
            )
            configuration = configuration.model_copy(
                update={
                    "entries": entries,
                    "omitted_entries": configuration.omitted_entries
                    + len(configuration.entries)
                    - len(entries),
                }
            )
        projected = ResolvedFleetPlan.create(
            name=self.original.name,
            description=self.original.description,
            execution=self.original.execution,
            steps=tuple(steps),
            imports=imports,
            requirements=self.original.requirements,
            step_sources=tuple(s for s in self.original.step_sources if s.step_id in members),
            skill_sources=self.original.skill_sources,
            execution_sources=self.original.execution_sources,
            native_agent=selected_native,
            configuration=configuration,
        )
        projected._project_archives.update(
            {
                step.project_source.content_sha256: self.original._project_archives[
                    step.project_source.content_sha256
                ]
                for step in projected.steps
                if isinstance(step, ResolvedCommandStep)
                and step.project_source is not None
                and step.project_source.content_sha256 in self.original._project_archives
            }
        )
        return projected

    def frozen_configuration(self, plan: ResolvedFleetPlan | None = None) -> dict[str, Any]:
        """Only candidate-dependent bindings can change across repair passes."""
        return (plan or self.original).model_dump(
            mode="json",
            exclude={
                "plan_id": True,
                "steps": {"__all__": {"handoff_identity", "delivery_sha256"}},
            },
        )

    def _recapture(self, *, require_unchanged: bool) -> str:
        plan, handoffs, _ = self.resolver.resolve_frozen_agents(
            self.plan_path, previous=self.handoffs, **self.capture_options
        )
        # Recapture may replace candidate bytes, never the caller's resolved
        # commands, connection, policy, bindings or import membership.
        if (
            len(
                {(h.source.repository.content_identity, review_scope(h)) for h in handoffs.values()}
            )
            != 1
        ):
            raise FleetPlanInvalid("Recapture changed campaign scope between occurrences")
        if self.frozen_configuration(plan) != self.frozen_configuration():
            raise FleetPlanInvalid("Agent continuation changed resolved execution configuration")
        identity = next(iter(handoffs.values())).source.repository.content_identity
        if require_unchanged and identity != self.candidate_identity:
            raise FleetPlanInvalid("candidate changed outside its admitted repair phase")
        self.original = plan
        self.handoffs = handoffs
        return identity

    def _accept_adjudication(self, record: AgentAdjudicationRecord, run_id: str) -> None:
        """Freeze authority at the adjudication, independent of later provider attempts."""
        from oh_goon.core.models.diagnosis import diagnosis_authorizes_repair

        record.verify(self.reviews)
        if self.review_run_id is None:
            raise FleetPlanInvalid("Adjudication lacks its accepted review Run")
        diagnosis = diagnosis_from_adjudication(
            record,
            self.reviews,
            failure_ref=run_id,
            reproduction_ref=self.review_run_id,
            candidate_ref=record.candidate_identity,
            write_roots=self.write_roots,
        )
        if any(d.decision == "repair" for d in record.dispositions) and (
            diagnosis is None
            or not diagnosis_authorizes_repair(
                diagnosis, failure_ref=run_id, authorized_scope=self.write_roots
            )
        ):
            raise FleetPlanInvalid("Repair requires a diagnosis within the approved scope")
        self.adjudication = record
        self.diagnosis = diagnosis

    def _remember_findings(self) -> bool:
        fingerprint = tuple(
            (record.reviewer, finding.model_dump_json())
            for record in self.reviews
            for finding in record.findings
        )
        if not fingerprint:
            return True
        if fingerprint in self.finding_history:
            return False
        self.finding_history.add(fingerprint)
        return True

    def restore(
        self,
        retained: AgentCampaignReadback,
        details: tuple[FleetRunDetail, ...],
    ) -> None:
        """Fold committed choices only. An undecided child still goes through advance()."""
        intent = retained.intent
        if intent is None or not intent.candidate_identity or not intent.scope_identity:
            raise FleetPlanInvalid("Missing initial review candidate")
        if intent.provider_routes != self.provider_routes:
            raise FleetPlanInvalid("Recovery changed the approved provider selection")
        if intent.goal != self.goal:
            raise FleetPlanInvalid("Recovery changed the approved goal or independent checks")
        self.original_digest = intent.original_execution_digest
        candidate, scope = intent.candidate_identity, intent.scope_identity
        self.history = {candidate}
        selected = intent.initial_step_ids
        decisions = [
            record.fact
            for record in retained.records
            if isinstance(record.fact, AgentCampaignDecision)
        ]
        if len(decisions) not in {len(details), len(details) - 1}:
            raise FleetPlanInvalid("Incomplete campaign decision chain")
        for index, detail in enumerate(details):
            target = detail.run.target
            if not isinstance(target, FleetPlanTarget) or target.agent_repair is None:
                raise FleetPlanInvalid("Campaign has no approved repair context")
            context = target.agent_repair
            if (
                context.phase != self.phase
                or context.review_pass != self.review_pass
                or context.candidate_identity != candidate
                or context.scope_identity != scope
                or tuple(step.step_id for step in target.plan.steps) != selected
            ):
                raise FleetPlanInvalid("Campaign changed its committed phase or candidate")
            if index == len(decisions):
                break
            decision = decisions[index]
            if (
                decision.phase_ordinal != index + 1
                or not decision.next_phase
                or decision.next_phase not in self.phases
                or decision.remaining_runs != intent.maximum_runs - index - 1
                or not decision.candidate_identity
                or not decision.scope_identity
                or decision.regression_recovery != regression_recovery(detail)
            ):
                raise FleetPlanInvalid("Campaign advancement evidence is inconsistent")
            if decision.provider_switch is not None:
                if error := provider_switch_error(retained, detail, decision):
                    raise FleetPlanInvalid(error)
                self.select_successor(decision.provider_switch)
                continue
            if self.phase in {"implementation", "repair"}:
                candidate, scope = decision.candidate_identity, decision.scope_identity
                if self.phase == "repair" and candidate in self.history:
                    raise FleetPlanInvalid("Campaign repeated an earlier candidate")
                self.history.add(candidate)
                self.regression_feedback = None
            elif (decision.candidate_identity, decision.scope_identity) != (candidate, scope):
                raise FleetPlanInvalid("Campaign changed candidate outside repair")
            if self.phase == "regression":
                if self.goal is not None:
                    self.progress = measured_progress(self.goal, self.progress, detail)
                    if self.progress != decision.goal_progress:
                        raise FleetPlanInvalid("Goal history changed its measured progress")
                if self.goal is None or index:
                    self.review_pass += 1
                self.reviews = ()
                self.adjudication = None
                self.diagnosis = None
                self.regression_feedback = None
                if decision.regression_recovery is not None:
                    self.regression_feedback = regression_feedback_context(
                        detail, decision.regression_recovery
                    )
            elif self.phase in {"review", "adjudicate"}:
                steps = completed_phase_steps(detail, target.plan)
                if self.phase == "review":
                    self.reviews = phase_reviews(
                        steps, context.candidate_identity, context.scope_identity
                    )
                    if (
                        tuple(r.reviewer for r in self.reviews) != selected
                        or not self._remember_findings()
                    ):
                        raise FleetPlanInvalid("Incomplete or repeated review history")
                    if self.goal is not None:
                        assert self.progress is not None
                        self.proposal = require_goal_proposal(self.reviews, self.progress)
                        if self.proposal != decision.goal_proposal:
                            raise FleetPlanInvalid("Goal proposal changed during recovery")
                    self.review_run_id = detail.run.fleet_run_id
                else:
                    records = [
                        obs.record
                        for step in steps
                        for obs in step.observations
                        if isinstance(obs, AgentReviewObservation)
                    ]
                    if len(records) != 1 or not isinstance(records[0], AgentAdjudicationRecord):
                        raise FleetPlanInvalid("Missing adjudication history")
                    self._accept_adjudication(records[0], detail.run.fleet_run_id)
            if (
                campaign_successor(
                    self.phase,
                    implement_first=self.implement_first,
                    reviews=self.reviews,
                    baseline_satisfied=bool(
                        self.goal and index == 0 and self.progress and not self.progress.unmet
                    ),
                )
                != decision.next_phase
            ):
                raise FleetPlanInvalid("Committed phase differs from the accepted transition")
            self.phase, selected = decision.next_phase, decision.next_step_ids
        if (candidate, scope) != (self.candidate_identity, self.scope_identity):
            raise FleetPlanInvalid("Current source differs from the committed campaign candidate")
        self.plan = self._select_phase()
        if tuple(step.step_id for step in self.plan.steps) != selected:
            raise FleetPlanInvalid("Recovered selection differs from the committed Steps")
        if len(decisions) < len(details):
            # A settled child still awaiting its decision must match its actual
            # admission. Earlier Runs can have the original context without limits.
            pending = details[-1].run.target
            assert isinstance(pending, FleetPlanTarget) and pending.agent_repair is not None
            if self.plan.plan_id != pending.plan.plan_id:
                self.bind_admission(pending.agent_repair)
                if self.plan.plan_id != pending.plan.plan_id:
                    raise FleetPlanInvalid("Recovered phase differs from the original admission")

    def advance(self, detail: FleetRunDetail) -> Stop | None:
        self.regression_recovery = None
        recovery: AgentRegressionRecovery | None = None
        if (
            getattr(getattr(detail.run, "failure", None), "code", None)
            == "OPERATION_DEADLINE_EXPIRED"
        ):
            return Stop.TIMED_OUT
        if detail.outcome.value == "CANCELLED":
            return Stop.CANCELLED
        for operation in detail.operations:
            evidence = getattr(operation.evidence, "plan", None)
            for step in evidence.steps if evidence is not None else ():
                if step.settlement.outcome == "TIMED_OUT":
                    return Stop.TIMED_OUT
                if step.settlement.outcome == "CANCELLED":
                    return Stop.CANCELLED

        try:
            steps = completed_phase_steps(detail, self.plan)
        except FleetPlanInvalid:
            if self.phase == "regression":
                recovery = regression_recovery(detail)
                if recovery is None:
                    return Stop.REGRESSION_FAILED
                if (
                    not isinstance(detail.run.target, FleetPlanTarget)
                    or detail.run.target.plan.plan_id != self.plan.plan_id
                    or recovery.candidate_identity != self.candidate_identity
                    or recovery.scope_identity != self.scope_identity
                ):
                    raise FleetPlanInvalid(
                        "regression recovery differs from its admitted candidate"
                    ) from None
                self.regression_feedback = regression_feedback_context(detail, recovery)
                steps = ()
            else:
                return {
                    "implementation": Stop.APPLY_FAILED,
                    "review": Stop.REVIEW_INCOMPLETE,
                    "adjudicate": Stop.ADJUDICATION_INCOMPLETE,
                    "repair": Stop.APPLY_FAILED,
                    "regression": Stop.REGRESSION_FAILED,
                    "verification": Stop.VERIFICATION_FAILED,
                }[self.phase]
        baseline_satisfied = False
        if self.phase == "verification" and missing_verification_outputs(
            steps, self.verification_outputs
        ):
            self.message = "Missing required verification output evidence"
            return Stop.VERIFICATION_FAILED
        if self.phase == "review":
            try:
                self.reviews = phase_reviews(steps, self.candidate_identity, self.scope_identity)
                for record in self.reviews:
                    record.verify(self.handoffs[record.reviewer], record.reviewer)
            except FleetPlanInvalid as exc:
                self.message = str(exc)
                return Stop.REVIEW_INCOMPLETE
            self._recapture(require_unchanged=True)
            if self.goal is not None:
                assert self.progress is not None
                try:
                    self.proposal = require_goal_proposal(self.reviews, self.progress)
                except FleetPlanInvalid as exc:
                    self.message = str(exc)
                    return Stop.REVIEW_INCOMPLETE
            self.review_run_id = detail.run.fleet_run_id
            if self.proposal and self.proposal.action == "ask":
                self.message = self.proposal.question or ""
                return Stop.DECISION_REQUIRED
            if not self._remember_findings():
                return Stop.NO_PROGRESS
        elif self.phase == "adjudicate":
            observations = [
                o for o in steps[0].observations if isinstance(o, AgentReviewObservation)
            ]
            if len(observations) != 1 or not isinstance(
                observations[0].record, AgentAdjudicationRecord
            ):
                return Stop.ADJUDICATION_INCOMPLETE
            try:
                self._accept_adjudication(observations[0].record, detail.run.fleet_run_id)
            except FleetPlanInvalid as exc:
                self.message = str(exc)
                return Stop.ADJUDICATION_INCOMPLETE
            if self.diagnosis is None:
                return Stop.NO_PROGRESS
            self._recapture(require_unchanged=True)
        elif self.phase in {"implementation", "repair"}:
            candidate = self._recapture(require_unchanged=False)
            if self.phase == "repair" and candidate in self.history:
                return Stop.NO_PROGRESS
            self.history.add(candidate)
            self.regression_feedback = None
        elif self.phase == "regression":
            self._recapture(require_unchanged=True)
            if recovery is None:
                self.regression_feedback = None
            baseline = self.goal is not None and self.progress is None
            if self.goal is not None:
                self.progress = measured_progress(self.goal, self.progress, detail)
                if self.progress.stalled_attempts >= self.goal.policy.max_stalled_attempts:
                    self.message = "No verified gain. Reconsider the unmet checks or write scope."
                    return Stop.NO_PROGRESS
            if not baseline:
                self.review_pass += 1
            self.reviews = ()
            self.adjudication = None
            self.diagnosis = None
            baseline_satisfied = bool(baseline and self.progress and not self.progress.unmet)
        else:
            self._recapture(require_unchanged=True)
        try:
            successor = campaign_successor(
                self.phase,
                implement_first=self.implement_first,
                reviews=self.reviews,
                baseline_satisfied=baseline_satisfied,
            )
        except FleetPlanInvalid as exc:
            self.message = str(exc)
            return Stop.REVIEW_INCOMPLETE
        if successor is None:
            return Stop.CONVERGED
        if successor == "verification" and self.regression_feedback is not None:
            return Stop.REGRESSION_FAILED
        if successor == "adjudicate" and self.review_pass >= self.passes:
            return Stop.ATTEMPTS_EXHAUSTED
        self.phase = successor
        try:
            self.plan = self._select_phase()
        except FleetPlanInvalid as exc:
            self.message = str(exc)
            return Stop.FEEDBACK_UNAVAILABLE
        self.regression_recovery = recovery
        return None
