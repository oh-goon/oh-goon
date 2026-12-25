"""Read-only campaign plan inspection: validate and show, never execute."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from oh_goon.core.errors import InvalidRequest
from oh_goon.core.models.implementation_plan import (
    ImplementationPlan,
    PlanPhase,
    implementation_plan_digest,
    phase_digest,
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


def verification_evidence_path(plan_file: Path) -> Path:
    return plan_file.with_name(f"{plan_file.stem}.verification.json")


def _load_json_object(path: Path) -> dict:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _evidence_is_current(phase: PlanPhase, evidence: object) -> bool:
    """Phase-digest applicability: an entry is current only when it was
    admitted for this exact phase declaration. Plan-digest changes in
    sibling phases do not stale a phase's evidence."""
    return isinstance(evidence, dict) and evidence.get("phase_digest") == phase_digest(phase)


def _missing_verification_inputs(phase: PlanPhase) -> list[str]:
    """Declared inputs absent from the phase's declared scope."""
    scope = set(phase.scope)
    return [name for name in phase.verification_inputs if name not in scope]


def _unaccounted_verification_outputs(phase: PlanPhase, evidence: object) -> list[str]:
    """Declared outputs not recorded in the evidence admission.

    Only an admission carrying `verification_outputs` accounts for a
    declared output; a current phase-digest entry alone does not, so
    output-contract failures surface at acceptance instead of passing
    silently on digest currency.
    """
    if not phase.verification_outputs:
        return []
    if not isinstance(evidence, dict):
        return list(phase.verification_outputs)
    recorded = evidence.get("verification_outputs")
    if not isinstance(recorded, list):
        return list(phase.verification_outputs)
    accounted = {name for name in recorded if isinstance(name, str)}
    return [name for name in phase.verification_outputs if name not in accounted]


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
        evidence = _load_json_object(verification_evidence_path(args.plan_file))

        def _is_current(phase: PlanPhase) -> bool:
            return _evidence_is_current(phase, evidence.get(phase.id))

        phase_id = getattr(args, "phase", None)
        if phase_id is None:
            # Accept-all is atomic: every phase must be backed by current
            # phase-digest evidence, including phases already recorded.
            unbacked = [phase.id for phase in plan.phases if not _is_current(phase)]
            if unbacked:
                print(
                    "Phases lack current phase-digest verification evidence: "
                    f"{', '.join(unbacked)}; run 'campaign plan verify --phase <phase>' "
                    "before acceptance"
                )
                return 2
            unaccounted = [
                (phase.id, _unaccounted_verification_outputs(phase, evidence.get(phase.id)))
                for phase in plan.phases
            ]
            unaccounted = [(phase_id, names) for phase_id, names in unaccounted if names]
            if unaccounted:
                print(
                    "Declared verification outputs not accounted in current evidence: "
                    + "; ".join(
                        f"{phase_id}: {', '.join(names)}" for phase_id, names in unaccounted
                    )
                    + "; run 'campaign plan verify --phase <phase>' before acceptance"
                )
                return 2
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
            # Acceptance is gated on current evidence: a missing or stale
            # entry refuses, including re-acceptance of a recorded phase
            # whose evidence has since gone stale. A recorded phase with
            # current evidence re-accepts idempotently.
            if not _is_current(phase):
                print(
                    f"Phase {phase_id} has no current phase-digest verification "
                    f"evidence; run 'campaign plan verify --phase {phase_id}' "
                    "before acceptance"
                )
                return 2
            unaccounted_outputs = _unaccounted_verification_outputs(phase, evidence.get(phase_id))
            if unaccounted_outputs:
                print(
                    f"Phase {phase_id} declared verification outputs not accounted "
                    f"in current evidence: {', '.join(unaccounted_outputs)}; "
                    f"run 'campaign plan verify --phase {phase_id}' before acceptance"
                )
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
        record = _load_json_object(acceptance_record_path(args.plan_file))
        # Evidence admission precedes acceptance: `verify` admits the
        # phase's declared checks so `accept` can then be gated on
        # current phase-digest evidence. Only dependencies and final
        # qualification still require prior acceptance.
        accepted_phases = (
            record.get("phases", []) if record.get("digest") == digest else []
        )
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
        # Declared verification inputs must be present in the phase
        # scope before any evidence is admitted; a missing input is a
        # refusal, not an admission that later passes silently.
        missing_inputs = _missing_verification_inputs(phase)
        if missing_inputs:
            print(
                f"Phase {args.phase} verification inputs not present in phase "
                f"scope: {', '.join(missing_inputs)}"
            )
            return 2
        from datetime import UTC, datetime

        # Admission only: this records that the declared checks may be
        # run; it does not execute them, so it is evidence-admitted,
        # not verified. Acceptance (and therefore `verified`) still
        # requires a separate, evidence-gated `accept`.
        evidence = {
            "plan_id": plan.plan_id,
            "revision": plan.revision,
            "digest": digest,
            "phase": phase.id,
            "phase_digest": phase_digest(phase),
            "scope": phase.verification_scope,
            "checks": [check.model_dump(mode="json") for check in phase.verification_checks],
            "verification_inputs": list(phase.verification_inputs),
            "verification_outputs": list(phase.verification_outputs),
            "status": "admitted",
            "recorded_at": datetime.now(UTC).isoformat(),
            "justification": getattr(args, "justification", None),
        }
        evidence_path = verification_evidence_path(args.plan_file)
        stored = _load_json_object(evidence_path)
        stored[phase.id] = evidence
        evidence_path.write_text(
            json.dumps(stored, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(evidence, sort_keys=True))
        return 0
    if args.plan_command == "status":
        record = _load_json_object(acceptance_record_path(args.plan_file))
        evidence = _load_json_object(verification_evidence_path(args.plan_file))
        accepted_phases = record.get("phases", [])

        rows = []
        for phase in plan.phases:
            phase_evidence = evidence.get(phase.id)
            accepted = phase.id in accepted_phases
            # Acceptance, evidence admission and verification are
            # distinct: `verify` only admits evidence, `accept` is
            # gated on current evidence, and a phase is `verified`
            # only when both hold for the current phase declaration.
            # A recorded acceptance without current evidence is
            # `accepted` but not `verified`; current evidence without
            # acceptance is `evidence-admitted` but not `verified`.
            evidence_admitted = _evidence_is_current(phase, phase_evidence)
            verified = accepted and evidence_admitted
            if not accepted:
                applicability = "unaccepted"
            elif not isinstance(phase_evidence, dict):
                applicability = "missing"
            elif not evidence_admitted:
                applicability = "stale"
            else:
                applicability = "current"
            if verified:
                state = "verified"
            elif accepted:
                state = "accepted"
            elif evidence_admitted:
                state = "evidence-admitted"
            else:
                state = "unaccepted"
            rows.append(
                {
                    "phase": phase.id,
                    "scope": phase.verification_scope,
                    "accepted": accepted,
                    "evidence": applicability,
                    "evidence_admitted": evidence_admitted,
                    "verified": verified,
                    "state": state,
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
                    f"{row['phase']} scope={row['scope']} accepted={row['accepted']} "
                    f"evidence={row['evidence']} state={row['state']} "
                    f"evidence_admitted={row['evidence_admitted']} verified={row['verified']}"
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
                    "run 'campaign plan verify' then 'campaign plan accept' "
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
