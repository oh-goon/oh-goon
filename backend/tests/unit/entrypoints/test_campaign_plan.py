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
    assert phase_digest(phase.model_copy(update={"title": "Renamed", "timeout_seconds": 7200.0})) == base
    assert phase_digest(phase.model_copy(update={"verification_checks": ()})) != base
    assert phase_digest(phase.model_copy(update={"verification": "Different checks."})) != base
    # B03 mutation matrix: acceptance, inputs and outputs invalidate;
    # dependency and owner metadata do not.
    task = phase.tasks[0]
    assert phase_digest(
        phase.model_copy(update={"tasks": (task.model_copy(update={"acceptance": "Stricter."}),)})
    ) != base
    assert phase_digest(phase.model_copy(update={"verification_inputs": ("candidate",)})) != base
    assert phase_digest(phase.model_copy(update={"verification_outputs": ("evidence",)})) != base
    assert phase_digest(phase.model_copy(update={"depends_on": ("other",), "owner": "someone else"})) == base


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plan.yml"
    path.write_text(text, encoding="utf-8")
    return path


def _phase_digest_for(text: str, phase_id: str) -> str:
    plan = ImplementationPlan.model_validate(__import__("yaml").safe_load(text))
    return phase_digest(next(phase for phase in plan.phases if phase.id == phase_id))


def _status_rows(capsys: pytest.CaptureFixture[str], path: Path) -> dict[str, dict]:
    assert main(["campaign", "plan", "status", str(path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    return {row["phase"]: row for row in payload["phases"]}


def _seed_evidence(path: Path, phase_id: str, digest_value: str) -> None:
    evidence_path = path.with_name(f"{path.stem}.verification.json")
    stored = json.loads(evidence_path.read_text(encoding="utf-8")) if evidence_path.exists() else {}
    stored[phase_id] = {"phase": phase_id, "phase_digest": digest_value}
    evidence_path.write_text(json.dumps(stored, sort_keys=True, indent=2) + "\n", encoding="utf-8")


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
    # Evidence admission precedes acceptance, dependencies first.
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-2"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-2"]) == 0
    assert main(["campaign", "plan", "validate", str(path), "--require-accepted"]) == 0
    # A changed revision no longer matches the recorded acceptance.
    (tmp_path / "sub").mkdir()
    changed = _write(tmp_path / "sub", VALID_PLAN.replace("revision: 1", "revision: 2"))
    assert main(["campaign", "plan", "validate", str(changed), "--require-accepted"]) != 0


def test_phase_acceptance_requires_dependencies_first(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-2"]) != 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-2"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-2"]) == 0


def test_verify_admits_evidence_before_acceptance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, VALID_PLAN)
    # Admission does not require acceptance, but it is not acceptance:
    # the phase is evidence-admitted, not verified, until `accept`.
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    rows = _status_rows(capsys, path)
    assert rows["phase-1"]["accepted"] is False
    assert rows["phase-1"]["evidence_admitted"] is True
    assert rows["phase-1"]["verified"] is False
    assert rows["phase-1"]["state"] == "evidence-admitted"
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    rows = _status_rows(capsys, path)
    assert rows["phase-1"]["accepted"] is True
    assert rows["phase-1"]["verified"] is True
    assert rows["phase-1"]["state"] == "verified"


def test_verify_escalation_requires_justification(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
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


def test_status_reports_evidence_applicability(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    rows = _status_rows(capsys, path)
    assert rows["phase-1"]["evidence"] == "current"
    assert rows["phase-1"]["verified"] is True
    assert rows["phase-2"]["state"] == "unaccepted"
    # Changing the plan makes previously recorded evidence stale, so
    # the recorded acceptance is no longer verified.
    changed = tmp_path / "changed.yml"
    changed.write_text(
        VALID_PLAN.replace("Focused contract tests pass.", "Focused contract tests pass. Extra."),
        encoding="utf-8",
    )
    (tmp_path / "changed.acceptance.json").write_text(
        (tmp_path / "plan.acceptance.json").read_text(), encoding="utf-8"
    )
    (tmp_path / "changed.verification.json").write_text(
        (tmp_path / "plan.verification.json").read_text(), encoding="utf-8"
    )
    rows = _status_rows(capsys, changed)
    assert rows["phase-1"]["accepted"] is True
    assert rows["phase-1"]["evidence"] == "stale"
    assert rows["phase-1"]["evidence_admitted"] is False
    assert rows["phase-1"]["verified"] is False
    assert rows["phase-1"]["state"] == "accepted"


def test_unaffected_phase_evidence_survives_sibling_change(tmp_path: Path, capsys) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-2"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-2"]) == 0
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
    assert by_id["phase-1"]["verified"] is True
    assert by_id["phase-2"]["evidence"] == "stale"
    assert by_id["phase-2"]["accepted"] is True
    assert by_id["phase-2"]["verified"] is False


def test_accept_refuses_phase_without_evidence(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) != 0
    assert not (tmp_path / "plan.acceptance.json").exists()


def test_accept_refuses_phase_with_stale_evidence(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    _seed_evidence(path, "phase-1", "sha256:" + "0" * 64)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) != 0
    assert not (tmp_path / "plan.acceptance.json").exists()


def test_accept_with_current_phase_digest_evidence_succeeds_and_reaccepts(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, VALID_PLAN)
    # A minimal entry keyed only by the current phase digest is enough:
    # applicability is phase-scoped, not plan-digest scoped.
    _seed_evidence(path, "phase-1", _phase_digest_for(VALID_PLAN, "phase-1"))
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    # Existing acceptance records with current evidence keep working.
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0


def test_accept_refuses_reacceptance_after_evidence_goes_stale(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    _seed_evidence(path, "phase-1", "sha256:" + "1" * 64)
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) != 0


def test_accept_all_refuses_atomically_when_any_phase_unbacked(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path)]) != 0
    # The refused accept-all must not partially record phase-2.
    record = json.loads((tmp_path / "plan.acceptance.json").read_text(encoding="utf-8"))
    assert record["phases"] == ["phase-1"]
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-2"]) == 0
    assert main(["campaign", "plan", "accept", str(path)]) == 0


