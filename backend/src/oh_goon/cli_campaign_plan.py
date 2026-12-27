"""Present implementation declarations and committed campaign decisions."""

from __future__ import annotations

import argparse
import json

from oh_goon.core.models.implementation_plan import (
    implementation_plan_digest,
)
from oh_goon.core.projections.agent_campaign import project_implementation_progress
from oh_goon.services.fleet_run_control_plane import FleetRunControlPlane
from oh_goon.services.run_configuration import load_implementation_plan


def run_campaign_plan_command(
    args: argparse.Namespace, runs: FleetRunControlPlane | None = None
) -> int:
    plan = load_implementation_plan(args.plan_file)
    digest = implementation_plan_digest(plan)
    if (
        args.plan_command == "status"
        or getattr(args, "require_accepted", False)
        or getattr(args, "phase", None)
    ):
        requested = getattr(args, "phase", None)
        report = (
            runs.implementation_progress(plan, args.campaign_id, requested=requested)
            if runs is not None
            else project_implementation_progress(plan, {}, requested=requested)
        )
        if args.as_json:
            print(json.dumps(report, sort_keys=True))
        else:
            for row in report["phases"]:
                print(f"{row['phase']} {row['state']} campaign={row.get('campaign_id', 'unbound')}")
        return 0 if args.plan_command == "status" or report["accepted"] else 2
    if args.plan_command == "review":
        findings = plan.verification_gaps()
        if args.as_json:
            print(
                json.dumps(
                    {
                        "plan_id": plan.plan_id,
                        "revision": plan.revision,
                        "digest": digest,
                        "findings": findings,
                    },
                    sort_keys=True,
                )
            )
        elif findings:
            for finding in findings:
                print(f"REVIEW: {finding}")
        else:
            print(
                f"Plan {plan.plan_id} revision {plan.revision} has complete verification declarations"
            )
        return 2 if findings else 0
    if args.plan_command == "validate":
        if args.as_json:
            print(
                json.dumps(
                    {
                        "plan_id": plan.plan_id,
                        "revision": plan.revision,
                        "digest": digest,
                        "valid": True,
                    }
                )
            )
            return 0
        print(f"Plan {plan.plan_id} revision {plan.revision} ({plan.kind}) is valid")
        print(f"Digest: {digest}")
        print(
            f"Requirements: {len(plan.requirements)} · "
            f"Phases: {len(plan.phases)} · "
            f"Tasks: {sum(len(phase.tasks) for phase in plan.phases)}"
        )
        return 0
    if args.as_json:
        print(json.dumps({**plan.model_dump(mode="json"), "digest": digest}, sort_keys=True))
        return 0
    print(f"{plan.kind.capitalize()} plan {plan.plan_id} · revision {plan.revision}")
    print(f"Objective: {plan.objective}")
    print(f"Digest: {digest}")
    if plan.supersedes is not None:
        print(f"Supersedes revision {plan.supersedes}")
    for phase in plan.phases:
        dependencies = f" · requires {', '.join(phase.depends_on)}" if phase.depends_on else ""
        print(
            f"\n{phase.id} — {phase.title} "
            f"({len(phase.tasks)} tasks{dependencies}, limit {phase.timeout_seconds:g}s, "
            f"verification: {phase.verification_scope} "
            f"[{', '.join(f'{c.kind}:{c.name}' for c in phase.verification_checks)}])"
        )
        for task in phase.tasks:
            execution = f" [{task.execution.kind}:{task.execution.name}]" if task.execution else ""
            print(f"  {task.id} — {task.title}{execution} ({', '.join(task.requirement_ids)})")
    print(
        f"\nCoverage: {len(plan.requirements)}/{len(plan.requirements)} requirements planned "
        "(planned coverage does not establish verified implementation)"
    )
    return 0
