"""Inspect and rebind interrupted phased repairs using the original Fleet evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from oh_goon.core.agent_campaign_settlement import completed_phase_steps, regression_recovery
from oh_goon.core.agent_goal_progress import goal_stalled
from oh_goon.core.agent_goal_settlement import goal_history_error
from oh_goon.core.agent_provider_failover import provider_failure_can_resume, provider_route_error
from oh_goon.core.diagnostic_redaction import redact_diagnostic_text
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.execution_lock_identity import sha256_digest
from oh_goon.core.game_tape_pi_session import is_private_pi_step
from oh_goon.core.models.agent_repair import (
    AgentCampaignDecision,
    AgentCampaignIntent,
    AgentCampaignPhase,
    AgentCampaignReadback,
)
from oh_goon.core.models.caller_input_file import CallerInputFileIdentity
from oh_goon.core.models.execution_lock_models import ExecutionLock
from oh_goon.core.models.fleet_plan import (
    ResolvedAgentStep,
    ResolvedNativeAgentWorkload,
    ResolvedProviderAgentWorkload,
)
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.scheduling import SchedulingPriority
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.product_identity import repository_subject_instance_id
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority

if TYPE_CHECKING:
    from oh_goon.services.fleet_plan_repair import AgentReviewRepairCampaign


@dataclass(frozen=True, slots=True)
class RepairRecoveryInspection:
    """A read-only next step. It conveys neither ownership nor execution permission."""

    action: Literal["admit", "decide", "observe", "blocked", "terminal", "paused"]
    reason: str
    next_phase: str | None
    remaining_runs: int


def inspect_recovery(
    retained: AgentCampaignReadback,
    details: tuple[FleetRunDetail, ...],
    *,
    approved: bool,
    now: datetime,
) -> RepairRecoveryInspection:
    intent = retained.intent
    if intent is None:
        raise FleetPlanInvalid("Repair campaign intent is missing")
    phases = retained.phases
    remaining = intent.maximum_runs - len(phases)

    def blocked(reason: str) -> RepairRecoveryInspection:
        return RepairRecoveryInspection("blocked", reason, None, remaining)

    terminal = retained.terminal_decision
    if terminal is not None and terminal.stop_reason is not None:
        return RepairRecoveryInspection("terminal", terminal.stop_reason.value, None, remaining)
    if not approved:
        return blocked("Campaign was not approved for automatic recovery")
    if retained.supervision_stop_revision is not None:
        return blocked(
            "Supervision stopped. Inspect the original Runs and request a fresh approval."
        )
    control = retained.controls[-1] if retained.controls else None
    if control and control.action == "cancel":
        return blocked("Campaign cancellation is recorded. Inspect the original Run for cleanup.")
    if not retained.complete or len(details) != len(phases) or remaining < 0:
        return blocked("Campaign evidence is incomplete")
    if now >= intent.deadline_at:
        return blocked("Campaign deadline has expired")
    for phase, detail in zip(phases, details, strict=True):
        target = detail.run.target
        if (
            detail.run.fleet_run_id != phase.fleet_run_id
            or not isinstance(target, FleetPlanTarget)
            or target.agent_repair != phase.context
            or target.execution_digest != phase.execution_digest
            or len(detail.run.targets) != 1
            or detail.run.targets[0].repository_id != intent.repository_id
        ):
            return blocked("Campaign Run differs from its admitted authority")
        if route_error := provider_route_error(retained, target):
            return blocked(route_error)
        if not detail.run.status.terminal:
            return RepairRecoveryInspection(
                "observe", "Original Run has no terminal receipt", phase.context.phase, remaining
            )
        if detail.outcome.value == "CANCELLED":
            return blocked("Campaign Run was cancelled")
        if regression_recovery(detail) is None and not provider_failure_can_resume(
            retained, detail
        ):
            try:
                completed_phase_steps(detail, target.plan)
            except FleetPlanInvalid:
                return blocked("Campaign Run lacks verified settlement or eligible regression")
    last = retained.records[-1].fact
    if intent.goal is not None:
        if error := goal_history_error(retained, details):
            return blocked(error)
        latest = next(
            (
                row.fact.goal_progress
                for row in reversed(retained.records)
                if isinstance(row.fact, AgentCampaignDecision) and row.fact.goal_progress
            ),
            None,
        )
        if (
            isinstance(last, AgentCampaignDecision)
            and latest
            and goal_stalled(intent.goal, latest, now)
        ):
            return RepairRecoveryInspection(
                "decide", "No progress within the approved limit. Record the stop.", None, remaining
            )
    if isinstance(last, AgentCampaignPhase):
        if last.context.phase in {"repair", "implementation"} and not provider_failure_can_resume(
            retained, details[-1]
        ):
            # The proposal and successful apply do not prove the bytes now on disk.
            return blocked("Applied repair lacks a committed post-edit candidate identity")
        return RepairRecoveryInspection(
            "decide", "Evaluate the original settled Run", last.context.phase, remaining
        )
    if not remaining:
        return blocked("Campaign Run budget is exhausted")
    phase_name = last.initial_phase if isinstance(last, AgentCampaignIntent) else last.next_phase
    if control and control.action == "pause":
        return RepairRecoveryInspection(
            "paused", "Resume the original campaign before another admission", phase_name, remaining
        )
    return RepairRecoveryInspection("admit", "Revalidate before admission", phase_name, remaining)


def supervised_preview(
    campaign: AgentReviewRepairCampaign,
) -> tuple[str | None, str | None, tuple[str, ...]]:
    """Keep approved, bounded task and route labels available before the first Agent Run."""
    from oh_goon.integrations.fleet_plan_secret_redaction import redact_host_secret_text

    step = next(s for s in campaign.original.steps if isinstance(s, ResolvedAgentStep))
    summary = None
    if step.task_summary and not is_private_pi_step(step):
        summary = redact_diagnostic_text(redact_host_secret_text(step, step.task_summary))[:256]
    if campaign.native_routes:
        return (
            summary,
            step.task_sha256,
            tuple(route.profile.native_model or "" for route in campaign.native_routes),
        )
    routes = campaign.provider_connections
    if not routes:
        if isinstance(step.workload, ResolvedProviderAgentWorkload):
            routes = (step.workload.connection,)
        elif isinstance(step.workload, ResolvedNativeAgentWorkload):
            native = step.workload.native_agent
            if native.connection is None:
                label: str = native.agent
                if native.profile.native_model is not None:
                    label = (
                        native.profile.native_model
                        if native.agent == "opencode"
                        else f"{native.agent}:{native.profile.native_model}"
                    )
                return summary, step.task_sha256, (label,)
            routes = (native.connection,)
    labels = tuple(redact_diagnostic_text(f"{r.provider_name}:{r.profile}")[:144] for r in routes)
    return summary, step.task_sha256, labels


def recovery_digest(
    campaign: AgentReviewRepairCampaign,
    *,
    repository: Path,
    lock: ExecutionLock,
    caller: CallerInputFileIdentity | None,
    priority: SchedulingPriority,
    repository_goon: bool,
    approved_routes: tuple[str, ...] | None = None,
) -> str:
    """Bind the immutable parts of a repair across authorized candidate edits.

    The Journal already binds the original lock, limits and each candidate. Preserve
    the rest of the handoff source identity even when the repository bytes change.
    Only this digest is retained, never configuration bytes or credential values.
    """
    routes = campaign.provider_routes if approved_routes is None else approved_routes
    root = repository.resolve(strict=True)
    # A Git checkout can acquire new top-level entries during an authorized apply.
    # Otherwise require the stricter ordinary subject identity, including root ctime.
    subject = (
        RepositoryWorkspaceAuthority.receiving_checkout_identity(root)
        if (root / ".git").is_dir()
        else repository_subject_instance_id(root)
    )
    return sha256_digest(
        {
            "contract": "oh-goon.supervised-repair/v1",
            "subject": subject,
            "original_lock": lock.model_dump(mode="json"),
            "configuration": campaign.frozen_configuration(),
            **(
                {"goal": campaign.goal.model_dump(mode="json")} if campaign.goal is not None else {}
            ),
            **({"provider_routes": routes} if routes else {}),
            "caller": caller.model_dump(mode="json") if caller else None,
            "priority": priority.value,
            "repository_goon": repository_goon,
            "sources": {
                key: (
                    handoff.source.plan_source_sha256,
                    handoff.source.plan_graph_identity,
                    handoff.source.acceptance_profile,
                    handoff.source.repository_reference,
                    handoff.source.authored_skill_reference,
                    handoff.source.resolved_skill_reference,
                    handoff.source.skill.content_identity,
                    handoff.owner_source_sha256,
                    handoff.requested_effects.model_dump(mode="json"),
                )
                for key, handoff in campaign.handoffs.items()
            },
        }
    ).removeprefix("sha256:")
