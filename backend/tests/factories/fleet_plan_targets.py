from __future__ import annotations

import shutil
from pathlib import Path

from oh_goon.core.execution_lock_identity import build_execution_lock
from oh_goon.core.models.execution_identity import ExecutionIdentity
from oh_goon.core.models.fleet_plan import ResolvedFleetPlan
from oh_goon.core.models.goon_plan_source import FleetPlanSource, PlanFileSource
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from oh_goon.services.fleet_plans import generate_execution_lock


def copy_locked_standard_atomic(repository: Path) -> None:
    """Bind the example to the implementation that will execute this fixture."""
    source = Path(__file__).resolve().parents[3] / "examples/standard-atomic"
    shutil.copytree(source, repository)
    generate_execution_lock(
        FleetPlanResolver(),
        repository / "goon.yml",
        extensions_path=None,
        inputs=None,
        output=None,
    )


def structural_execution_identity(plan: ResolvedFleetPlan) -> ExecutionIdentity:
    """Build consistent identity for model-only tests that do not claim lock verification."""
    return ExecutionIdentity(digest=build_execution_lock(plan).digest)


def structural_fleet_plan_target(
    plan: ResolvedFleetPlan,
    *,
    source: FleetPlanSource | None = None,
) -> FleetPlanTarget:
    """Construct a consistent target only for model/projection tests below execution."""
    return FleetPlanTarget(
        kind="fleet_plan",
        plan=plan,
        source=source
        or PlanFileSource(
            sha256=(plan.configuration.root_source_sha256 if plan.configuration else None)
            or "0" * 64
        ),
        identity=structural_execution_identity(plan),
    )
