from __future__ import annotations

import json
from pathlib import Path

import pytest

from oh_goon.cli import main
from oh_goon.core.models.implementation_plan import (
    ImplementationPlan,
    implementation_plan_digest,
    phase_digest,
)

VALID_PLAN = """
schema_version: oh-goon.implementation-plan/v1
kind: implementation
plan_id: example-campaign
revision: 1
objective: Deliver the example campaign.
requirements:
  - id: R1
    statement: First requirement.
    acceptance: Evidence A.
  - id: R2
    statement: Second requirement.
    acceptance: Evidence B.
phases:
  - id: phase-1
    title: Contract hardening
    owner: backend contract owner
    verification: Focused contract tests pass.
    verification_checks:
      - {kind: plan, name: agents/agentic-review-repair-loop}
    scope: [contract tests]
    tasks:
      - id: T1
        title: Harden the contract
        requirement_ids: [R1]
        execution: {kind: plan, name: agents/agentic-review-repair-loop}
        acceptance: Tests pass.
    timeout_seconds: 3600
  - id: phase-2
    title: Verification
    owner: independent verification
    verification: Independent verification recorded.
    verification_checks:
      - {kind: plan, name: agents/agentic-review-repair-loop}
    scope: [verification evidence]
    depends_on: [phase-1]
    tasks:
      - id: T2
        title: Verify
        requirement_ids: [R1, R2]
        acceptance: Independent verification recorded.
    timeout_seconds: 1800
"""


def test_phase_digest_ignores_non_verification_changes() -> None:
    """A03: title and budget edits must not stale phase evidence;
    verification declaration edits must."""
    from oh_goon.core.models.implementation_plan import PlanPhase, phase_digest

    phase = PlanPhase.model_validate(
        {
            "id": "phase-1",
            "title": "Contract hardening",
            "owner": "backend contract owner",
            "verification": "Focused contract tests pass.",
            "verification_checks": [{"kind": "plan", "name": "agents/native-coding"}],
            "scope": ["contract tests"],
            "timeout_seconds": 3600,
            "tasks": [
                {
                    "id": "T1",
                    "title": "Harden the contract",
                    "requirement_ids": ["R1"],
                    "acceptance": "Tests pass.",
                }
            ],
        }
    )
    base = phase_digest(phase)
    assert (
        phase_digest(phase.model_copy(update={"title": "Renamed", "timeout_seconds": 7200.0}))
        == base
    )
    assert phase_digest(phase.model_copy(update={"verification_checks": ()})) != base
    assert phase_digest(phase.model_copy(update={"verification": "Different checks."})) != base
    # B03 mutation matrix: acceptance, inputs and outputs invalidate;
    # changed dependencies invalidate only the dependent phase.
    task = phase.tasks[0]
    assert (
        phase_digest(
            phase.model_copy(
                update={"tasks": (task.model_copy(update={"acceptance": "Stricter."}),)}
            )
        )
        != base
    )
    assert phase_digest(phase.model_copy(update={"verification_inputs": ("candidate",)})) != base
    assert phase_digest(phase.model_copy(update={"verification_outputs": ("evidence",)})) != base
    assert (
        phase_digest(phase.model_copy(update={"depends_on": ("other",), "owner": "someone else"}))
        != base
    )
    assert phase_digest(phase.model_copy(update={"scope": ("other",)})) != base


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plan.yml"
    path.write_text(text, encoding="utf-8")
    return path


def test_validate_accepts_valid_plan_and_reports_digest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, VALID_PLAN))]) == 0
    out = capsys.readouterr().out
    assert "revision 1 (implementation) is valid" in out
    assert "Digest: sha256:" in out
    assert "Requirements: 2 · Phases: 2 · Tasks: 2" in out


def test_show_renders_phases_and_coverage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["campaign", "plan", "show", str(_write(tmp_path, VALID_PLAN))]) == 0
    out = capsys.readouterr().out
    assert "phase-1 — Contract hardening" in out
    assert "requires phase-1" in out
    assert "Coverage: 2/2 requirements planned" in out
    assert "does not establish verified implementation" in out


def test_show_json_includes_digest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["campaign", "plan", "show", str(_write(tmp_path, VALID_PLAN)), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["plan_id"] == "example-campaign"
    assert payload["digest"].startswith("sha256:")


@pytest.mark.parametrize(
    "mutation,pattern",
    [
        ("  - id: R2\n", "requirements without any task"),
        ("depends_on: [phase-1]\n", "depends on unknown phase"),
        ("supersedes: 1\n", "supersedes must name an earlier revision"),
    ],
)
def test_validate_rejects_structural_defects(tmp_path: Path, mutation: str, pattern: str) -> None:
    text = VALID_PLAN.replace("revision: 1", "revision: 2" + mutation, 1)
    if "depends_on" in mutation:
        text = VALID_PLAN.replace("depends_on: [phase-1]", "depends_on: [phase-9]")
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, text))]) != 0


