"""Structured implementation and repair plans.

A plan is a revisioned planning artifact that selects existing
executable Plans and Goons for its phases. It is not an executable
Plan and grants no admission, execution, or result authority.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from oh_goon.core.models.base import ImmutableModel


class PlanRequirement(ImmutableModel):
    id: str = Field(min_length=1, max_length=80)
    statement: str = Field(min_length=1, max_length=2000)
    acceptance: str = Field(min_length=1, max_length=2000)


class PlanTaskExecution(ImmutableModel):
    """One existing executable selection for a task."""

    kind: Literal["plan", "goon"] = Field(min_length=1)
    name: str = Field(min_length=1, max_length=240)


class PlanTask(ImmutableModel):
    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=240)
    requirement_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    execution: PlanTaskExecution | None = None
    acceptance: str = Field(min_length=1, max_length=2000)


class PlanPhase(ImmutableModel):
    """One bounded, independently verifiable milestone."""

    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=240)
    owner: str = Field(min_length=1, max_length=120)
    depends_on: tuple[str, ...] = Field(default=(), max_length=16)
    tasks: tuple[PlanTask, ...] = Field(min_length=1, max_length=64)
    timeout_seconds: float = Field(gt=0, le=86400, allow_inf_nan=False)
    verification: str = Field(min_length=1, max_length=2000)
    # Declared verification scope: milestone verification is distinct
    # from iteration review and final qualification. Checks reference
    # existing executable Plans/Goons; they are never redefined at
    # execution time.
    verification_scope: Literal["task", "milestone", "iteration", "integration", "final"] = (
        "milestone"
    )
    verification_checks: tuple[PlanTaskExecution, ...] = Field(default=(), max_length=32)
    # Declarative verification contract: names only. `verify` checks
    # inputs against `scope` and records outputs in the evidence
    # admission; `accept` checks outputs against current evidence.
    # Membership is enforced by the campaign-plan owner, not here.
    verification_inputs: tuple[str, ...] = Field(default=(), max_length=32)
    verification_outputs: tuple[str, ...] = Field(default=(), max_length=32)
    scope: tuple[str, ...] = Field(default=(), max_length=32)
    non_scope: tuple[str, ...] = Field(default=(), max_length=32)
    stop_conditions: tuple[str, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def validate_verification_declaration(self) -> PlanPhase:
        if self.verification_scope in ("milestone", "integration", "final") and not (
            self.verification_checks
        ):
            raise ValueError(
                f"phase {self.id} with {self.verification_scope} verification "
                "requires declared checks"
            )
        for field_name in ("verification_inputs", "verification_outputs"):
            names = getattr(self, field_name)
            if any(not name.strip() for name in names):
                raise ValueError(
                    f"phase {self.id} {field_name} must name non-empty verification entries"
                )
            if len(set(names)) != len(names):
                raise ValueError(f"phase {self.id} {field_name} must not repeat names")
        return self


class ImplementationPlan(ImmutableModel):
    """Revisioned planning artifact; never executed directly."""

    schema_version: Literal["oh-goon.implementation-plan/v1"] = "oh-goon.implementation-plan/v1"
    kind: Literal["implementation", "repair"] = "implementation"
    plan_id: str = Field(min_length=1, max_length=160)
    revision: int = Field(strict=True, ge=1, le=100)
    supersedes: int | None = Field(default=None, ge=1, le=100)
    objective: str = Field(min_length=1, max_length=2000)
    requirements: tuple[PlanRequirement, ...] = Field(min_length=1, max_length=64)
    phases: tuple[PlanPhase, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def validate_plan(self) -> ImplementationPlan:
        if self.supersedes is not None and self.supersedes >= self.revision:
            raise ValueError("supersedes must name an earlier revision")
        requirement_ids = [requirement.id for requirement in self.requirements]
        if len(set(requirement_ids)) != len(requirement_ids):
            raise ValueError("requirement IDs must be unique")
        phase_ids = [phase.id for phase in self.phases]
        if len(set(phase_ids)) != len(phase_ids):
            raise ValueError("phase IDs must be unique")
        task_ids = [task.id for phase in self.phases for task in phase.tasks]
        if len(set(task_ids)) != len(task_ids):
            raise ValueError("task IDs must be unique")
        known_phases = set(phase_ids)
        for index, phase in enumerate(self.phases):
            if phase.id in phase.depends_on:
                raise ValueError(f"phase {phase.id} depends on itself")
            for dependency in phase.depends_on:
                if dependency not in known_phases:
                    raise ValueError(f"phase {phase.id} depends on unknown phase {dependency}")
                if dependency not in phase_ids[:index]:
                    raise ValueError(
                        f"phase {phase.id} depends on later phase {dependency}; "
                        "dependencies must be earlier phases"
                    )
        # Dependency graph must be acyclic (Kahn's algorithm).
        remaining = {phase.id: set(phase.depends_on) for phase in self.phases}
        while remaining:
            ready = [phase_id for phase_id, deps in remaining.items() if not deps]
            if not ready:
                raise ValueError("phase dependencies contain a cycle")
            for phase_id in ready:
                del remaining[phase_id]
                for deps in remaining.values():
                    deps.discard(phase_id)
        covered: set[str] = set()
        for phase in self.phases:
            for task in phase.tasks:
                for requirement_id in task.requirement_ids:
                    if requirement_id not in set(requirement_ids):
                        raise ValueError(
                            f"task {task.id} references unknown requirement {requirement_id}"
                        )
                    covered.add(requirement_id)
        uncovered = set(requirement_ids) - covered
        if uncovered:
            raise ValueError(f"requirements without any task: {sorted(uncovered)}")
        return self


def implementation_plan_digest(plan: ImplementationPlan) -> str:
    """Canonical revision identity over plan content."""
    encoded = json.dumps(
        plan.model_dump(mode="json", exclude_computed_fields=True),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def phase_digest(phase: PlanPhase) -> str:
    """Identity of one phase's verification declaration.

    Evidence applicability is phase-scoped and dependency-accurate:
    only the fields that determine what verification means for this
    phase (its checks, scope, inputs, outputs and verification
    statement) participate. Titles, budgets, task wording and
    unrelated model additions do not stale recorded evidence, and
    changing one phase never invalidates another phase's evidence.
    """
    projection = {
        "id": phase.id,
        "verification": phase.verification,
        "verification_scope": phase.verification_scope,
        "verification_checks": [
            check.model_dump(mode="json") for check in phase.verification_checks
        ],
        "verification_inputs": list(phase.verification_inputs),
        "verification_outputs": list(phase.verification_outputs),
        # Task acceptance criteria determine what counts as verified;
        # task titles and budgets do not.
        "tasks": [
            {
                "id": task.id,
                "requirement_ids": list(task.requirement_ids),
                "acceptance": task.acceptance,
            }
            for task in phase.tasks
        ],
    }
    encoded = json.dumps(
        projection,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"
