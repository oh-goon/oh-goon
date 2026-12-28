"""Validate phase membership on the existing resolved Goon graph."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.fleet_plan import (
    AgentPlanStep,
    AgentResultRole,
    CommandPlanStep,
    CompiledGoonImportStep,
    DependencyInventoryPlanStep,
    PlanStep,
    ResolvedAgentStep,
    ResolvedPlanStep,
)

if TYPE_CHECKING:
    from oh_goon.core.models.fleet_plan import ResolvedFleetPlan

REVIEW_PHASE_ROLES: dict[str, AgentResultRole] = {
    "review": "review",
    "adjudicate": "adjudication",
    "repair": "proposal",
}
PROVIDER_HARNESSES: dict[AgentResultRole, str] = {
    "review": "provider-review",
    "adjudication": "provider-adjudicate",
    "proposal": "provider-proposal",
}

IMPLEMENTATION_PHASES = ("implementation", "verification", "review")
PHASES = ("review", "adjudicate", "repair", "regression", "verification")


def campaign_order(*, implement_first: bool) -> tuple[str, ...]:
    """The same phase order governs authored membership, advancement and settlement."""
    return IMPLEMENTATION_PHASES if implement_first else PHASES


def agent_phase_role(step: PlanStep | ResolvedPlanStep) -> AgentResultRole | None:
    """Native author role and historical provider harnesses share one phase meaning."""
    if not isinstance(step, (AgentPlanStep, ResolvedAgentStep)):
        return None
    if isinstance(step, ResolvedAgentStep):
        if step.workload.harness == "native":
            return step.workload.role
        harness: str = step.workload.harness
    elif step.harness in {"native", "selected"}:
        return step.role
    else:
        harness = step.harness
    return next((role for role, name in PROVIDER_HARNESSES.items() if name == harness), None)


def retry_safe_agent_step(step: object) -> bool:
    """Only physically confined read-only roles can repeat a native attempt."""
    if not isinstance(step, ResolvedAgentStep):
        return False
    workload = step.workload
    if workload.harness != "native":
        return False
    native = workload.native_agent
    return (
        workload.role in REVIEW_PHASE_ROLES.values()
        and native.session is None
        and not native.interactive
        and native.profile.backend == "bubblewrap"
    )


def agent_review_phases(plan: ResolvedFleetPlan) -> dict[str, tuple[str, ...]]:
    labeled = [edge for edge in plan.imports if edge.phase is not None]
    if not labeled:
        return {}
    owners = {}
    for edge in labeled:
        assert edge.phase is not None
        for step_id in edge.step_ids:
            if step_id in owners:
                raise FleetPlanInvalid(
                    "Agent phases overlap; label an import or its children, not both"
                )
            owners[step_id] = edge.phase
    return validate_agent_phase_steps({step.step_id: step for step in plan.steps}, owners)


def require_native_verification_step(phase: str, step: PlanStep | ResolvedPlanStep) -> None:
    """Keep authoring and replacement admission on the same verification boundary."""
    if isinstance(step, (AgentPlanStep, ResolvedAgentStep)):
        raise FleetPlanInvalid(f"{phase} requires native verification Steps")
    if isinstance(step, DependencyInventoryPlanStep):
        raise FleetPlanInvalid(
            f"{phase} requires native verification; dependency_inventory is an in-process observation"
        )


def validate_agent_phase_steps(
    steps: Mapping[str, PlanStep | ResolvedPlanStep], owners: Mapping[str, str]
) -> dict[str, tuple[str, ...]]:
    """Apply the same phase/role policy before capture and after full resolution."""
    implementation = "implementation" in owners.values()
    phases = campaign_order(implement_first=implementation)
    selected: dict[str, list[str]] = {phase: [] for phase in phases}
    for step_id, phase in owners.items():
        if phase not in selected:
            raise FleetPlanInvalid("Cannot mix implementation and repair phase selections")
        selected[phase].append(step_id)
    if set(owners) != set(steps) or any(not ids for ids in selected.values()):
        raise FleetPlanInvalid("Agent loop requires complete " + ", ".join(phases) + " phases")
    order = [phases.index(owners[step_id]) for step_id in steps]
    if order != sorted(order):
        raise FleetPlanInvalid("Agent phases must follow " + ", ".join(phases) + " order")
    for phase, role in (
        ("review", REVIEW_PHASE_ROLES["review"]),
        ("adjudicate", REVIEW_PHASE_ROLES["adjudicate"]),
        ("implementation", "report"),
    ):
        if any(agent_phase_role(steps[item]) != role for item in selected.get(phase, ())):
            raise FleetPlanInvalid(f"{phase} phase requires {role} Agent Steps")
    if implementation:
        if len(selected["implementation"]) != 1:
            raise FleetPlanInvalid("implementation requires one scoped writable Agent")
        writer = steps[selected["implementation"][0]]
        if isinstance(writer, AgentPlanStep) and (
            writer.harness != "native" or writer.requested_effects.repository_access != "write"
        ):
            raise FleetPlanInvalid("implementation requires a writable native Agent")
    else:
        if len(selected["adjudicate"]) != 1:
            raise FleetPlanInvalid("adjudicate phase requires exactly one Agent Step")
        repair = [steps[item] for item in selected["repair"]]
        if (
            len(repair) != 2
            or agent_phase_role(repair[0]) != REVIEW_PHASE_ROLES["repair"]
            or repair[1].kind != "command"
        ):
            raise FleetPlanInvalid(
                "repair phase requires one read-only proposal Agent followed by native batch apply"
            )
    for phase in ("regression", "verification"):
        for item in selected.get(phase, ()):
            require_native_verification_step(phase, steps[item])
    for step_id, step in steps.items():
        assert not isinstance(step, CompiledGoonImportStep)
        if isinstance(step, AgentPlanStep):
            invalid = step.when is not None
        else:
            invalid = (
                step.when is not None
                or (step.retry.max_attempts != 1 and not retry_safe_agent_step(step))
                or step.lifecycle.value != "normal"
                or (
                    step.on_failure.value != "stop"
                    and not (
                        owners[step_id] == "regression"
                        and isinstance(step, CommandPlanStep)
                        and step.regression_failure is not None
                    )
                )
                or step.workspace.publish
                or step.cache.publish
            )
        if invalid:
            raise FleetPlanInvalid(
                "Agent loop phases require unconditional Steps with native stop-on-failure and safe retries"
            )
    return {phase: tuple(ids) for phase, ids in selected.items()}