def test_validate_rejects_duplicate_keys_and_cycles(tmp_path: Path) -> None:
    assert (
        main(["campaign", "plan", "validate", str(_write(tmp_path, VALID_PLAN + "plan_id: dup\n"))])
        != 0
    )
    cyclic = VALID_PLAN.replace(
        "  - id: phase-2", "  - id: phase-2\n    depends_on: [phase-1]"
    ).replace("depends_on: [phase-1]", "depends_on: [phase-2]", 1)
    cyclic = cyclic.replace("  - id: phase-1\n", "  - id: phase-1\n    depends_on: [phase-2]\n", 1)
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, cyclic))]) != 0


def test_digest_is_deterministic() -> None:
    plan = ImplementationPlan.model_validate(__import__("yaml").safe_load(VALID_PLAN))
    assert implementation_plan_digest(plan) == implementation_plan_digest(plan)


def test_validate_rejects_phase_without_owner(tmp_path: Path) -> None:
    plan = VALID_PLAN.replace("    owner: backend contract owner\n", "")
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, plan))]) != 0


def test_validate_rejects_phase_without_verification(tmp_path: Path) -> None:
    plan = VALID_PLAN.replace("    verification: Focused contract tests pass.\n", "")
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, plan))]) != 0


def test_validate_rejects_forward_dependency(tmp_path: Path) -> None:
    plan = VALID_PLAN.replace("depends_on: [phase-1]", "depends_on: [phase-2]")
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, plan))]) != 0


def test_review_flags_missing_scope(tmp_path: Path) -> None:
    plan = VALID_PLAN.replace("    scope: [contract tests]", "    scope: []")
    assert main(["campaign", "plan", "review", str(_write(tmp_path, plan))]) != 0


def test_review_accepts_bounded_plan(tmp_path: Path) -> None:
    assert main(["campaign", "plan", "review", str(_write(tmp_path, VALID_PLAN))]) == 0


def test_declarations_cannot_create_or_replace_campaign_evidence(tmp_path, capsys):
    path = _write(tmp_path, VALID_PLAN)
    plan = ImplementationPlan.model_validate(__import__("yaml").safe_load(VALID_PLAN))
    for suffix, data in (
        (
            "acceptance",
            {
                "digest": implementation_plan_digest(plan),
                "plan_id": plan.plan_id,
                "revision": 1,
                "phases": ["phase-1"],
            },
        ),
        (
            "verification",
            {"phase-1": {"phase_digest": phase_digest(plan.phases[0]), "status": "admitted"}},
        ),
    ):
        path.with_suffix("." + suffix + ".json").write_text(json.dumps(data))
    assert main(["campaign", "plan", "status", str(path), "--json"]) == 0
    assert not any(row["verified"] for row in json.loads(capsys.readouterr().out)["phases"])
    assert main(["campaign", "plan", "validate", str(path), "--require-accepted"]) != 0


def test_verification_contract_defaults_to_empty() -> None:
    plan = ImplementationPlan.model_validate(__import__("yaml").safe_load(VALID_PLAN))
    assert all(phase.verification_inputs == () for phase in plan.phases)
    assert all(phase.verification_outputs == () for phase in plan.phases)


def test_validate_rejects_duplicate_or_blank_verification_names(tmp_path: Path) -> None:
    duplicate = VALID_PLAN.replace(
        "    scope: [contract tests]\n",
        "    scope: [contract tests]\n    verification_inputs: [contract tests, contract tests]\n",
    )
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, duplicate))]) != 0
    blank = VALID_PLAN.replace(
        "    scope: [contract tests]\n",
        '    scope: [contract tests]\n    verification_outputs: [""]\n',
    )
    assert main(["campaign", "plan", "validate", str(_write(tmp_path, blank))]) != 0


def test_milestone_depends_on_actual_prior_decisions_and_relevant_requirements():
    import yaml

    from oh_goon.core.errors import FleetPlanInvalid
    from oh_goon.core.models.implementation_plan import milestone_binding

    plan = ImplementationPlan.model_validate(yaml.safe_load(VALID_PLAN))
    first, second = plan.phases
    with pytest.raises(FleetPlanInvalid):
        milestone_binding(plan, second, {})
    before = milestone_binding(plan, second, {"phase-1": "one"})
    assert before != milestone_binding(plan, second, {"phase-1": "two"})
    changed = plan.model_copy(
        update={
            "requirements": (
                plan.requirements[0].model_copy(update={"acceptance": "Stronger checks"}),
                plan.requirements[1],
            )
        }
    )
    assert before != milestone_binding(changed, second, {"phase-1": "one"})
    assert milestone_binding(plan, first, {}) == milestone_binding(
        plan.model_copy(
            update={"phases": (first, second.model_copy(update={"verification": "New check"}))}
        ),
        first,
        {},
    )
    with pytest.raises(FleetPlanInvalid):
        milestone_binding(plan, first.model_copy(update={"verification_inputs": ("missing",)}), {})
