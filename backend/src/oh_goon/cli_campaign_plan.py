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

        record_path = acceptance_record_path(args.plan_file)
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if not isinstance(record, dict) or record.get("digest") != digest:
            record = {
                "plan_id": plan.plan_id,
                "revision": plan.revision,
                "digest": digest,
                "accepted_at": datetime.now(UTC).isoformat(),
                "phases": [],
            }
        accepted_phases: list[str] = list(record.get("phases", []))
        phase_id = getattr(args, "phase", None)
        if phase_id is None:
            accepted_phases = [phase.id for phase in plan.phases]
        else:
            phase = next((p for p in plan.phases if p.id == phase_id), None)
            if phase is None:
                print(f"Unknown phase {phase_id}")
                return 2
            missing = [dep for dep in phase.depends_on if dep not in accepted_phases]
            if missing:
                print(f"Phase {phase_id} depends on unaccepted phases: {', '.join(missing)}")
                return 2
            if phase_id not in accepted_phases:
                accepted_phases.append(phase_id)
        record["phases"] = accepted_phases
        record_path.write_text(
            json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"Accepted {plan.plan_id} revision {plan.revision} phases: {', '.join(accepted_phases)}"
        )
        return 0
    if args.plan_command == "verify":
        phase = next((p for p in plan.phases if p.id == args.phase), None)
        if phase is None:
            print(f"Unknown phase {args.phase}")
            return 2
        try:
            record = json.loads(acceptance_record_path(args.plan_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        accepted_phases = record.get("phases", []) if isinstance(record, dict) else []
        if record.get("digest") != digest or args.phase not in accepted_phases:
            print(f"Phase {args.phase} is not accepted for this revision")
            return 2
        missing = [dep for dep in phase.depends_on if dep not in accepted_phases]
        if missing:
            print(f"Phase {args.phase} depends on unaccepted phases: {', '.join(missing)}")
            return 2
        # Final qualification is a campaign boundary: every other
        # phase must be accepted first.
        if phase.verification_scope == "final" and any(
            other.id not in accepted_phases for other in plan.phases if other.id != phase.id
        ):
            print("Final qualification requires every other phase accepted")
            return 2
        # Escalation above the declared scope requires justification.
        scope_rank = {"task": 0, "milestone": 1, "iteration": 2, "integration": 3, "final": 4}
        requested = getattr(args, "level", None)
        if requested and scope_rank.get(requested, -1) > scope_rank[phase.verification_scope]:
            if not getattr(args, "justification", None):
                print(
                    f"Escalation to {requested} exceeds declared scope "
                    f"{phase.verification_scope}; --justification required"
                )
                return 2
        from datetime import UTC, datetime

        from oh_goon.core.models.implementation_plan import phase_digest

        evidence = {
            "plan_id": plan.plan_id,
            "revision": plan.revision,
            "digest": digest,
            "phase": phase.id,
            "phase_digest": phase_digest(phase),
            "scope": phase.verification_scope,
            "checks": [check.model_dump(mode="json") for check in phase.verification_checks],
            "status": "admitted",
            "recorded_at": datetime.now(UTC).isoformat(),
            "justification": getattr(args, "justification", None),
        }
        evidence_path = args.plan_file.with_name(f"{args.plan_file.stem}.verification.json")
        try:
            stored = json.loads(evidence_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        stored[phase.id] = evidence
        evidence_path.write_text(
            json.dumps(stored, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(evidence, sort_keys=True))
        return 0
    if args.plan_command == "status":
        try:
            record = json.loads(acceptance_record_path(args.plan_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        try:
            evidence = json.loads(
                args.plan_file.with_name(f"{args.plan_file.stem}.verification.json").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, ValueError):
            evidence = {}
        accepted_phases = record.get("phases", []) if isinstance(record, dict) else []
        from oh_goon.core.models.implementation_plan import phase_digest

        rows = []
        for phase in plan.phases:
            phase_evidence = evidence.get(phase.id) if isinstance(evidence, dict) else None
            if phase.id not in accepted_phases:
                applicability = "unaccepted"
            elif not isinstance(phase_evidence, dict):
                applicability = "missing"
            elif phase_evidence.get("phase_digest") != phase_digest(phase):
                applicability = "stale"
            else:
                applicability = "current"
            rows.append(
                {
                    "phase": phase.id,
                    "scope": phase.verification_scope,
                    "accepted": phase.id in accepted_phases,
                    "evidence": applicability,
                }
            )
        if args.as_json:
            print(
                json.dumps(
                    {"plan_id": plan.plan_id, "revision": plan.revision, "phases": rows},
                    sort_keys=True,
                )
            )
        else:
            for row in rows:
                print(
                    f"{row['phase']} scope={row['scope']} accepted={row['accepted']} evidence={row['evidence']}"
                )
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
