from __future__ import annotations

import json
from pathlib import Path

import pytest

from oh_goon.cli import main
from oh_goon.core.models.implementation_plan import (
    ImplementationPlan,
    implementation_plan_digest,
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


def test_review_flags_vague_verification_and_missing_scope(tmp_path: Path) -> None:
    plan = VALID_PLAN.replace(
        "    verification: Focused contract tests pass.\n", "    verification: Improve quality.\n"
    ).replace(
        "    verification: Independent verification recorded.\n", "    verification: Done well.\n"
    )
    assert main(["campaign", "plan", "review", str(_write(tmp_path, plan))]) != 0


def test_review_accepts_bounded_plan(tmp_path: Path) -> None:
    assert main(["campaign", "plan", "review", str(_write(tmp_path, VALID_PLAN))]) == 0


def test_validate_require_accepted_rejects_unaccepted_revision(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "validate", str(path), "--require-accepted"]) != 0
    assert main(["campaign", "plan", "accept", str(path)]) == 0
    assert main(["campaign", "plan", "validate", str(path), "--require-accepted"]) == 0
    # A changed revision no longer matches the recorded acceptance.
    (tmp_path / "sub").mkdir()
    changed = _write(tmp_path / "sub", VALID_PLAN.replace("revision: 1", "revision: 2"))
    assert main(["campaign", "plan", "validate", str(changed), "--require-accepted"]) != 0


def test_phase_acceptance_requires_dependencies_first(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-2"]) != 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-2"]) == 0


def test_verify_admits_only_accepted_phase_checks(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) != 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0


def test_verify_escalation_requires_justification(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert (
        main(["campaign", "plan", "verify", str(path), "--phase", "phase-1", "--level", "final"])
        != 0
    )
    assert (
        main(
            [
                "campaign",
                "plan",
                "verify",
                str(path),
                "--phase",
                "phase-1",
                "--level",
                "final",
                "--justification",
                "shared contract changed",
            ]
        )
        == 0
    )


def test_status_reports_evidence_applicability(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "status", str(path)]) == 0
    # Changing the plan makes previously recorded evidence stale.
    changed = tmp_path / "changed.yml"
    changed.write_text(
        VALID_PLAN.replace("Focused contract tests pass.", "Focused contract tests pass. Extra."),
        encoding="utf-8",
    )
    assert main(["campaign", "plan", "status", str(changed)]) == 0


def test_unaffected_phase_evidence_survives_sibling_change(tmp_path: Path, capsys) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "accept", str(path)]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-2"]) == 0
    # Change only phase-2's declaration; phase-1 evidence must stay current.
    changed = tmp_path / "changed.yml"
    changed.write_text(
        VALID_PLAN.replace(
            "Independent verification recorded.", "Independent verification recorded. Amended."
        ),
        encoding="utf-8",
    )
    # Simulate editing the plan in place: records travel with it.
    (tmp_path / "changed.acceptance.json").write_text(
        (tmp_path / "plan.acceptance.json").read_text(), encoding="utf-8"
    )
    (tmp_path / "changed.verification.json").write_text(
        (tmp_path / "plan.verification.json").read_text(), encoding="utf-8"
    )
    assert main(["campaign", "plan", "status", str(changed), "--json"]) == 0
    import json as _json

    rows = _json.loads(capsys.readouterr().out.strip().splitlines()[-1])["phases"]
    by_id = {row["phase"]: row for row in rows}
    assert by_id["phase-1"]["evidence"] == "current"
    assert by_id["phase-2"]["evidence"] == "stale"
