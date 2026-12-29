"""Original execution-lock authoring, without requiring Fleet runtime startup.

Both entrypoints use FleetPlanService's original single source-graph/lock writer.
No other writer, digest policy, or authorization path is introduced here.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

from oh_goon.cli_agent_providers import agent_connection_from_args
from oh_goon.cli_plan_inputs import plan_inputs
from oh_goon.core.errors import FleetDomainError
from oh_goon.core.models.execution_lock_models import ExecutionLock
from oh_goon.core.models.fleet_plan_composition import PlanInputValue
from oh_goon.runtime.goon_templates import GoonTemplateStore
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver
from oh_goon.services.fleet_plans import generate_execution_lock


def run_lock_with_owner(
    args: argparse.Namespace,
    lock_owner: Callable[..., ExecutionLock],
) -> int:
    """Present one original lock-writer result; never independently write a lock."""
    try:
        lock = lock_owner(args.plan, inputs=plan_inputs(args), output=args.output)
    except (FleetDomainError, OSError, UnicodeError, ValueError) as exc:
        if hasattr(args, "_run_configuration"):
            from oh_goon.core.plan_validation_diagnostics import safe_plan_diagnostic

            failure_report = dict(safe_plan_diagnostic(exc))
            registration = getattr(args, "_target_registration", None)
            if registration is not None:
                failure_report["target_registration"] = registration
            if getattr(args, "as_json", False):
                print(json.dumps(failure_report, ensure_ascii=False))
            else:
                from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic

                print_safe_plan_diagnostic(exc, as_json=False)
                if registration is not None:
                    print("Target registration retained: " + json.dumps(registration))
        else:
            print(str(exc))
        return 2
    blind_snapshot = None
    if getattr(args, "blind_snapshot", None) is not None:
        from oh_goon.cli_blind_snapshot import (
            blind_snapshot_report,
            prepare_blind_snapshot_for_args,
        )

        try:
            blind_snapshot = blind_snapshot_report(prepare_blind_snapshot_for_args(args))
        except (FleetDomainError, OSError, UnicodeError, ValueError) as exc:
            if hasattr(args, "_run_configuration"):
                from oh_goon.cli_plan_diagnostics import print_safe_plan_diagnostic

                print_safe_plan_diagnostic(exc, as_json=bool(getattr(args, "as_json", False)))
            else:
                print(str(exc))
            return 2
    destination = args.output or (args.plan.parent / "goon.lock")
    if getattr(args, "as_json", False):
        report: dict[str, object] = {
            "schema": "oh-goon.workflow-prepare/v1",
            "status": "prepared",
            "lock_path": str(destination),
            "execution_digest": lock.digest,
            "target_registration": getattr(args, "_target_registration", None),
        }
        if blind_snapshot is not None:
            report["blind_snapshot"] = blind_snapshot
        print(json.dumps(report, ensure_ascii=False))
        return 0
    print(f"Generated: {destination}")
    print(f"Execution digest: {lock.digest}")
    if blind_snapshot is not None:
        print(f"Blind snapshot: {blind_snapshot['destination']}")
        print(f"Blind snapshot digest: {blind_snapshot['snapshot_digest']}")
        print(f"Candidate identity: {blind_snapshot['candidate_identity']}")
    registration = getattr(args, "_target_registration", None)
    if registration is not None:
        print("Target registration: " + json.dumps(registration))
    return 0


def run_stateless_lock(args: argparse.Namespace) -> int:
    """Skip app DB/Fleet initialization, not the original atomic lock writer."""

    def write_selected_lock(
        plan: Path,
        *,
        inputs: dict[str, PlanInputValue] | None,
        output: Path | None,
    ) -> ExecutionLock:
        # Keep selection failures inside the same bounded CLI presentation as
        # publication failures, while permitting explicit early composition.
        return prepare_stateless_lock(args)(plan, inputs=inputs, output=output)

    return run_lock_with_owner(args, write_selected_lock)


def generate_stateless_lock(
    args: argparse.Namespace, *, lock_owner: Callable[..., ExecutionLock] | None = None
) -> ExecutionLock:
    """Compose the same original lock owner without CLI presentation."""
    owner = lock_owner if lock_owner is not None else prepare_stateless_lock(args)
    return owner(args.plan, inputs=plan_inputs(args), output=args.output)


def prepare_stateless_lock(args: argparse.Namespace) -> Callable[..., ExecutionLock]:
    """Resolve native selection once, before registration or lock publication."""
    selected = bool(
        args.agent_repository_root
        or args.agent_skill_root
        or args.allow_agent_acceptance
        or args.native_agent
    )
    native, git = None, None
    if args.native_agent is not None:
        from oh_goon.cli_ai import native_plan_selection

        native, _, git = native_plan_selection(args)
    resolver = FleetPlanResolver(goon_templates=GoonTemplateStore(), git_service=git)

    def canonical_lock(
        plan: Path,
        *,
        inputs: dict[str, PlanInputValue] | None,
        output: Path | None,
    ) -> ExecutionLock:
        if getattr(args, "blind_snapshot", None) is not None and not selected:
            from oh_goon.core.errors import FleetPlanInvalid

            raise FleetPlanInvalid(
                "--blind-snapshot requires an agent source capture; "
                "select an agent workflow whose repository is captured during preparation"
            )
        if (
            hasattr(args, "_run_configuration")
            and not args._run_configuration.application_target
            and not args._run_configuration.registered
        ):
            from oh_goon.core.errors import RunConfigurationInvalid

            raise RunConfigurationInvalid(
                "Execution-lock authoring requires the selected registered target",
                diagnostic_code="CONFIG_TARGET_UNAVAILABLE",
                fields=("target.repository",),
            )
        if not selected:
            return generate_execution_lock(
                resolver,
                plan,
                extensions_path=None,
                inputs=inputs,
                output=output,
                external_artifacts=args._run_configuration.snapshot.external_artifacts()
                if hasattr(args, "_run_configuration")
                else (),
                caller_input_file=args._run_configuration.snapshot.authority()
                if hasattr(args, "_run_configuration")
                else None,
                source_graph=getattr(args, "_source_graph", None),
                repository=args._run_configuration.resolution_repository
                if hasattr(args, "_run_configuration")
                else None,
            )
        if (
            args.agent_repository_root is None
            or args.agent_skill_root is None
            or not args.allow_agent_acceptance
        ):
            from oh_goon.core.errors import FleetPlanInvalid

            raise FleetPlanInvalid(
                "Agent lock requires both authorized source roots and acceptance"
            )

        from oh_goon.services.execution_lock_persistence import (
            LOCK_FILE_NAME,
            load_execution_lock,
            write_execution_lock,
        )

        destination = output or (plan.parent / LOCK_FILE_NAME)
        existing = load_execution_lock(destination) if destination.exists() else None
        resolved, handoffs, _ = resolver.resolve_frozen_agents(
            plan,
            inputs=inputs or {},
            repository_root=args.agent_repository_root,
            skill_root=args.agent_skill_root,
            allowed_acceptance=tuple(args.allow_agent_acceptance),
            connection=(lambda: agent_connection_from_args(args)) if native is None else None,
            native_agent=native,
            repository=args._run_configuration.repository.path
            if hasattr(args, "_run_configuration")
            else args.native_workspace
            if native is not None
            else None,
            git_service=git,
            locked_skills=existing.skill_sources if existing else None,
            update_skills=args.update_skills,
            blind_snapshot=getattr(args, "blind_snapshot", None) is not None,
            require_review_phases=bool(args.review_passes),
            source_graph=getattr(args, "_source_graph", None),
        )
        args._blind_snapshot_capture = next(iter(handoffs.values())).source
        if native is not None or hasattr(args, "_run_configuration"):
            captured = args._blind_snapshot_capture
            repository = (
                args.agent_repository_root / captured.repository_reference.removeprefix("local:")
            ).resolve(strict=True)
            expected_repository = (
                args._run_configuration.repository.path
                if hasattr(args, "_run_configuration")
                else args.native_workspace
            )
            if expected_repository.exists():
                # `repository` is resolved; compare like with like so a
                # symlinked target path cannot fail containment spuriously.
                expected_repository = expected_repository.resolve(strict=True)
            if repository != expected_repository and not repository.is_relative_to(
                expected_repository
            ):
                # Scoped evidence may select a contained subdirectory of
                # the target; capture containment is proven per occurrence
                # during resolution. A scope outside the target is refused.
                from oh_goon.core.errors import FleetPlanInvalid

                raise FleetPlanInvalid(
                    "Captured Agent repository differs from the explicitly selected target"
                )
        from oh_goon.core.execution_lock_identity import build_execution_lock

        lock = build_execution_lock(
            resolved,
            external_artifacts=args._run_configuration.snapshot.external_artifacts()
            if hasattr(args, "_run_configuration")
            else (),
            blind_snapshot=getattr(args, "blind_snapshot", None) is not None,
        )
        if hasattr(args, "_run_configuration"):
            args._run_configuration.snapshot.require_fresh()
        write_execution_lock(destination, lock)
        return lock

    return canonical_lock
