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

PHASES = ("review", "adjudicate", "repair", "regression", "verification")


def agent_phase_role(step: PlanStep | ResolvedPlanStep) -> AgentResultRole | None:
    """Native author role and historical provider harnesses share one phase meaning."""
    if not isinstance(step, (AgentPlanStep, ResolvedAgentStep)):
        return None
    if isinstance(step, ResolvedAgentStep):
        if step.workload.harness == "native":
            return step.workload.role
        harness: str = step.workload.harness
    elif step.harness == "native":
        return step.role
    else:
        harness = step.harness
    roles: dict[str, AgentResultRole] = {
        "provider-review": "review",
        "provider-adjudicate": "adjudication",
        "provider-proposal": "proposal",
    }
    return roles.get(harness)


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
    selected: dict[str, list[str]] = {phase: [] for phase in PHASES}
    for step_id, phase in owners.items():
        selected[phase].append(step_id)
    if set(owners) != set(steps) or any(not ids for ids in selected.values()):
        raise FleetPlanInvalid(
            "Agent loop requires complete review, adjudicate, repair, regression and verification phases"
        )
    order = [PHASES.index(owners[step_id]) for step_id in steps]
    if order != sorted(order):
        raise FleetPlanInvalid(
            "Agent phases must follow review, adjudicate, repair, regression, verification order"
        )
    for phase in ("review", "adjudicate"):
        expected = "review" if phase == "review" else "adjudication"
        if any(agent_phase_role(steps[item]) != expected for item in selected[phase]):
            raise FleetPlanInvalid(f"{phase} phase requires read-only {expected} Agent Steps")
    if len(selected["adjudicate"]) != 1:
        raise FleetPlanInvalid("adjudicate phase requires exactly one Agent Step")
    repair = [steps[item] for item in selected["repair"]]
    if len(repair) != 2 or agent_phase_role(repair[0]) != "proposal" or repair[1].kind != "command":
        raise FleetPlanInvalid(
            "repair phase requires one read-only proposal Agent followed by native batch apply"
        )
    for phase in ("regression", "verification"):
        for item in selected[phase]:
            require_native_verification_step(phase, steps[item])
    for step_id, step in steps.items():
        assert not isinstance(step, CompiledGoonImportStep)
        if isinstance(step, AgentPlanStep):
            # Authored Agent intent has no retry/lifecycle/cache/workspace fields;
            # the existing resolver owns those fixed execution facts.
            invalid = step.when is not None
        else:
            invalid = (
                step.when is not None
                or step.retry.max_attempts != 1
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
                "Agent loop phases require unconditional single-attempt Steps with native stop-on-failure"
            )
    return {phase: tuple(ids) for phase, ids in selected.items()}