def test_status_accepted_record_without_current_evidence_is_not_verified(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, VALID_PLAN)
    plan = ImplementationPlan.model_validate(__import__("yaml").safe_load(VALID_PLAN))
    (tmp_path / "plan.acceptance.json").write_text(
        json.dumps(
            {
                "plan_id": plan.plan_id,
                "revision": plan.revision,
                "digest": implementation_plan_digest(plan),
                "phases": ["phase-1"],
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    rows = _status_rows(capsys, path)
    assert rows["phase-1"]["accepted"] is True
    assert rows["phase-1"]["evidence"] == "missing"
    assert rows["phase-1"]["evidence_admitted"] is False
    assert rows["phase-1"]["verified"] is False
    assert rows["phase-1"]["state"] == "accepted"


def test_status_text_distinguishes_admitted_from_unaccepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, VALID_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "status", str(path)]) == 0
    out = capsys.readouterr().out
    assert "phase-1 scope=milestone accepted=False evidence=unaccepted" in out
    assert "state=evidence-admitted evidence_admitted=True verified=False" in out
    assert "phase-2 scope=milestone accepted=False" in out
    assert "state=unaccepted evidence_admitted=False verified=False" in out


CONTRACT_PLAN = VALID_PLAN.replace(
    "    scope: [contract tests]\n",
    "    scope: [contract tests]\n"
    "    verification_inputs: [contract tests]\n"
    "    verification_outputs: [contract-evidence]\n",
).replace(
    "    scope: [verification evidence]\n",
    "    scope: [verification evidence]\n"
    "    verification_inputs: [verification evidence]\n"
    "    verification_outputs: [verification-report]\n",
)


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


def test_verify_records_declared_verification_contract_and_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, CONTRACT_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    entry = json.loads((tmp_path / "plan.verification.json").read_text(encoding="utf-8"))["phase-1"]
    assert entry["verification_inputs"] == ["contract tests"]
    assert entry["verification_outputs"] == ["contract-evidence"]
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0


def test_verify_refuses_input_missing_from_phase_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = CONTRACT_PLAN.replace(
        "verification_inputs: [contract tests]",
        "verification_inputs: [contract tests, missing-input]",
    )
    path = _write(tmp_path, plan)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) != 0
    out = capsys.readouterr().out
    assert "verification inputs" in out
    assert "missing-input" in out
    # Refusal admits no evidence for the phase.
    assert not (tmp_path / "plan.verification.json").exists()


def test_accept_refuses_when_declared_outputs_not_accounted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, CONTRACT_PLAN)
    # Current phase-digest evidence alone does not account for the
    # declared outputs; acceptance must refuse with a named cause.
    _seed_evidence(path, "phase-1", _phase_digest_for(CONTRACT_PLAN, "phase-1"))
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) != 0
    out = capsys.readouterr().out
    assert "verification outputs" in out
    assert "contract-evidence" in out
    assert not (tmp_path / "plan.acceptance.json").exists()
    # Re-verifying records the outputs and unblocks acceptance.
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0


def test_accept_all_refuses_when_declared_outputs_unaccounted(tmp_path: Path) -> None:
    path = _write(tmp_path, CONTRACT_PLAN)
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-1"]) == 0
    assert main(["campaign", "plan", "accept", str(path), "--phase", "phase-1"]) == 0
    # phase-2 has current digest evidence but no recorded outputs.
    _seed_evidence(path, "phase-2", _phase_digest_for(CONTRACT_PLAN, "phase-2"))
    assert main(["campaign", "plan", "accept", str(path)]) != 0
    record = json.loads((tmp_path / "plan.acceptance.json").read_text(encoding="utf-8"))
    assert record["phases"] == ["phase-1"]
    assert main(["campaign", "plan", "verify", str(path), "--phase", "phase-2"]) == 0
    assert main(["campaign", "plan", "accept", str(path)]) == 0
