"""Read-only campaign plan inspection: validate and show, never execute."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from oh_goon.core.errors import InvalidRequest
from oh_goon.core.models.implementation_plan import (
    ImplementationPlan,
    implementation_plan_digest,
)


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys."""


def _construct_mapping(loader: _StrictLoader, node: yaml.MappingNode) -> dict[str, object]:
    mapping: dict[str, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in mapping:
            raise ValueError(f"duplicate key in plan file: {key!r}")
        mapping[key] = loader.construct_object(value_node)
    return mapping


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_implementation_plan(path: Path) -> ImplementationPlan:
    """Load and strictly validate one plan file; no state is written."""
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        raise InvalidRequest(f"Plan file is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise InvalidRequest("Plan file must contain a YAML mapping")
    try:
        return ImplementationPlan.model_validate(raw)
    except Exception as exc:
        raise InvalidRequest(f"Plan failed validation: {exc}") from exc


def review_plan_quality(plan: ImplementationPlan) -> list[str]:
    """Semantic quality review: structural validity does not imply a
    milestone is bounded or independently verifiable."""
    findings: list[str] = []
    for phase in plan.phases:
        if len(phase.tasks) > 8:
            findings.append(
                f"phase {phase.id} has {len(phase.tasks)} tasks; split into smaller milestones"
            )
        lowered = phase.verification.lower()
        if not any(
            token in lowered
            for token in (
                "pass",
                "fail",
                "test",
                "evidence",
                "recorded",
                "digest",
                "exit",
                "timeline",
                "run",
            )
        ):
            findings.append(
                f"phase {phase.id} verification is not measurable: {phase.verification!r}"
            )
        if not phase.scope:
            findings.append(f"phase {phase.id} declares no scope boundary")
        if phase.timeout_seconds > 14400:
            findings.append(f"phase {phase.id} budget exceeds 4 hours ({phase.timeout_seconds:g}s)")
    return findings


def acceptance_record_path(plan_file: Path) -> Path:
    return plan_file.with_name(f"{plan_file.stem}.acceptance.json")


def run_campaign_plan_command(args: argparse.Namespace) -> int:
    plan = load_implementation_plan(args.plan_file)
    digest = implementation_plan_digest(plan)
    if args.plan_command == "accept":
        from datetime import UTC, datetime

        record = {
            "plan_id": plan.plan_id,
            "revision": plan.revision,
            "digest": digest,
            "accepted_at": datetime.now(UTC).isoformat(),
        }
        acceptance_record_path(args.plan_file).write_text(
            json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        print(f"Accepted {plan.plan_id} revision {plan.revision} ({digest})")
        return 0
    if args.plan_command == "review":
        findings = review_plan_quality(plan)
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
            print(f"Plan {plan.plan_id} revision {plan.revision} passes quality review")
        return 2 if findings else 0
    if args.plan_command == "validate":
        if getattr(args, "require_accepted", False):
            try:
                record = json.loads(acceptance_record_path(args.plan_file).read_text())
            except (OSError, ValueError):
                record = None
            if (
                not isinstance(record, dict)
                or record.get("plan_id") != plan.plan_id
                or record.get("revision") != plan.revision
                or record.get("digest") != digest
            ):
                print(
                    f"Plan {plan.plan_id} revision {plan.revision} is not accepted; "
                    "run 'campaign plan accept' after independent review"
                )
                return 2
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
            f"({len(phase.tasks)} tasks{dependencies}, limit {phase.timeout_seconds:g}s)"
        )
        for task in phase.tasks:
            execution = f" [{task.execution.kind}:{task.execution.name}]" if task.execution else ""
            print(f"  {task.id} — {task.title}{execution} ({', '.join(task.requirement_ids)})")
    print(
        f"\nCoverage: {len(plan.requirements)}/{len(plan.requirements)} requirements planned "
        "(planned coverage does not establish verified implementation)"
    )
    return 0
