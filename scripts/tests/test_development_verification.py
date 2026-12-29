from __future__ import annotations

import copy
import json
import stat
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from oh_goon.engine.command import CommandResult, run_command
from oh_goon.integrations.hashmarks import validate_required_dependency_introductions
from oh_goon.integrations.hashmarks.development_verification import (
    nominate_changed_verification,
    observe_repository_assets,
)
from oh_goon.repository_tooling import development_verification as owner
from oh_goon.repository_tooling import python_project_checks
from oh_goon.repository_tooling import verification_gate_control as gate_owner
from oh_goon.repository_tooling.frontend_test_results import (
    native_frontend_temporary_base,
)
from oh_goon.repository_tooling.pytest_member_selection import NativePytestCollection
from oh_goon.repository_tooling.release.package_slim import canonical_source_identity
from oh_goon.repository_tooling.verification_gate_control import (
    DOCUMENTATION_ASSET_OBLIGATION,
    DOCUMENTATION_PROOF_OBLIGATION,
    DOCUMENTATION_PROOF_TEST,
    HASHMARKS_UPGRADE_OBLIGATION,
    HASHMARKS_UPGRADE_TESTS,
    STATIC_PROJECT_OBLIGATION,
    VERIFICATION_POLICY_TESTS,
    VERIFICATION_SUPPORT_OBLIGATION,
    bounded_verification_support_targets,
    require_verification_support_proof,
)


def test_private_json_transport_publishes_and_reopens_real_files(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    scratch = tmp_path / "control"
    scratch.mkdir(mode=0o700)
    target = scratch / "plan.json"
    payload = {"candidate": "a" * 40, "members": ["test.py::test_case"]}
    owner._write_transport(target, payload, source)
    assert owner._read_json(target) == payload
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    owner._write_transport(target, {"status": "MERGE_PROOF_READY"}, source)
    assert owner._read_json(target) == {"status": "MERGE_PROOF_READY"}
    assert list(scratch.iterdir()) == [target]


def test_public_nomination_preserves_large_native_packets_through_compact_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "feature.py").write_text("def answer():\n    return 'höst 🍂'\n")
    (source / "tests").mkdir()
    verifier = "tests/test_feature.py"
    (source / verifier).write_text(
        "from feature import answer\ndef test_answer():\n    assert answer() == 'höst 🍂'\n"
    )
    (source / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n"
    )
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    baseline = nominate_changed_verification(
        source, ("feature.py",), required=(verifier,)
    )
    original = baseline["observations"][0]
    assert original["state"] == "LINKED" and original["nominations"]
    assert original["qualification"]["negative_evidence_admissible"] is False
    packet = dict(baseline, observations=[])
    compact = json.JSONEncoder(separators=(",", ":"))
    old_limit = 4 * 1024 * 1024
    copies = (old_limit - len(compact.encode(packet).encode()) - 128) // (
        len(compact.encode(original).encode()) + 1
    )
    packet["observations"] = [original] * copies
    assert len(compact.encode(packet).encode()) < old_limit
    assert len(json.dumps(packet).encode()) > old_limit

    # Replay intact observations from the valid producer baseline at its read
    # boundary. Repeating the explicitly supplied member changes transport size,
    # not the producer's per-member selection, provenance or qualifications.
    native = SimpleNamespace(
        index=SimpleNamespace(sync=lambda: None),
        source=SimpleNamespace(member=lambda _member: ({"state": "unknown"}, None)),
        reads=SimpleNamespace(observe=lambda _operation: packet),
    )
    monkeypatch.setattr(
        "oh_goon.integrations.hashmarks.development_verification.repository_evidence_scope",
        lambda _root: nullcontext(SimpleNamespace(native=native)),
    )
    observed = nominate_changed_verification(
        source, ("feature.py",) * copies, required=(verifier,)
    )
    assert observed == packet
    scratch = tmp_path / "control"
    scratch.mkdir(mode=0o700)
    target = scratch / "plan.json"
    owner._write_transport(target, {"evidence": observed}, source)
    assert owner._read_json(target) == gate_owner._read(target) == {"evidence": packet}
    assert observed["required_checks"] == baseline["required_checks"]
    assert observed["owner_coverage"] == "not-claimed"

    larger_copies = copies * 3 // 2
    packet["observations"] = [original] * larger_copies
    assert old_limit < len(compact.encode(packet).encode()) < 8 * 1024 * 1024
    observed = nominate_changed_verification(source, ("feature.py",) * larger_copies)
    owner._write_transport(target, {"evidence": observed}, source)
    assert owner._read_json(target) == gate_owner._read(target) == {"evidence": packet}

    packet["observations"] = [original] * (copies * 3)
    with pytest.raises(ValueError, match="exceeds the bounded transport"):
        nominate_changed_verification(source, ("feature.py",) * (copies * 3))


@pytest.mark.parametrize("combined", [False, True])
@pytest.mark.parametrize("failure", ["overflow", "nonserializable"])
def test_bounded_json_publication_preserves_previous_bytes_and_cleans_failed_staging(
    tmp_path: Path, failure: str, combined: bool
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    scratch = tmp_path / "control"
    scratch.mkdir(mode=0o700)
    target = scratch / "result.json"
    limit = (16 if combined else 8) * 1024 * 1024
    payload: dict[str, Any] = {"message": "höst 🍂", "padding": ""}
    overhead = (
        len(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()) + 1
    )
    payload["padding"] = "x" * (limit - overhead)
    owner._write_transport(target, payload, source, combined=combined)
    assert target.stat().st_size == limit
    assert (
        owner._read_json(target, combined=combined)
        == gate_owner._read(target, combined=combined)
        == payload
    )
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    previous = target.read_bytes()
    expected: type[ValueError] | type[TypeError]
    if failure == "overflow":
        payload["padding"] += "x"
        expected = ValueError
    else:
        payload["padding"] = "partially staged"
        payload["z"] = object()
        expected = TypeError
    for selected in (target, scratch / "unpublished.json"):
        with pytest.raises(expected):
            owner._write_transport(selected, payload, source, combined=combined)
        assert target.read_bytes() == previous
        assert list(scratch.iterdir()) == [target]
    if failure == "overflow":
        with target.open("ab") as stream:
            stream.write(b" ")
        for read in (owner._read_json, gate_owner._read):
            with pytest.raises(ValueError, match="transport bound"):
                read(target, combined=combined)


@pytest.mark.parametrize("with_report", [False, True])
def test_executed_verification_logs_bounded_summary_but_retains_full_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    with_report: bool,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    control = tmp_path / "private-control"
    control.mkdir(mode=0o700)
    plan_path = control / "plan.json"
    report_path = control / "result.json"
    plan = owner.ChangeVerificationPlan(
        base="a" * 40,
        candidate="b" * 40,
        source_identity="sha256:" + "c" * 64,
        changed_paths=("backend/src/module.py",),
        static=("python",),
        pytest=("backend/tests/unit/test_module.py",),
        frontend=(),
        unverified=(),
        evidence={},
        behavioral_status="REQUIRED",
        policy_status="ORDINARY",
    )
    owner._write_transport(plan_path, plan.model_dump(mode="json"), source)
    receipt = {
        "members": [{"nodeid": "test_case", "secret_native_detail": "X" * 500_000}],
    }
    result = {
        "status": "CHECKS_PASSED",
        "outcomes": [
            {"owner": "Native pytest", "returncode": 0, "native_report": receipt},
        ],
    }
    monkeypatch.setattr(owner, "execute_change", lambda *_args, **_kwargs: result)
    arguments = ["--root", str(source), "--execute", str(plan_path), "--mode", "merge"]
    if with_report:
        arguments.extend(["--report", str(report_path)])
    assert owner.main(arguments) == 0
    stdout = json.loads(capsys.readouterr().out)
    if with_report:
        assert len(json.dumps(stdout)) < 500
        assert stdout == {
            "status": "MERGE_PROOF_READY",
            "candidate": plan.candidate,
            "outcomes": [{"owner": "Native pytest", "returncode": 0}],
        }
        persisted = owner._read_json(report_path)
        assert persisted["outcomes"][0]["native_report"] == receipt
        assert persisted["plan"] == plan.model_dump(mode="json")
        assert persisted["status"] == "MERGE_PROOF_READY"
    else:
        assert not report_path.exists()
        assert stdout["outcomes"][0]["native_report"] == receipt


def test_failed_verification_summary_keeps_reason_and_complete_native_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    control = tmp_path / "private-control"
    control.mkdir(mode=0o700)
    plan = owner.ChangeVerificationPlan(
        base="a" * 40,
        candidate="b" * 40,
        source_identity="sha256:" + "c" * 64,
        changed_paths=("backend/src/module.py",),
        static=("python",),
        pytest=("backend/tests/unit/test_module.py",),
        frontend=(),
        unverified=(),
        evidence={},
        behavioral_status="REQUIRED",
        policy_status="ORDINARY",
    )
    plan_path = control / "plan.json"
    report_path = control / "result.json"
    owner._write_transport(plan_path, plan.model_dump(mode="json"), source)
    native = {"sensitive_receipt": "SECRET" * 5000}
    monkeypatch.setattr(
        owner,
        "execute_change",
        lambda *_args, **_kwargs: {
            "status": "FAIL",
            "reason": "selected pytest failed",
            "outcomes": [
                {"owner": "Native pytest", "returncode": 17, "native_report": native},
            ],
        },
    )
    assert (
        owner.main(
            [
                "--root",
                str(source),
                "--execute",
                str(plan_path),
                "--mode",
                "merge",
                "--report",
                str(report_path),
            ]
        )
        == 1
    )
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "status": "FAIL",
        "candidate": plan.candidate,
        "outcomes": [{"owner": "Native pytest", "returncode": 17}],
        "reason": "selected pytest failed",
    }
    assert owner._read_json(report_path)["outcomes"][0]["native_report"] == native


@pytest.mark.parametrize("mode", ["focused", "merge"])
def test_plan_cli_publishes_after_actual_source_admission(
    tmp_path: Path, mode: str
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    owner._git(source, "init", "-q")
    readme = source / "docs/explanation.md"
    readme.parent.mkdir()
    readme.write_text("Original explanation.\n", encoding="utf-8")
    (source / "backend").mkdir()
    (source / "backend/pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    contract = source / DOCUMENTATION_PROOF_TEST
    contract.parent.mkdir(parents=True)
    contract.write_text("def test_documentation_contract():\n    assert True\n")
    owner._git(source, "add", ".")
    owner._git(
        source,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "fixture",
    )
    readme.write_text("Updated explanation.\n", encoding="utf-8")
    scratch = tmp_path / "control"
    scratch.mkdir(mode=0o700)
    target = scratch / "plan.json"
    outputs = scratch / "outputs"
    assert (
        owner.main(
            [
                "--root",
                str(source),
                "--base",
                "HEAD",
                "--mode",
                mode,
                "--plan",
                str(target),
                "--github-output",
                str(outputs),
            ]
        )
        == 0
    )
    plan = owner.ChangeVerificationPlan.model_validate_json(target.read_bytes())
    assert plan.changed_paths == ("docs/explanation.md",)
    assert plan.source_identity == canonical_source_identity(source)
    assert plan.behavioral_status == "NOT_APPLICABLE"
    assert (
        outputs.read_text(encoding="utf-8")
        == "python=false\nfrontend=false\nbrowser=false\nstatic_project=false\npytest=true\nnative_resources=false\n"
        "static_phase=true\nbehavioral_phase=true\n"
    )
    assert (
        json.loads(target.read_text())["candidate"]
        == owner._git(source, "rev-parse", "HEAD").strip()
    )


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    owner._git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("Original explanation.\n", encoding="utf-8")
    owner._git(tmp_path, "add", "README.md")
    owner._git(
        tmp_path,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "fixture",
    )
    monkeypatch.setattr(
        owner, "canonical_source_identity", lambda _root: "sha256:" + "a" * 64
    )
    monkeypatch.setattr(
        owner,
        "collect_native_pytest",
        lambda paths, **options: _synthetic_pytest_collection(paths, [], **options),
    )
    monkeypatch.setattr(owner, "collect_native_vitest", _synthetic_vitest_collection)
    return tmp_path


def _evidence(paths: tuple[str, ...], *, stale: bool = False) -> dict[str, Any]:
    return {
        "producer_implementation_identity": "sha256:" + "b" * 64,
        "owner_coverage": "not-claimed",
        "observations": [
            {
                "changed_path": path,
                "state": "LINKED",
                "changed_set": {"changed_paths": [path]},
                "stale": stale,
                "qualification": {
                    "completeness": "incomplete",
                    "negative_evidence_admissible": False,
                },
                "nominations": [
                    {
                        "nomination": {
                            "available": True,
                            "runner_evidence": "pytest",
                            "verification_target": {"path": test},
                        },
                        "relationship": relationship,
                        "workspace_prefix": "",
                    }
                    for test, relationship in (
                        (
                            "backend/tests/unit/services/test_example.py",
                            "direct-reference",
                        ),
                        (
                            "backend/tests/integration/services/test_example.py",
                            "bounded-indirect-reference",
                        ),
                    )
                ],
            }
            for path in paths
        ],
    }


def _static_project_evidence(path: str) -> dict[str, Any]:
    member = {"path": path, "state": "known-present", "member_revision": "source:1"}
    config = {
        "path": "frontend/tsconfig.app.json",
        "state": "known-present",
        "member_revision": "config:1",
    }
    return {
        "schema": "hashmarks.changed-set-verification.v1",
        "freshness": "current",
        "changes": [
            {
                "path": path,
                "classification": {
                    "path": path,
                    "kind": "source",
                    "source_member_revision": member["member_revision"],
                    "supporting_source_members": [member, config],
                    "static_project": {
                        "kind": "type-only-static-project",
                        "qualification": "qualified",
                        "syntax_completeness": "complete",
                        "value_syntax": "none-observed-within-complete-member",
                        "source_member": member,
                        "parser": {
                            "grammar": "typescript",
                            "signature": "native",
                            "capability": {
                                "available": True,
                                "name": "tree-sitter-ranges",
                                "version": "0.13.0",
                            },
                        },
                        "compiler": "typescript-resolver:6.0.3:canonical-syntax.v2",
                        "compilers": [
                            {
                                "module": "frontend/node_modules/typescript/lib/typescript.js",
                                "version": "6.0.3",
                                "entry_file_sha256": "a" * 64,
                                "scope": "selected-compiler-entry-file-only",
                            }
                        ],
                        "projects": [{"root": "frontend", "config": config["path"]}],
                        "configuration_inputs": [config],
                        "runtime_execution": "not-established",
                        "negative_evidence_admissible": False,
                        "evidence_identity": "native:1",
                    },
                },
            }
        ],
    }


@pytest.mark.parametrize("qualified", [True, False])
def test_type_only_project_admission_retains_native_fact_without_runtime_nomination(
    repository: Path, monkeypatch: pytest.MonkeyPatch, qualified: bool
) -> None:
    path = "frontend/src/contracts.ts"
    source = repository / path
    source.parent.mkdir(parents=True)
    source.write_text("export type Contract = { value: string };\n")
    packet = _static_project_evidence(path)
    if not qualified:
        packet["changes"][0]["classification"].pop("static_project")
    observed: list[tuple[Path, tuple[str, ...]]] = []
    monkeypatch.setattr(
        "oh_goon.integrations.hashmarks.observe_repository_assets",
        lambda *_args: pytest.fail(
            "reuse the captured per-member packet without a second query"
        ),
    )

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        observed.append((_root, paths))
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[], changed_set=packet)
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert observed == [(repository, (path,))]
    assert plan.evidence["observations"][0]["changed_set"] is packet
    assert not plan.pytest and not plan.frontend
    assert plan.behavioral_status == "REQUIRED"
    assert set(plan.static) == {"frontend", "architecture"}
    assert (STATIC_PROJECT_OBLIGATION in plan.obligations) == qualified
    if qualified:
        assert plan.evidence["static_project_evidence"] == [packet]
        assert plan.evidence["static_project_evidence"][0] is packet
        assert not plan.unverified
        owner.require_merge_selection(repository, plan)
    else:
        assert "static_project_evidence" not in plan.evidence
        assert f"NO_QUALIFIED_VERIFIER:{path}" in plan.unverified
        with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
            owner.require_merge_selection(repository, plan)


def test_frontend_capability_preparation_uses_existing_requirements_before_admission(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    source = repository / "frontend/src/contracts.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export const value = 1;\n")
    monkeypatch.setattr(
        owner,
        "admit_change",
        lambda *_args, **_kwargs: pytest.fail("preparation must not claim admission"),
    )
    monkeypatch.setattr(
        "oh_goon.integrations.hashmarks.observe_repository_assets",
        lambda *_args: pytest.fail("no compiler observation before preparation"),
    )
    output = tmp_path_factory.mktemp("frontend-capability") / "output"
    assert (
        owner.main(
            [
                "--root",
                str(repository),
                "--base",
                "HEAD",
                "--prepare-capabilities",
                "--github-output",
                str(output),
            ]
        )
        == 0
    )
    assert output.read_text() == "frontend=true\n"


def test_static_project_admission_keeps_unrelated_runtime_sources_unverified(
    repository: Path,
) -> None:
    path = "frontend/src/contracts.ts"
    source = repository / path
    source.parent.mkdir(parents=True)
    source.write_text("export type Contract = string;\n")
    (repository / "runtime_model.py").write_text(
        "from pydantic import BaseModel\nclass Model(BaseModel):\n    value: str\n"
    )

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[])
            if row["changed_path"] == path:
                row["changed_set"] = _static_project_evidence(path)
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert plan.unverified == ("NO_QUALIFIED_VERIFIER:runtime_model.py",)
    with pytest.raises(ValueError, match="runtime_model"):
        owner.require_merge_selection(repository, plan)


def test_native_git_change_capture_preserves_renames_deletions_and_untracked(
    repository: Path,
) -> None:
    base = owner._git(repository, "rev-parse", "HEAD").strip()
    owner._git(repository, "mv", "README.md", "RENAMED.md")
    (repository / "new.py").write_text("value = 1\n", encoding="utf-8")
    observed_base, _, paths, removed = owner.capture_change(repository, base, None)
    assert observed_base == base
    assert paths == ("README.md", "RENAMED.md", "new.py")
    assert removed == ("README.md",)


@pytest.mark.parametrize(
    "retired", ("obsolete.py", "backend/tests/unit/services/test_obsolete.py")
)
def test_native_removed_members_retain_absence_without_execution_obligations(
    repository: Path, retired: str
) -> None:
    source = repository / retired
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("def obsolete():\n    return 1\n", encoding="utf-8")
    owner._git(repository, "add", retired)
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "removal baseline",
    )
    source.unlink()
    (repository / "behavior.py").write_text("answer = 2\n", encoding="utf-8")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(tuple(path for path in paths if path != retired))
        evidence["observations"].append(
            {"changed_path": retired, "state": "UNAVAILABLE", "reason": "source-absent"}
        )
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)

    owner.require_merge_selection(repository, plan)
    assert plan.removed_paths == (retired,)
    assert not plan.unverified
    assert retired not in plan.pytest
    assert plan.evidence["owner_coverage"] == "not-claimed"
    assert plan.evidence["observations"][-1] == {
        "changed_path": retired,
        "state": "UNAVAILABLE",
        "reason": "source-absent",
    }


def test_source_absence_advice_cannot_waive_a_surviving_change(
    repository: Path,
) -> None:
    source = repository / "behavior.py"
    source.write_text("answer = 2\n", encoding="utf-8")
    baseline = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _evidence(paths)
    )
    owner.require_merge_selection(repository, baseline)

    def unavailable(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        evidence["observations"][0] = {
            "changed_path": "behavior.py",
            "state": "UNAVAILABLE",
            "reason": "source-absent",
        }
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=unavailable)

    assert not plan.removed_paths
    assert "NO_QUALIFIED_VERIFIER:behavior.py" in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


def test_effective_candidate_refuses_local_source_drift(repository: Path) -> None:
    head = owner._git(repository, "rev-parse", "HEAD").strip()
    owner.capture_change(repository, head, head)
    (repository / "README.md").write_text("Changed.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="uncommitted"):
        owner.capture_change(repository, head, head)


@pytest.mark.parametrize("content", ("Changed explanation.\n", "```sh\nuv sync\n```\n"))
def test_documentation_uses_bounded_proof_without_starting_intelligence(
    repository: Path,
    content: str,
) -> None:
    document = repository / "docs/ordinary.md"
    document.parent.mkdir(parents=True)
    document.write_text(content, encoding="utf-8")

    def forbidden(_root: Path, _paths: tuple[str, ...]) -> dict[str, Any]:
        raise AssertionError(
            "non-executable docs do not need repository behavior selection"
        )

    plan = owner.admit_change(repository, base="HEAD", nominator=forbidden)
    assert plan.behavioral_status == "NOT_APPLICABLE"
    assert plan.static == ("architecture",)
    assert plan.pytest == (DOCUMENTATION_PROOF_TEST,)
    assert plan.obligations == (DOCUMENTATION_PROOF_OBLIGATION,)
    assert plan.evidence["documentation_policy"] == {
        "authority": "oh-goon-execution-policy",
        "paths": ["docs/ordinary.md"],
        "coverage": "not-claimed",
    }
    assert not plan.frontend and not plan.unverified
    owner.require_current_plan(repository, plan)


@pytest.mark.parametrize(
    "document_path",
    ("examples/sample/README.md", "templates/plans/general/sample/README.md"),
)
def test_example_readmes_without_nominations_receive_bounded_documentation_proof(
    repository: Path, document_path: str
) -> None:
    document = repository / document_path
    document.parent.mkdir(parents=True)
    document.write_text("# Guide\n```sh\nproject-check\n```\n", encoding="utf-8")

    def unavailable(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[])
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=unavailable)

    owner.require_merge_selection(repository, plan)
    assert plan.behavioral_status == "NOT_APPLICABLE"
    assert plan.static == ("architecture",)
    assert plan.pytest == (DOCUMENTATION_PROOF_TEST,)
    assert plan.obligations == (DOCUMENTATION_PROOF_OBLIGATION,)
    assert plan.evidence["documentation_policy"] == {
        "authority": "oh-goon-execution-policy",
        "paths": [document_path],
        "coverage": "not-claimed",
    }
    assert not plan.unverified


@pytest.mark.parametrize(
    "source_path",
    (
        "examples/sample/SKILL.md",
        "examples/sample/run.yml",
        "examples/sample/providers.toml",
        "templates/goons/general/sample/goon.yml",
        "templates/goons/general/sample/check.py",
        "docs/certification/README.md",
    ),
)
def test_adjacent_machine_inputs_cannot_use_readme_documentation_proof(
    repository: Path, source_path: str
) -> None:
    source = repository / source_path
    source.parent.mkdir(parents=True)
    source.write_text("unqualified input\n", encoding="utf-8")

    def unavailable(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[])
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=unavailable)

    assert f"NO_QUALIFIED_VERIFIER:{source_path}" in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


def test_documentation_contract_can_also_prove_a_source_qualified_behavior(
    repository: Path,
) -> None:
    (repository / "behavior.py").write_text("answer = 2\n")
    guide = repository / "docs/guide.md"
    guide.parent.mkdir()
    guide.write_text("Updated usage.\n")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            for projected in row["nominations"]:
                projected["nomination"]["verification_target"]["path"] = (
                    DOCUMENTATION_PROOF_TEST
                )
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert plan.behavioral_status == "REQUIRED"
    assert plan.pytest == (DOCUMENTATION_PROOF_TEST,)
    owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize("operation", ("addition", "modification"))
def test_native_documentation_asset_admission_retains_explicit_bounded_policy(
    repository: Path, operation: str
) -> None:
    path = "docs/assets/independent-evidence.bin"
    asset = repository / path
    asset.parent.mkdir(parents=True)
    # Hashmarks establishes a media signature; image integrity is not this policy.
    asset.write_bytes(b"\x89PNG\r\n\x1a\n")
    (repository / "docs/guide.md").write_text(
        "![Evidence](assets/independent-evidence.bin)\n", encoding="utf-8"
    )
    if operation == "modification":
        owner._git(repository, "add", "docs")
        owner._git(
            repository,
            "-c",
            "user.name=Verifier",
            "-c",
            "user.email=verifier@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "asset fixture",
        )
        asset.write_bytes(asset.read_bytes() + b"\x00")

    plan = owner.admit_change(repository, base="HEAD")

    owner.require_merge_selection(repository, plan)
    assert plan.behavioral_status == "NOT_APPLICABLE"
    assert plan.static == ("architecture",)
    assert DOCUMENTATION_ASSET_OBLIGATION in plan.obligations
    assert not plan.unverified and not plan.frontend
    assert plan.pytest == (
        (DOCUMENTATION_PROOF_TEST,) if operation == "addition" else ()
    )
    observed = plan.evidence["asset_evidence"]["changes"][0]["asset"]
    assert observed["content"]["media_type"] == "image/png"
    assert observed["content"]["integrity"] == "not-validated"
    assert observed["consumer_scope"]["completeness"] == "unknown"
    assert observed["consumer_scope"]["negative_evidence_admissible"] is False


def test_documentation_asset_rename_retains_native_removal_and_required_behavior(
    repository: Path,
) -> None:
    old, new = "docs/assets/before.png", "docs/assets/after.png"
    asset = repository / old
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"\x89PNG\r\n\x1a\n")
    document = repository / "docs/guide.md"
    document.write_text("![Evidence](assets/before.png)\n", encoding="utf-8")
    owner._git(repository, "add", "docs")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "asset fixture",
    )
    owner._git(repository, "mv", old, new)
    document.write_text("![Evidence](assets/after.png)\n", encoding="utf-8")

    plan = owner.admit_change(repository, base="HEAD")

    assert old in plan.changed_paths and new in plan.changed_paths
    assert plan.behavioral_status == "REQUIRED"
    assert plan.removed_paths == (old,)
    assert f"NO_QUALIFIED_VERIFIER:{old}" not in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


def test_admission_retains_direct_and_indirect_proofs_without_coverage_upgrade(
    repository: Path,
) -> None:
    (repository / "behavior.py").write_text("answer = 1\n", encoding="utf-8")
    plan = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _evidence(paths)
    )
    assert plan.pytest == (
        "backend/tests/integration/services/test_example.py",
        "backend/tests/unit/services/test_example.py",
    )
    assert plan.evidence["owner_coverage"] == "not-claimed"
    assert not plan.evidence["observations"][0]["qualification"][
        "negative_evidence_admissible"
    ]
    assert plan.behavioral_status == "REQUIRED"
    assert not plan.unverified


@pytest.mark.parametrize(
    "cause", ("missing", "stale", "other-owner", "unavailable-test")
)
def test_unproven_selection_refuses_merge_before_commands(
    repository: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    (repository / "behavior.py").write_text("answer = 1\n", encoding="utf-8")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        row = evidence["observations"][0]
        if cause == "missing":
            evidence["observations"] = []
        elif cause == "stale":
            row["stale"] = True
        elif cause == "other-owner":
            row["changed_set"]["changed_paths"] = ["different.py"]
        else:
            row["nominations"] = []
        return evidence

    valid = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _evidence(paths)
    )
    assert not valid.unverified
    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert plan.unverified
    monkeypatch.setattr(owner, "require_current_plan", lambda _root, _plan: None)

    def forbidden(_root: Path, _plan: owner.ChangeVerificationPlan) -> list[Any]:
        raise AssertionError("unverified selection must refuse before any check starts")

    monkeypatch.setattr(owner, "_commands", forbidden)
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.execute_change(repository, plan, mode="merge", workers=1)


@pytest.mark.parametrize("mode", ["focused", "merge"])
@pytest.mark.parametrize("cause", ["unproven-scope", "missing-behavior"])
@pytest.mark.parametrize("existing_outputs", [False, True])
def test_plan_cli_rejects_ineligible_merge_before_capability_outputs(
    repository: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    cause: str,
    existing_outputs: bool,
) -> None:
    (repository / "behavior.py").write_text("answer = 1\n", encoding="utf-8")
    valid = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _evidence(paths)
    )
    assert not valid.unverified and valid.pytest
    plan = valid.model_copy(
        update=(
            {"unverified": ("NO_QUALIFIED_VERIFIER:behavior.py",)}
            if cause == "unproven-scope"
            else {"pytest": (), "frontend": ()}
        )
    )
    admissions: list[Path] = []

    def admitted(root: Path, **_kwargs: Any) -> owner.ChangeVerificationPlan:
        admissions.append(root)
        return plan

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("plan inspection must never execute checks")

    monkeypatch.setattr(owner, "admit_change", admitted)
    monkeypatch.setattr(owner, "execute_change", forbidden)
    control = tmp_path_factory.mktemp("merge-plan-control")
    target, outputs = control / "plan.json", control / "outputs"
    previous = "existing=value\n" if existing_outputs else ""
    if existing_outputs:
        outputs.write_text(previous, encoding="utf-8")
    result = owner.main(
        [
            "--root",
            str(repository),
            "--base",
            "HEAD",
            "--mode",
            mode,
            "--plan",
            str(target),
            "--github-output",
            str(outputs),
        ]
    )
    assert admissions == [repository]
    assert owner.ChangeVerificationPlan.model_validate_json(target.read_bytes()) == plan
    if mode == "merge":
        assert result == 2
        assert "SELECTION_UNVERIFIED" in capsys.readouterr().err
        assert outputs.exists() == existing_outputs
        if existing_outputs:
            assert outputs.read_text(encoding="utf-8") == previous
    else:
        assert result == 0
        assert outputs.read_text(encoding="utf-8") == (
            previous
            + f"python=true\nfrontend=false\nbrowser=false\nstatic_project=false\npytest={'true' if plan.pytest else 'false'}\n"
            + "native_resources=false\nstatic_phase=true\n"
            + f"behavioral_phase={'true' if plan.pytest else 'false'}\n"
        )


@pytest.mark.parametrize("relative", ["behavior.py", "generated/frontend/models.ts"])
def test_merge_plan_cli_keeps_qualified_behavior_and_generated_contract_paths(
    repository: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    relative: str,
) -> None:
    path = repository / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("answer = 1\n", encoding="utf-8")
    plan = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _evidence(paths)
    )
    assert not plan.unverified
    assert bool(plan.pytest) == (relative == "behavior.py")
    monkeypatch.setattr(owner, "admit_change", lambda *_args, **_kwargs: plan)
    control = tmp_path_factory.mktemp("qualified-plan-control")
    outputs = control / "outputs"
    assert (
        owner.main(
            [
                "--root",
                str(repository),
                "--base",
                "HEAD",
                "--mode",
                "merge",
                "--plan",
                str(control / "plan.json"),
                "--github-output",
                str(outputs),
            ]
        )
        == 0
    )
    assert outputs.read_text(encoding="utf-8") == (
        f"python={'true' if relative == 'behavior.py' else 'false'}\n"
        f"frontend={'true' if 'frontend' in plan.static else 'false'}\n"
        "browser=false\n"
        "static_project=false\n"
        f"pytest={'true' if plan.pytest else 'false'}\n"
        "native_resources=false\n"
        "static_phase=true\n"
        f"behavioral_phase={'true' if plan.pytest else 'false'}\n"
    )


def test_source_change_invalidates_admitted_plan_before_work(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = repository / "docs/identity.md"
    document.parent.mkdir(parents=True)
    document.write_text("Changed.\n", encoding="utf-8")
    plan = owner.admit_change(repository, base="HEAD")
    owner.require_current_plan(repository, plan)
    monkeypatch.setattr(
        owner, "canonical_source_identity", lambda _root: "sha256:" + "c" * 64
    )
    with pytest.raises(ValueError, match="source changed"):
        owner.require_current_plan(repository, plan)


@pytest.mark.parametrize("phase", ("all", "static"))
def test_source_change_stops_before_a_later_command_can_restore_old_bytes(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: Literal["all", "static"],
) -> None:
    document = repository / "LICENSE"
    document.write_text("Changed explanation.\n", encoding="utf-8")
    plan = owner.admit_change(repository, base="HEAD")
    state = {"identity": plan.source_identity, "mutate": False}
    calls: list[str] = []
    monkeypatch.setattr(
        owner, "canonical_source_identity", lambda _root: state["identity"]
    )
    monkeypatch.setattr(
        owner,
        "_commands",
        lambda _root, _plan: [
            ("first", ("first",), repository),
            ("restore", ("restore",), repository),
        ],
    )
    native_command = run_command

    def command(*argv: str, **_kwargs: Any) -> Any:
        if argv[0] == "git":
            return native_command(*argv, **_kwargs)
        calls.append(argv[0])
        if state["mutate"]:
            state["identity"] = (
                "sha256:" + "d" * 64 if argv[0] == "first" else plan.source_identity
            )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(owner, "run_command", command)
    assert (
        owner.execute_change(repository, plan, mode="focused", workers=1, phase=phase)[
            "status"
        ]
        == "CHECKS_PASSED"
    )
    calls.clear()
    state["mutate"] = True
    assert (
        owner.execute_change(repository, plan, mode="focused", workers=1, phase=phase)[
            "status"
        ]
        == "INCOMPLETE"
    )
    assert calls == ["first"]


def test_native_package_proof_delegates_lock_runtime_and_build_to_existing_owners(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = repository / "LICENSE"
    document.write_text("Package verification policy.\n", encoding="utf-8")
    plan = owner.admit_change(repository, base="HEAD").model_copy(
        update={"static": ("package",)}
    )
    commands: list[tuple[str, ...]] = []
    native_command = run_command

    def command(*argv: str, **options: Any) -> Any:
        if argv[0] == "git":
            return native_command(*argv, **options)
        assert options["cwd"] == repository
        commands.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(owner, "run_command", command)

    result = owner.execute_change(repository, plan, mode="focused", workers=1)

    assert result["status"] == "CHECKS_PASSED"
    assert result["outcomes"] == [{"owner": "Native package", "returncode": 0}]
    assert commands == [
        (
            "make",
            "backend-lock-check",
            "backend-python-capability-check",
            "backend-package-build-check",
        )
    ]


@pytest.mark.parametrize("outcome", ("missing", "duplicates", "extras", "resumed"))
def test_required_membership_cannot_be_qualified_by_pytest_exit_zero(
    outcome: str,
) -> None:
    valid: dict[str, Any] = {
        "status": "PASS",
        "native_collection": {"discovered": ["test.py::test_case"], "deselected": []},
        "membership_receipt": {
            "selected": ["test.py::test_case"],
            "passed": ["test.py::test_case"],
            "terminal_success": True,
            "effective_pytest_outcomes": [
                {
                    "member": "test.py::test_case",
                    "status": "PASSED",
                    "attempt_identity": "attempt-1",
                    "pytest_outcomes": [
                        {"nodeid": "test.py::test_case", "outcome": "PASSED"}
                    ],
                }
            ],
        },
    }
    owner.require_complete_membership(valid)
    invalid = copy.deepcopy(valid)
    invalid["membership_receipt"][outcome] = ["test.py::test_case"]
    with pytest.raises(ValueError, match="incomplete"):
        owner.require_complete_membership(invalid)


@pytest.mark.parametrize(
    "node,member_deadline",
    [
        ("backend/tests/unit/test_behavior.py::test_behavior", None),
        (
            "backend/tests/integration/services/test_agent_provider_failover.py::test_switch[a=b]",
            180,
        ),
        (
            "backend/tests/integration/services/test_training_cli_lifecycle.py"
            "::test_budgeted_training_progress_precedes_signal_or_deadline_settlement[timeout]",
            180,
        ),
        (
            "backend/tests/integration/test_agent_bounded_repair.py"
            "::test_loop_recaptures_retests_and_preserves_original_failure",
            180,
        ),
        *(
            (
                "backend/tests/integration/services/test_native_agent_regression_recovery.py"
                f"::test_native_harness_recovers_failed_regression_through_fresh_protected_phases[{case}]",
                270,
            )
            for case in ("ordinary", "goal")
        ),
    ],
)
def test_selected_pytest_requests_compact_exact_membership_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    node: str,
    member_deadline: int | None,
) -> None:
    filename = node.split("::", 1)[0]
    identity = "sha256:" + "c" * 64
    plan = owner.ChangeVerificationPlan(
        base="a" * 40,
        candidate="b" * 40,
        source_identity=identity,
        changed_paths=("behavior.py",),
        static=(),
        pytest=(node,),
        frontend=(),
        unverified=(),
        evidence={
            "pytest_admission": {
                "collection": {
                    "selected": [{"file": filename, "selector": node}],
                    "deselected": [
                        {"file": filename, "selector": filename + "::test_unselected"}
                    ],
                }
            }
        },
        behavioral_status="REQUIRED",
        policy_status="ORDINARY",
    )
    native = {
        "status": "PASS",
        "source_identity": identity,
        "native_collection": {"discovered": [node], "deselected": []},
        "membership_receipt": {
            "selected": [node],
            "passed": [node],
            "terminal_success": True,
            "effective_pytest_outcomes": [
                {
                    "member": node,
                    "status": "PASSED",
                    "pytest_outcomes": [{"nodeid": node, "outcome": "PASSED"}],
                }
            ],
        },
    }
    commands: list[tuple[str, ...]] = []

    def execute(*argv: str, **_options: Any) -> Any:
        commands.append(argv)
        assert argv[argv.index("--report-projection") + 1] == "verification"
        Path(argv[argv.index("--report-path") + 1]).write_text(json.dumps(native))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    monkeypatch.setattr(owner, "run_command", execute)

    result = owner.execute_change(tmp_path, plan, mode="merge", workers=1)

    assert result["status"] == "CHECKS_PASSED"
    assert len(commands) == 1 and commands[0][-1] == node
    deadline = commands[0][commands[0].index("--batch-timeout") + 1]
    assert deadline == "180"
    assert [arg for arg in commands[0] if arg.startswith("--member-timeout=")] == (
        [f"--member-timeout={node}={member_deadline}"] if member_deadline else []
    )
    assert result["outcomes"][0]["native_report"] == native


@pytest.mark.parametrize("phase", ("all", "behavioral"))
def test_long_native_batch_diagnostics_preserve_failure_receipt_and_bounded_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    phase: str,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    node = "backend/tests/unit/test_behavior.py::test_behavior"
    plan = owner.ChangeVerificationPlan(
        base="a" * 40,
        candidate="b" * 40,
        source_identity="sha256:" + "c" * 64,
        changed_paths=("behavior.py",),
        static=(),
        pytest=(node,),
        frontend=(),
        unverified=(),
        evidence={},
        behavioral_status="REQUIRED",
        policy_status="ORDINARY",
    )
    native = {
        "status": "FAIL",
        "membership_receipt": {"selected": [node], "non_passed": [node]},
        "failed_member": node,
    }
    observed: list[CommandResult] = []

    def native_batch(*argv: str, **options: Any) -> CommandResult:
        report = argv[argv.index("--report-path") + 1]
        result = run_command(
            sys.executable,
            "-I",
            "-c",
            "import sys\nfrom pathlib import Path\n"
            "Path(sys.argv[1]).write_text(sys.argv[2])\n"
            "sys.stdout.write('member diagnostic ' * 6000 + '\\nBATCH_FINISHED\\n')\n"
            "sys.stderr.write('failure diagnostic ' * 6000 + '\\nFAILURE_FINISHED\\n')\n"
            "raise SystemExit(19)\n",
            report,
            json.dumps(native),
            **options,
        )
        observed.append(result)
        return result

    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    monkeypatch.setattr(owner, "run_command", native_batch)
    plan_path = control / "plan.json"
    result_path = control / "result.json"
    owner._write_transport(plan_path, plan.model_dump(mode="json"), source)
    assert (
        owner.main(
            [
                "--root",
                str(source),
                "--execute",
                str(plan_path),
                "--phase",
                phase,
                "--report",
                str(result_path),
            ]
        )
        == 1
    )
    assert len(observed) == 1 and observed[0].returncode == 19
    assert observed[0].stdout_truncated is True
    assert observed[0].stdout_evidence is not None
    assert observed[0].stdout_evidence.byte_count > 64 * 1024
    assert len(observed[0].stdout.encode()) <= 64 * 1024
    assert len(observed[0].stderr.encode()) <= 64 * 1024
    assert observed[0].stdout.rstrip().endswith("BATCH_FINISHED")
    assert observed[0].stderr.rstrip().endswith("FAILURE_FINISHED")
    persisted = owner._read_json(result_path)
    assert persisted["status"] == "FAIL"
    assert persisted["outcomes"] == [
        {"owner": "Native pytest", "returncode": 19, "native_report": native}
    ]
    output = capsys.readouterr()
    assert len(output.out.encode()) > 64 * 1024
    assert len(output.err.encode()) > 64 * 1024
    summary = output.out.splitlines()[-1]
    assert len(summary) < 500
    assert json.loads(summary) == {
        "status": "FAIL",
        "candidate": plan.candidate,
        "outcomes": [{"owner": "Native pytest", "returncode": 19}],
    }


def test_supported_hashmarks_adapter_returns_real_source_qualified_links(
    tmp_path: Path,
) -> None:
    (tmp_path / "feature.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_feature.py").write_text(
        "from feature import answer\ndef test_answer():\n    assert answer() == 42\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n", encoding="utf-8"
    )
    evidence = nominate_changed_verification(
        tmp_path, ("feature.py", "tests/test_feature.py")
    )
    assert evidence["owner_coverage"] == "not-claimed"
    changed = {row["changed_path"]: row for row in evidence["observations"]}
    assert changed["tests/test_feature.py"]["state"] == "CHANGED_TEST"
    assert changed["feature.py"]["state"] == "LINKED"
    linked = changed["feature.py"]["nominations"]
    assert any(
        relation["relation_kind"] == "direct-reference"
        for relation in changed["feature.py"]["changed_set"]["changes"][0][
            "relationships"
        ]
    )
    assert any(
        row["nomination"]["verification_target"]["path"] == "tests/test_feature.py"
        for row in linked
    )


@pytest.mark.process
@pytest.mark.parametrize("suffix", ("py", "ts"))
def test_copied_fixture_evidence_reaches_exact_native_execution_in_admitted_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    root = tmp_path / "source"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    fixture = f"backend/tests/fixtures/application/value.{suffix}"
    copier = "backend/tests/test_copy.py"
    independent = "backend/tests/test_independent.py"
    contents = {
        "py": "VALUE = 42\n",
        "ts": "export const VALUE = 42;\n",
    }
    files = {
        ".gitignore": "__pycache__/\n",
        "backend/pyproject.toml": (
            '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
            'markers = ["daily", "slow", "certification"]\n'
        ),
        copier: (
            "from pathlib import Path\nfrom shutil import copytree\n"
            "ROOT = Path(__file__).resolve().parents[2]\n"
            "def test_copied_input(tmp_path):\n"
            '    target = copytree(ROOT / "backend/tests/fixtures/application", tmp_path / "app")\n'
            '    assert (target / "value.py").read_text() == "VALUE = 42\\n"\n'
            '    assert (target / "value.ts").read_text() == "export const VALUE = 42;\\n"\n'
        ),
        independent: (
            "import pytest\n"
            "def test_independent():\n    assert False\n"
            "@pytest.mark.daily\ndef test_daily():\n    assert False\n"
        ),
        **{
            f"backend/tests/fixtures/application/value.{kind}": content.replace(
                "42", "41"
            )
            if kind == suffix
            else content
            for kind, content in contents.items()
        },
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    owner._git(root, "init", "-q")
    owner._git(root, "add", ".")
    owner._git(
        root,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "copied fixture baseline",
    )
    baseline = run_command(
        sys.executable,
        "-I",
        "-B",
        "-m",
        "pytest",
        "-q",
        "-c",
        "backend/pyproject.toml",
        copier,
        cwd=root,
        timeout=30,
        require_process_group_quiescence=True,
    )
    assert baseline.returncode == 1 and "1 failed" in baseline.stdout
    assert baseline.supervisor.final_process_group_quiescent is True

    (root / fixture).write_text(contents[suffix], encoding="utf-8")
    (root / independent).write_text(
        files[independent].replace("assert False", "assert True", 1), encoding="utf-8"
    )
    plan = owner.admit_change(root, base="HEAD")
    assert plan.changed_paths == tuple(sorted((fixture, independent)))
    assert plan.pytest == tuple(sorted((copier, independent)))
    assert plan.unverified == ()
    assert VERIFICATION_SUPPORT_OBLIGATION in plan.obligations
    row = next(
        row for row in plan.evidence["observations"] if row["changed_path"] == fixture
    )
    assert row["qualification"]["completeness"] == "incomplete"
    assert row["qualification"]["negative_evidence_admissible"] is False
    assert plan.evidence["owner_coverage"] == "not-claimed"
    assert bounded_verification_support_targets(row) == frozenset({copier})
    owner.require_merge_selection(root, plan)

    result = owner.execute_change(
        root, plan, mode="merge", workers=1, phase="behavioral"
    )

    assert result["status"] == "CHECKS_PASSED", result
    native = result["outcomes"][0]["native_report"]
    selected = sorted(
        (copier + "::test_copied_input", independent + "::test_independent")
    )
    assert (
        native["source_identity"]
        == plan.source_identity
        == canonical_source_identity(root)
    )
    assert native["native_collection"]["deselected"] == [independent + "::test_daily"]
    receipt = native["membership_receipt"]
    assert receipt["selected"] == receipt["passed"] == selected
    assert receipt["terminal_success"] is True
    assert (
        receipt["terminal_membership_identity"]
        == receipt["selected_membership_identity"]
    )
    assert receipt["missing"] == receipt["duplicates"] == receipt["extras"] == []
    require_verification_support_proof(
        plan.model_dump(mode="json"), plan.evidence, {copier, independent}
    )
    with pytest.raises(ValueError, match="executed qualified consumer"):
        require_verification_support_proof(
            plan.model_dump(mode="json"), plan.evidence, {independent}
        )
    (root / fixture).write_text(contents[suffix].replace("42", "43"), encoding="utf-8")
    with pytest.raises(ValueError, match="source changed after admission"):
        owner.execute_change(root, plan, mode="merge", workers=1, phase="behavioral")
    (root / copier).write_text(
        files[copier].replace(
            'tmp_path / "app")',
            'tmp_path / "app", ignore=lambda _directory, names: names)',
        ),
        encoding="utf-8",
    )
    uncertain = owner.admit_change(root, base="HEAD")
    unknown = next(
        row
        for row in uncertain.evidence["observations"]
        if row["changed_path"] == fixture
    )
    assert unknown["state"] == "UNAVAILABLE"
    assert unknown["qualification"]["negative_evidence_admissible"] is False
    assert f"NO_QUALIFIED_VERIFIER:{fixture}" in uncertain.unverified
    assert independent in uncertain.pytest
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(root, uncertain)


def test_supported_hashmarks_adapter_reconciles_stale_contributor_without_partial_rows(
    tmp_path: Path,
) -> None:
    (tmp_path / "feature.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    verifier = tests / "test_feature.py"
    verifier.write_text(
        "from feature import answer\ndef test_answer():\n    assert answer() == 42\n",
        encoding="utf-8",
    )
    (tests / "test_other.py").write_text(
        "def test_other():\n    assert True\n", encoding="utf-8"
    )
    (tests / "test_policy.py").write_text(
        "def test_policy():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n", encoding="utf-8"
    )
    changed = ("tests/test_other.py", "feature.py")
    required = ("tests/test_policy.py",)
    baseline = nominate_changed_verification(tmp_path, changed, required=required)
    original = baseline["observations"][1]["nominations"]
    before = next(
        row["nomination"]["source_member_revision"]
        for row in original
        if row["nomination"]["verification_target"]["path"] == "tests/test_feature.py"
    )
    # The map is warm. A later nominated contributor now has different bytes,
    # after required proof and the first changed-test row have been observed.
    with verifier.open("a", encoding="utf-8") as stream:
        stream.write("\n# Current verifier source.\n")
    evidence = nominate_changed_verification(tmp_path, changed, required=required)
    assert (
        evidence["producer_implementation_identity"]
        == baseline["producer_implementation_identity"]
    )
    assert evidence["owner_coverage"] == "not-claimed"
    assert [row["changed_path"] for row in evidence["observations"]] == list(changed)
    assert len(evidence["required_checks"]) == 1
    assert (
        evidence["required_checks"][0]["nomination"]["verification_target"]["path"]
        == required[0]
    )
    observed = evidence["observations"][1]
    assert observed["state"] == "LINKED"
    assert observed["qualification"] == baseline["observations"][1]["qualification"]
    refreshed = next(
        row["nomination"]["source_member_revision"]
        for row in observed["nominations"]
        if row["nomination"]["verification_target"]["path"] == "tests/test_feature.py"
    )
    assert refreshed != before


def test_generated_contracts_use_their_producer_owner_without_per_shard_impact_queries(
    repository: Path,
) -> None:
    api = repository / "backend/src/oh_goon/api/example.py"
    api.parent.mkdir(parents=True)
    api.write_text("answer = 1\n", encoding="utf-8")
    generated = repository / "generated/frontend/models.ts"
    generated.parent.mkdir(parents=True)
    generated.write_text("export type Answer = number;\n", encoding="utf-8")
    seen: list[tuple[str, ...]] = []

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        seen.append(paths)
        return _evidence(paths)

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert seen == [("backend/src/oh_goon/api/example.py",)]
    assert {"generated", "frontend"} <= set(plan.static)
    assert not plan.unverified
    api.unlink()
    seen.clear()
    derived_only = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert seen == []
    assert derived_only.behavioral_status == "REQUIRED"
    assert not derived_only.unverified


def test_standalone_project_nominations_never_use_the_backend_interpreter(
    repository: Path,
) -> None:
    (repository / "behavior.py").write_text("answer = 1\n", encoding="utf-8")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for projection in evidence["observations"][0]["nominations"]:
            projection["nomination"]["verification_target"]["path"] = (
                "templates/goons/ml/iris-train/tests/test_training.py"
            )
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert not plan.pytest and not plan.project_pytest
    assert "project_pytest_admission" not in plan.evidence
    assert any(
        reason.startswith("NATIVE_PROJECT_CONTEXT_REQUIRED:")
        for reason in plan.unverified
    )


def _configured_project_test(repository: Path) -> str:
    relative = "templates/goons/ml/iris-train"
    project = repository / relative
    (project / "tests").mkdir(parents=True)
    for name in ("pyproject.toml", "uv.lock", "goon.yml"):
        (project / name).write_bytes((owner.ROOT / relative / name).read_bytes())
    (project / "tests/test_training.py").write_text(
        "def test_training():\n    assert True\n"
    )
    owner._git(repository, "add", relative)
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "native project authority",
    )
    target = relative + "/tests/test_dataset.py"
    (repository / target).write_text("def test_dataset():\n    assert True\n")
    return target


def _project_test_evidence(paths: tuple[str, ...]) -> dict[str, Any]:
    evidence = _evidence(paths)
    for row in evidence["observations"]:
        if row["changed_path"].startswith("templates/goons/ml/iris-train/"):
            row["state"] = "CHANGED_TEST"
            row["nominations"] = [
                {
                    "workspace_prefix": "templates/goons/ml/iris-train/",
                    "nomination": {
                        "available": True,
                        "runner_evidence": "pytest",
                        "verification_target": {"path": "tests/test_dataset.py"},
                    },
                }
            ]
    return evidence


def _project_collection(
    _root: Path, targets: tuple[str, ...], *, marker: str, source_identity: str
) -> list[dict[str, Any]]:
    return [
        {
            "project": "templates/goons/ml/iris-train",
            "context": {"marker": marker, "source_identity": source_identity},
            "collection": {
                "selected": [
                    {
                        "file": target,
                        "selector": target + "::TestDataset::test_native[valid]",
                    }
                    for target in targets
                ],
                "deselected": [],
            },
        }
    ]


def test_configured_project_advice_is_collected_once_in_its_native_context(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _configured_project_test(repository)
    backend = repository / "backend/tests/unit/services/test_changed.py"
    backend.parent.mkdir(parents=True)
    backend.write_text("def test_changed():\n    assert True\n")
    observed: list[tuple[str, ...]] = []

    def collect(
        root: Path, targets: tuple[str, ...], **options: Any
    ) -> list[dict[str, Any]]:
        assert root == repository
        assert options == {
            "marker": owner._MERGE_MARKER,
            "source_identity": "sha256:" + "a" * 64,
        }
        observed.append(targets)
        return _project_collection(root, targets, **options)

    monkeypatch.setattr(python_project_checks, "collect_project_pytest", collect)
    plan = owner.admit_change(
        repository,
        base="HEAD",
        nominator=lambda _root, paths: _project_test_evidence(paths),
    )

    assert observed == [(target,)]
    assert plan.project_pytest == (target + "::TestDataset::test_native[valid]",)
    assert plan.pytest and all(
        path.startswith("backend/tests/") for path in plan.pytest
    )
    assert not plan.unverified
    assert (
        plan.evidence["project_pytest_admission"][0]["collection"]["selected"][0][
            "file"
        ]
        == target
    )
    assert (
        plan.evidence["observations"]
        == _project_test_evidence(plan.changed_paths)["observations"]
    )
    owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize("failure", ("unavailable", "no-packets"))
def test_unavailable_project_collection_refuses_without_backend_fallback(
    repository: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    target = _configured_project_test(repository)

    def collect(*_args: Any, **_options: Any) -> list[dict[str, Any]]:
        if failure == "unavailable":
            raise ValueError("native project environment unavailable")
        return []

    monkeypatch.setattr(python_project_checks, "collect_project_pytest", collect)
    monkeypatch.setattr(
        owner,
        "collect_native_pytest",
        lambda *_args, **_options: pytest.fail(
            "project advice reached backend collection"
        ),
    )
    plan = owner.admit_change(
        repository,
        base="HEAD",
        nominator=lambda _root, paths: _project_test_evidence(paths),
    )

    assert not plan.pytest and not plan.project_pytest
    assert f"NATIVE_PROJECT_CONTEXT_REQUIRED:{target}" in plan.unverified
    assert "project_pytest_admission" not in plan.evidence
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize("remaining", ("empty", "deselected", "other-test"))
def test_project_changed_test_requires_its_own_selected_native_members(
    repository: Path, monkeypatch: pytest.MonkeyPatch, remaining: str
) -> None:
    target = _configured_project_test(repository)

    def collect(
        root: Path, targets: tuple[str, ...], **options: Any
    ) -> list[dict[str, Any]]:
        packets = _project_collection(root, targets, **options)
        row = packets[0]["collection"]["selected"].pop()
        if remaining == "deselected":
            packets[0]["collection"]["deselected"].append(row)
        elif remaining == "other-test":
            other = "templates/goons/ml/iris-train/tests/test_training.py"
            packets[0]["collection"]["selected"].append(
                {"file": other, "selector": other + "::test_training"}
            )
        return packets

    monkeypatch.setattr(python_project_checks, "collect_project_pytest", collect)
    plan = owner.admit_change(
        repository,
        base="HEAD",
        nominator=lambda _root, paths: _project_test_evidence(paths),
    )

    assert f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{target}" in plan.unverified
    assert target not in {member.split("::", 1)[0] for member in plan.project_pytest}
    assert "project_pytest_admission" in plan.evidence
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize(
    "fault", ("marker", "missing-admission", "missing-member", "duplicate-member")
)
def test_project_plan_context_or_membership_drift_refuses_before_execution(
    repository: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    _configured_project_test(repository)
    monkeypatch.setattr(
        python_project_checks, "collect_project_pytest", _project_collection
    )
    plan = owner.admit_change(
        repository,
        base="HEAD",
        nominator=lambda _root, paths: _project_test_evidence(paths),
    )
    members = set(plan.project_pytest)
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    monkeypatch.setattr(
        python_project_checks,
        "require_project_pytest_admission",
        lambda *_args, **_options: members,
    )
    owner.require_current_plan(repository, plan)
    evidence = copy.deepcopy(plan.evidence)
    if fault == "marker":
        evidence["project_pytest_admission"][0]["context"]["marker"] = "daily"
        invalid = plan.model_copy(update={"evidence": evidence})
    elif fault == "missing-admission":
        evidence.pop("project_pytest_admission")
        invalid = plan.model_copy(update={"evidence": evidence})
    else:
        invalid = plan.model_copy(
            update={
                "project_pytest": ()
                if fault == "missing-member"
                else (*plan.project_pytest, *plan.project_pytest)
            }
        )

    def forbidden(*_args: Any, **_options: Any) -> Any:
        pytest.fail("changed native project authority reached execution")

    monkeypatch.setattr(owner, "_commands", forbidden)
    monkeypatch.setattr(python_project_checks, "execute_project_pytest", forbidden)
    with pytest.raises(ValueError, match="Native project"):
        owner.execute_change(repository, invalid, mode="focused", workers=1)


def test_project_execution_and_aggregation_delegate_the_same_admitted_membership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = "templates/goons/ml/iris-train/tests/test_dataset.py"
    source = "sha256:" + "c" * 64
    admissions = _project_collection(
        tmp_path, (target,), marker=owner._MERGE_MARKER, source_identity=source
    )
    member = admissions[0]["collection"]["selected"][0]["selector"]
    plan = _phase_test_plan().model_copy(
        update={
            "static": (),
            "pytest": (),
            "frontend": (),
            "project_pytest": (member,),
            "evidence": {"project_pytest_admission": admissions},
        }
    )
    native = _phase_test_parts(plan.model_copy(update={"pytest": (member,)}))[1][
        "outcomes"
    ][-1]["native_report"]
    outcome = {
        "owner": "Native project pytest",
        "project": admissions[0]["project"],
        "context": admissions[0]["context"],
        "returncode": 0,
        "native_report": native,
    }
    executed = []
    validated = []

    def execute(
        root: Path, packets: list[dict[str, Any]], **options: Any
    ) -> list[dict[str, Any]]:
        executed.append((root, packets, options))
        return [outcome]

    def validate(
        root: Path,
        packets: list[dict[str, Any]],
        outcomes: list[dict[str, Any]],
        **options: Any,
    ) -> tuple[set[str], set[str]]:
        validated.append((root, packets, outcomes, options))
        return {target}, {member}

    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    monkeypatch.setattr(python_project_checks, "execute_project_pytest", execute)
    monkeypatch.setattr(
        python_project_checks, "require_project_pytest_outcomes", validate
    )
    monkeypatch.setattr(
        owner,
        "run_command",
        lambda *_args, **_options: pytest.fail(
            "project tests must not use backend Python"
        ),
    )
    result = owner.execute_change(
        tmp_path, plan, mode="merge", workers=1, phase="behavioral"
    )
    assert result["status"] == "CHECKS_PASSED" and result["outcomes"] == [outcome]
    part = {**result, "phase": "behavioral", "plan": plan.model_dump(mode="json")}
    assert owner.aggregate_change(tmp_path, plan, [part], mode="merge") == result
    assert executed == [(tmp_path, admissions, {"source_identity": source})]
    assert len(validated) == 2
    assert all(
        row == (tmp_path, admissions, [outcome], {"source_identity": source})
        for row in validated
    )


@pytest.mark.parametrize("mode", ["focused", "merge"])
def test_execution_uses_original_native_batch_membership_without_full_targets(
    mode: str,
) -> None:
    root = owner.ROOT
    head = owner._git(root, "rev-parse", "HEAD").strip()
    plan = owner.ChangeVerificationPlan(
        base=head,
        candidate=head,
        source_identity=canonical_source_identity(root),
        changed_paths=("backend/src/oh_goon/core/errors.py",),
        static=(),
        pytest=("backend/tests/unit/core/test_error_kinds.py",),
        frontend=(),
        unverified=(),
        evidence={},
        behavioral_status="REQUIRED",
        policy_status="ORDINARY",
    )
    result = owner.execute_change(root, plan, mode=mode, workers=1)
    assert result["status"] == "CHECKS_PASSED"
    native = result["outcomes"][0]["native_report"]
    assert native["fail_fast"] is True
    assert native["fail_fast_triggered"] is False
    assert native["stop_reason"] is None
    receipt = native["membership_receipt"]
    assert receipt["selected"] == receipt["passed"]
    assert not receipt["non_passed"]


@pytest.mark.parametrize(
    ("relative", "expected_static"),
    (
        ("README.md", {"architecture"}),
        ("backend/README.md", {"architecture", "python"}),
        ("backend/src/oh_goon/README.md", {"architecture", "python"}),
        ("scripts/README.md", {"architecture"}),
        ("frontend/README.md", {"architecture", "frontend"}),
        ("frontend/src/README.md", {"architecture", "frontend"}),
    ),
)
def test_owning_readme_uses_required_policy_proof_with_real_source_and_nominations(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    relative: str,
    expected_static: set[str],
) -> None:
    monkeypatch.setattr(owner, "canonical_source_identity", canonical_source_identity)
    readme = repository / relative
    readme.parent.mkdir(parents=True, exist_ok=True)
    readme.write_text("Original contributor command guidance.\n", encoding="utf-8")
    for selected in VERIFICATION_POLICY_TESTS:
        test = repository / selected
        test.parent.mkdir(parents=True, exist_ok=True)
        test.write_text(
            "def test_policy_fixture() -> None:\n    assert True\n", encoding="utf-8"
        )
    owner._git(repository, "add", ".")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "governing source fixture",
    )
    readme.write_text("Updated contributor command guidance.\n", encoding="utf-8")
    actual = nominate_changed_verification(
        repository, (), required=VERIFICATION_POLICY_TESTS
    )

    def nominate(
        _root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        assert paths == (relative,)
        assert required == VERIFICATION_POLICY_TESTS
        result = copy.deepcopy(actual)
        result["observations"] = [
            {"changed_path": relative, "state": "UNAVAILABLE", "stale": False}
        ]
        return result

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert plan.changed_paths == (relative,)
    assert plan.source_identity == canonical_source_identity(repository)
    assert plan.behavioral_status == "REQUIRED"
    assert plan.policy_status == "REVIEW_REQUIRED"
    assert plan.obligations == ("verification-policy protection",)
    assert set(plan.pytest) == set(VERIFICATION_POLICY_TESTS)
    assert set(plan.static) == expected_static
    assert not plan.unverified
    assert plan.evidence["owner_coverage"] == "not-claimed"

    def missing(
        _root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        result = nominate(_root, paths, required=required)
        result["required_checks"].pop()
        return result

    assert (
        "VERIFICATION_POLICY_PROTECTION_UNAVAILABLE"
        in owner.admit_change(repository, base="HEAD", nominator=missing).unverified
    )

    def stale(
        _root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        result = nominate(_root, paths, required=required)
        result["observations"][0]["stale"] = True
        return result

    assert (
        f"NO_QUALIFIED_VERIFIER:{relative}"
        in owner.admit_change(repository, base="HEAD", nominator=stale).unverified
    )


@pytest.mark.parametrize(
    "relative",
    (
        "docs/development/REAL_LIFECYCLE_QA.md",
        "docs/development/REAL_LIFECYCLE_QA.yml",
    ),
)
def test_qa_policy_change_admits_actual_required_producer_checks(
    repository: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    monkeypatch.setattr(owner, "canonical_source_identity", canonical_source_identity)
    selected = repository / relative
    selected.parent.mkdir(parents=True)
    selected.write_text("policy: original qualification guidance\n", encoding="utf-8")
    expected = (
        *VERIFICATION_POLICY_TESTS,
        "scripts/tests/test_real_lifecycle_qa_contract.py",
    )
    for path in expected:
        check = repository / path
        check.parent.mkdir(parents=True, exist_ok=True)
        check.write_text(
            "def test_policy_contract():\n    assert True\n", encoding="utf-8"
        )
    owner._git(repository, "add", ".")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "qualification policy fixture",
    )
    selected.write_text("policy: updated qualification guidance\n", encoding="utf-8")
    plan = owner.admit_change(repository, base="HEAD")
    assert plan.changed_paths == (relative,)
    assert plan.behavioral_status == "REQUIRED"
    assert plan.policy_status == "REVIEW_REQUIRED"
    assert plan.obligations == (
        "verification-policy protection",
        "real-lifecycle QA protection",
    )
    assert set(plan.pytest) == set(expected)
    assert not plan.unverified
    assert plan.source_identity == canonical_source_identity(repository)
    assert plan.evidence["owner_coverage"] == "not-claimed"
    checks = plan.evidence["required_checks"]
    assert len(checks) == len(expected)
    for projection in checks:
        nomination = projection["nomination"]
        assert nomination["available"] is True
        assert nomination["runner_evidence"] == "pytest"
        assert nomination["source_member_revision"]
        assert nomination["verification_target"]["path"] in expected

    def missing_qa(
        root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        evidence = nominate_changed_verification(root, paths, required=required)
        evidence["required_checks"] = [
            row
            for row in evidence["required_checks"]
            if row["nomination"]["verification_target"]["path"] != expected[-1]
        ]
        return evidence

    incomplete = owner.admit_change(repository, base="HEAD", nominator=missing_qa)
    assert "VERIFICATION_POLICY_PROTECTION_UNAVAILABLE" in incomplete.unverified


@pytest.mark.parametrize("proof", ("complete", "missing", "deselected"))
@pytest.mark.parametrize(
    ("relative", "material_check"),
    (
        (
            "docs/certification/answers/11-startup-certification.yml",
            "scripts/tests/test_repository_understanding_blueprint.py",
        ),
        (
            "docs/certification/answers/benchmark-integrity.yml",
            "scripts/tests/test_repository_understanding_benchmark_registry.py",
        ),
    ),
)
def test_private_grader_material_uses_checks_without_repository_evidence(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    proof: str,
    relative: str,
    material_check: str,
) -> None:
    selected = repository / relative
    selected.parent.mkdir(parents=True)
    selected.write_text("grader-only answer truth\n", encoding="utf-8")
    expected = (*VERIFICATION_POLICY_TESTS, material_check)

    def nominate(
        _root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        assert paths == ()
        assert required == expected
        evidence = _evidence(paths)
        evidence["required_checks"] = [
            {
                "nomination": {
                    "available": True,
                    "runner_evidence": "pytest",
                    "verification_target": {"path": path},
                }
            }
            for path in required
            if proof != "missing" or path != material_check
        ]
        return evidence

    if proof == "deselected":

        def collect(paths: tuple[Path, ...], **options: Any) -> NativePytestCollection:
            native = _synthetic_pytest_collection(paths, [], **options)
            return NativePytestCollection(
                tuple(row for row in native.selected if row["file"] != material_check),
                tuple(row for row in native.selected if row["file"] == material_check),
            )

        monkeypatch.setattr(owner, "collect_native_pytest", collect)

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert plan.changed_paths == (relative,)
    assert plan.behavioral_status == "REQUIRED"
    assert plan.policy_status == "REVIEW_REQUIRED"
    assert plan.obligations == (
        "verification-policy protection",
        "grader answer-material protection",
    )
    assert plan.evidence["observations"] == []
    assert "documentation_policy" not in plan.evidence
    if proof == "complete":
        assert set(plan.pytest) == set(expected)
        assert not plan.unverified
        owner.require_merge_selection(repository, plan)
    else:
        assert "VERIFICATION_POLICY_PROTECTION_UNAVAILABLE" in plan.unverified
        with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
            owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize(
    "relative",
    (
        "docs/certification/answers/nested/11-startup-certification.yml",
        "docs/certification/answers/nested/benchmark-integrity.yml",
        "docs/certification/answers/benchmark-integrity.yaml",
        "docs/certification/answers/question-audit.yml",
        "docs/certification/answers/question-lifecycle.yml",
        "docs/certification/answers/unknown.yml",
    ),
)
def test_grader_section_proof_does_not_admit_other_private_material(
    repository: Path, relative: str
) -> None:
    selected = repository / relative
    selected.parent.mkdir(parents=True)
    selected.write_text("unqualified material\n", encoding="utf-8")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[])
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert f"NO_QUALIFIED_VERIFIER:{relative}" in plan.unverified


@pytest.mark.parametrize(
    ("relative", "reason"),
    (
        ("docs/certification/questions.md", "NO_QUALIFIED_VERIFIER"),
        ("docs/development/REAL_LIFECYCLE_QA.extra.yml", "NO_QUALIFIED_VERIFIER"),
        ("backend/tests/factories/qa.py", "SHARED_FIXTURE_CONSUMER_SCOPE_UNVERIFIED"),
    ),
)
def test_qa_policy_protection_does_not_qualify_other_unknown_scope(
    repository: Path, relative: str, reason: str
) -> None:
    qa = repository / "docs/development/REAL_LIFECYCLE_QA.md"
    qa.parent.mkdir(parents=True)
    qa.write_text("Current qualification policy.\n", encoding="utf-8")
    unknown = repository / relative
    unknown.parent.mkdir(parents=True, exist_ok=True)
    unknown.write_text(
        "def qa_fixture():\n    return 42\n"
        if unknown.suffix == ".py"
        else "proof: unqualified\n"
        if unknown.suffix == ".yml"
        else "```sh\nprintf verify\n```\n",
        encoding="utf-8",
    )

    def nominate(
        _root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            if "/tests/factories/" not in row["changed_path"]:
                row.update(state="UNAVAILABLE", nominations=[])
        evidence["required_checks"] = [
            {"nomination": {"available": True, "verification_target": {"path": path}}}
            for path in required
        ]
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    assert "scripts/tests/test_real_lifecycle_qa_contract.py" in plan.pytest
    assert f"{reason}:{relative}" in plan.unverified


def _support_evidence(paths: tuple[str, ...]) -> dict[str, Any]:
    evidence = _evidence(paths)
    for row in evidence["observations"]:
        source = row["changed_path"]
        revision = "c" * 64
        member = {"path": source, "state": "known-present", "member_revision": revision}
        relationships = []
        targets = []
        for index, projected in enumerate(row["nominations"]):
            nomination = projected["nomination"]
            if source.startswith("frontend/"):
                nomination.update(
                    runner_evidence="vitest",
                    verification_target={
                        "path": f"frontend/src/support{index}.test.ts"
                    },
                )
            nomination["source_member_revision"] = "d" * 64
            target = nomination["verification_target"]["path"]
            relationship = {
                "source": source,
                "target": target,
                "relation_kind": "direct-reference",
                "reference_evidence": {"direct_reference": True},
                "supporting_source_members": [
                    member,
                    {
                        "path": target,
                        "state": "known-present",
                        "member_revision": "d" * 64,
                    },
                ],
            }
            projected.pop("relationship")
            projected["relationships"] = [relationship]
            relationships.append(relationship)
            targets.append({"path": target, "nomination": nomination})
        row["changed_set"] = {
            "changed_paths": [source],
            "freshness": "unknown",
            "negative_evidence_admissible": False,
            "changes": [
                {
                    "path": source,
                    "classification": {
                        "kind": "verification-support",
                        "source_member_revision": revision,
                    },
                    "source": {"member": member},
                    "consumer_scope": row["qualification"],
                    "relationships": relationships,
                }
            ],
            "targets": targets,
        }
    return evidence


@pytest.mark.parametrize(
    "relative",
    ("backend/tests/factories/support.py", "frontend/e2e/fixtures/support.ts"),
)
def test_bounded_support_admission_preserves_unknown_scope_and_requires_real_consumers(
    repository: Path, relative: str
) -> None:
    support = repository / relative
    support.parent.mkdir(parents=True)
    support.write_text(
        "export const value = 42;\n"
        if relative.endswith(".ts")
        else "def value():\n    return 42\n"
    )

    plan = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _support_evidence(paths)
    )

    assert not plan.unverified
    assert VERIFICATION_SUPPORT_OBLIGATION in plan.obligations
    observation = plan.evidence["observations"][0]
    assert observation["qualification"]["completeness"] == "incomplete"
    assert observation["qualification"]["negative_evidence_admissible"] is False
    assert plan.evidence["owner_coverage"] == "not-claimed"
    selected_files = {path.split("::", 1)[0] for path in plan.pytest} | set(
        plan.frontend
    )
    require_verification_support_proof(
        plan.model_dump(mode="json"), plan.evidence, selected_files
    )
    with pytest.raises(ValueError, match="executed qualified consumer"):
        require_verification_support_proof(
            plan.model_dump(mode="json"), plan.evidence, set()
        )
    missing_obligation = plan.model_dump(mode="json")
    missing_obligation["obligations"] = []
    with pytest.raises(ValueError, match="executed qualified consumer"):
        require_verification_support_proof(
            missing_obligation, plan.evidence, selected_files
        )


@pytest.mark.parametrize(
    "fault",
    (
        "unknown-role",
        "stale",
        "source-revision",
        "target-revision",
        "unqualified-reference",
        "missing-relationship",
        "unrelated-target",
        "overclaimed-scope",
    ),
)
def test_bounded_support_proof_rejects_unknown_or_rebound_relationships(
    fault: str,
) -> None:
    row = _support_evidence(("backend/tests/factories/support.py",))["observations"][0]
    assert bounded_verification_support_targets(row)
    change = row["changed_set"]["changes"][0]
    if fault == "unknown-role":
        change["classification"]["kind"] = "unknown"
    elif fault == "stale":
        row["changed_set"]["freshness"] = "stale"
    elif fault == "source-revision":
        change["classification"]["source_member_revision"] = "e" * 64
    elif fault == "target-revision":
        row["nominations"][0]["nomination"]["source_member_revision"] = "e" * 64
    elif fault == "unqualified-reference":
        change["relationships"][0]["reference_evidence"]["direct_reference"] = False
    elif fault == "missing-relationship":
        change["relationships"].clear()
    elif fault == "unrelated-target":
        row["nominations"][0]["nomination"]["verification_target"]["path"] = "other.py"
    else:
        row["qualification"] = {"completeness": "complete"}
    assert not bounded_verification_support_targets(row)


def test_bounded_support_without_native_selected_consumers_stays_unverified(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relative = "backend/tests/factories/support.py"
    support = repository / relative
    support.parent.mkdir(parents=True)
    support.write_text("def value():\n    return 42\n")
    monkeypatch.setattr(
        owner,
        "collect_native_pytest",
        lambda _paths, **_options: NativePytestCollection((), ()),
    )

    plan = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _support_evidence(paths)
    )

    assert f"SHARED_FIXTURE_CONSUMER_SCOPE_UNVERIFIED:{relative}" in plan.unverified
    assert not plan.pytest


@pytest.mark.parametrize("cadence", ("selected", "empty", "deselected"))
def test_mixed_changed_tests_keep_their_native_runner_execution_obligations(
    repository: Path, monkeypatch: pytest.MonkeyPatch, cadence: str
) -> None:
    python = "backend/tests/unit/test_value.py"
    frontend = "frontend/src/value.test.ts"
    for relative, text in (
        (python, "def test_value():\n    assert True\n"),
        (frontend, "it('value', () => expect(true).toBe(true));\n"),
    ):
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if cadence != "selected":

        def without_selected(
            paths: tuple[Path, ...], **options: Any
        ) -> NativePytestCollection:
            collection = _synthetic_pytest_collection(paths, [], **options)
            return NativePytestCollection(
                (), collection.selected if cadence == "deselected" else ()
            )

        monkeypatch.setattr(owner, "collect_native_pytest", without_selected)

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(
                state="CHANGED_TEST",
                nominations=[
                    {
                        "nomination": {
                            "available": True,
                            "runner_evidence": "pytest"
                            if row["changed_path"] == python
                            else "vitest",
                            "verification_target": {"path": row["changed_path"]},
                        },
                        "workspace_prefix": "",
                    }
                ],
            )
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)

    assert plan.frontend == (frontend,)
    assert f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{frontend}" not in plan.unverified
    if cadence != "selected":
        assert f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{python}" in plan.unverified
        assert not plan.pytest
    else:
        assert not plan.unverified
        assert plan.pytest == (python,)


@pytest.mark.parametrize("self_authority", ("missing", "unavailable"))
def test_related_pytest_cannot_discharge_a_changed_test_without_self_authority(
    repository: Path, self_authority: str
) -> None:
    changed = "backend/tests/unit/test_value.py"
    related = "backend/tests/unit/test_related.py"
    source = repository / changed
    source.parent.mkdir(parents=True)
    source.write_text("def test_value():\n    assert True\n")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            row.update(
                state="CHANGED_TEST",
                nominations=[
                    {
                        "nomination": {
                            "available": True,
                            "runner_evidence": "pytest",
                            "verification_target": {"path": related},
                        },
                        "workspace_prefix": "",
                    }
                ],
            )
            if self_authority == "unavailable":
                row["nominations"].append(
                    {
                        "nomination": {
                            "available": False,
                            "runner_evidence": "pytest",
                            "verification_target": {"path": changed},
                        },
                        "workspace_prefix": "",
                    }
                )
        return evidence

    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)

    assert related in plan.pytest
    assert f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{changed}" in plan.unverified
    assert changed not in plan.pytest


def _dependency_update(
    repository: Path, packages: tuple[str, ...] = ("ordinary-library",)
) -> tuple[str, bytes, str]:
    backend = repository / "backend"
    backend.mkdir(exist_ok=True)
    manifest = (
        '[project]\nname = "application"\nversion = "0"\nrequires-python = ">=3.12"\n'
        "dependencies = " + json.dumps([name + "==1" for name in packages]) + "\n"
    )
    lock = (
        'version = 1\nrevision = 1\n[[package]]\nname = "application"\nversion = "0"\n'
        'source = { editable = "." }\ndependencies = ['
        + ",".join("{ name = " + json.dumps(name) + " }" for name in packages)
        + "]\n"
        + "".join(
            "[[package]]\nname = "
            + json.dumps(name)
            + '\nversion = "1"\nsource = { registry = "https://pypi.org/simple" }\n'
            for name in packages
        )
    )
    (backend / "pyproject.toml").write_text(manifest, encoding="utf-8")
    (backend / "uv.lock").write_text(lock, encoding="utf-8")
    owner._git(repository, "add", "backend/pyproject.toml", "backend/uv.lock")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "dependency baseline",
    )
    base = owner._git(repository, "rev-parse", "HEAD").strip()
    (backend / "pyproject.toml").write_text(
        manifest.replace("==1", "==2"), encoding="utf-8"
    )
    (backend / "uv.lock").write_text(
        lock.replace('version = "1"', 'version = "2"'), encoding="utf-8"
    )
    return base, lock.encode("utf-8"), manifest


class _DependencyProducerFixture:
    """Freeze declared producer outputs for execution-policy tests only.

    Native packet qualification is exercised by the integration tests for
    changed dependency consumers. This double recognizes exact retained
    inputs; it does not reconstruct source relationships or dependency paths.
    """

    def __init__(self) -> None:
        self.deltas: dict[str, str] = {}
        self.verifications: dict[str, tuple[str, list[dict[str, Any]]]] = {}

    def retain(self, bundle: dict[str, Any]) -> None:
        before, after, delta = (
            bundle["before_observation"],
            bundle["after_observation"],
            bundle["delta"],
        )
        delta["selection_changes"] = {
            "added": _declared_selection_endpoints(after, delta["selections_added"]),
            "removed": [],
            "changed": [],
        }
        for key in (
            "inventory_added",
            "inventory_removed",
            "relationships_added",
            "relationships_removed",
        ):
            delta.setdefault(key, [])
        delta_identity = f"policy-fixture-delta-{len(self.deltas)}"
        delta["evidence_identity"] = delta_identity
        self.deltas[delta_identity] = json.dumps((delta, before, after), sort_keys=True)

        identity = f"policy-fixture-verification-{len(self.verifications)}"
        for packet in bundle["consumer_packets"]:
            packet["selected_node_ids"] = bundle["changed_node_ids"].copy()
        introduction = bundle.get("dependency_introductions", {})
        packet = {
            "evidence_identity": identity,
            "consumer_packet": copy.deepcopy(bundle["consumer_packets"][0]),
            "path_requests": copy.deepcopy(introduction.get("requests", [])),
            "path_queries": (
                [copy.deepcopy(introduction["queries"])] if introduction else []
            ),
        }
        for index, chain in enumerate(bundle["chains"]):
            chain.setdefault("consumer_node_id", chain["node_id"])
            chain.update(
                producer_verification_identity=identity, producer_chain_index=index
            )
        bundle["verification_packets"] = [packet]
        self.verifications[identity] = (
            json.dumps((packet, after), sort_keys=True),
            copy.deepcopy(bundle["chains"]),
        )

    def validate_delta(
        self, delta: dict[str, Any], before: dict[str, Any], after: dict[str, Any]
    ) -> dict[str, Any]:
        expected = self.deltas.get(delta.get("evidence_identity", ""))
        return {"valid": expected == json.dumps((delta, before, after), sort_keys=True)}

    def project(
        self, packet: dict[str, Any], observation: dict[str, Any]
    ) -> list[dict[str, Any]]:
        expected = self.verifications.get(packet.get("evidence_identity", ""))
        if expected is None or expected[0] != json.dumps(
            (packet, observation), sort_keys=True
        ):
            raise ValueError("Policy fixture producer rejected changed retained inputs")
        return copy.deepcopy(expected[1])


def _declared_selection_endpoints(
    after: dict[str, Any], nodes: list[str]
) -> list[dict[str, Any]]:
    """Declare neutral endpoint facts for the synthetic policy fixture."""
    components = {row["component_id"]: row for row in after["components"]}
    roots = {row["node_id"] for row in after.get("roots", [])}
    return [
        {
            "component": components[selection["component_id"]],
            "selection": selection,
            "component_selection_count": sum(
                row["component_id"] == selection["component_id"]
                for row in after["selections"]
            ),
            "inventory": [
                row
                for row in after.get("inventory", [])
                if row["node_id"] == selection["node_id"]
            ],
            "roots": [
                row
                for row in after.get("roots", [])
                if row["node_id"] == selection["node_id"]
            ],
            "incoming_relationships": [
                row
                for row in after.get("relationships", [])
                if row["target"] == selection["node_id"]
            ],
            "root_relationships": [
                row
                for row in after.get("relationships", [])
                if row["source"] in roots and row["target"] == selection["node_id"]
            ],
        }
        for selection in after["selections"]
        if selection["node_id"] in nodes
    ]


_dependency_producer: _DependencyProducerFixture | None = None


def _retain_declared_dependency_evidence(evidence: dict[str, Any]) -> None:
    if _dependency_producer is not None:
        _dependency_producer.retain(evidence["dependency_changes"])


def _dependency_evidence(
    paths: tuple[str, ...],
    *,
    required: tuple[str, ...],
    dependency_base: dict[str, Any] | None,
    packages: tuple[str, ...] = ("ordinary-library",),
) -> dict[str, Any]:
    evidence = _evidence(paths)
    evidence["required_checks"] = [
        {
            "nomination": {
                "available": True,
                "runner_evidence": "pytest",
                "verification_target": {"path": path},
            }
        }
        for path in required
    ]
    if dependency_base is None:
        return evidence
    before_identity, after_identity = "before-observation", "after-observation"
    binding = {"repository_identity": "candidate-repository", "generation": 1}
    metadata: list[dict[str, Any]] = []
    chains: list[dict[str, Any]] = []
    components: list[dict[str, Any]] = []
    selections: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    for index, package in enumerate(packages):
        node, old_node, component = (
            f"node-{index}",
            f"old-node-{index}",
            f"component-{index}",
        )
        source = f"backend/src/oh_goon/dependency_user_{index}.py"
        target = f"backend/tests/unit/integrations/test_dependency_user_{index}.py"
        consumer = {
            "source_path": source,
            "source_member": {
                "path": source,
                "state": "known-present",
                "member_revision": "a" * 64,
            },
            "distribution_state": "resolved-unique",
            "distribution_nodes": [node],
            "import_claim_authority": "source-observed-static-import",
        }
        relationship = {
            "source": source,
            "target": target,
            "relation_kind": "direct-reference",
            "evidence_identity": "native-relationship",
        }
        projected = {
            "workspace_prefix": "",
            "relationships": [relationship],
            "nomination": {
                "available": True,
                "runner_evidence": "pytest",
                "source_member_revision": "c" * 64,
                "verification_target": {"path": target},
            },
        }
        changed_verification = {
            "freshness": "unknown",
            "changed_paths": [source],
            "targets": [{"path": target, "nomination": projected["nomination"]}],
            "changes": [
                {
                    "path": source,
                    "relationships": [relationship],
                    "consumer_scope": {
                        "completeness": "incomplete",
                        "truncated": True,
                        "qualified_identity_ambiguous": True,
                        "negative_evidence_admissible": False,
                    },
                }
            ],
        }
        chains.append(
            {
                "node_id": node,
                "source_path": source,
                "consumer": consumer,
                "changed_verification": changed_verification,
                "nomination": projected,
            }
        )
        components.append(
            {"component_id": component, "name": package, "ecosystem": "pypi"}
        )
        selections.append({"node_id": node, "component_id": component, "version": "2"})
        transitions.append(
            {
                "component_id": component,
                "added": [{"node_id": node}],
                "removed": [{"node_id": old_node}],
                "changed": [],
            }
        )
        metadata.append(
            {
                "node_id": node,
                "component_id": component,
                "name": package,
                "version": "2",
                "discovery": "importlib.metadata.distributions",
                "distribution_root": "/native/environment/site-packages",
                "metadata_path": f"/native/environment/{package}.dist-info/METADATA",
                "record_path": f"/native/environment/{package}.dist-info/RECORD",
                "metadata_member_revision": "d" * 64,
                "record_member_revision": "e" * 64,
            }
        )
    nodes = [row["node_id"] for row in selections]
    source_paths = [chain["source_path"] for chain in chains]
    packet = {
        "observation_identity": after_identity,
        "repository_binding": binding,
        "selected_node_ids": nodes,
        "source_scope": {
            "paths": source_paths,
            "members": [chain["consumer"]["source_member"] for chain in chains],
            "unavailable": [],
            "completeness": "complete",
        },
        "consumers": [chain["consumer"] for chain in chains],
        "truncation": "complete",
    }
    bundle = {
        "schema": "oh-goon.changed-dependency-consumers/v1",
        "lock_path": "backend/uv.lock",
        "base_revision": dependency_base["base_revision"],
        "before_member_revision": "f" * 64,
        "before_observation": {"observation_identity": before_identity},
        "before_assessment": {"source_scope": {"source_equivalence": "mismatch"}},
        "after_observation": {
            "observation_identity": after_identity,
            "repository_binding": binding,
            "selections": selections,
            "components": components,
        },
        "after_assessment": {
            "source_scope": {
                "availability": "available",
                "freshness": "current",
                "source_equivalence": "proven",
            }
        },
        "delta": {
            "comparability": "comparable",
            "before_observation_identity": before_identity,
            "after_observation_identity": after_identity,
            "selections_added": nodes.copy(),
            "selections_removed": [f"old-node-{index}" for index in range(len(nodes))],
            "selections_changed": [],
            "components_added": [],
            "components_removed": [],
            "components_changed": [],
            "component_selection_transitions": transitions,
        },
        "changed_node_ids": nodes,
        "metadata": metadata,
        "environment": {
            "python_executable": "/native/environment/bin/python",
            "python_prefix": "/native/environment",
            "python_version": "3.12",
            "producer_implementation_identity": evidence[
                "producer_implementation_identity"
            ],
            "metadata_discovery": "importlib.metadata.distributions",
        },
        "consumer_packets": [packet],
        "consumer_scope": {
            "paths": source_paths,
            "completeness": "incomplete",
            "negative_evidence": "not-admissible",
            "reasons": ["explicit-source-scope"],
        },
        "source_selection": {
            "owner": "hashmarks.files.iter_files",
            "prefix": "backend/src",
            "suffix": ".py",
            "scope": "explicit-backend-runtime-python-sources",
            "consumer_completeness": "not-claimed",
        },
        "truncation": "complete",
        "chains": chains,
    }
    evidence["dependency_changes"] = bundle
    for row in evidence["observations"]:
        if row["changed_path"] == "backend/uv.lock":
            row.update(
                dependency_chain=chains,
                nominations=[chain["nomination"] for chain in chains],
            )
        elif row["changed_path"] == "backend/pyproject.toml":
            row.update(state="UNAVAILABLE", nominations=[])
    _retain_declared_dependency_evidence(evidence)
    return evidence


def _hashmarks_upgrade(repository: Path) -> str:
    _base, lock, manifest = _dependency_update(repository, ("hashmarks",))
    manifest = manifest.replace(
        "hashmarks==1", "hashmarks @ https://example.invalid/hashmarks-1.whl"
    )
    lock = lock.replace(
        b"revision = 1\n", b'revision = 1\nrequires-python = ">=3.12"\n'
    )
    (repository / "backend/pyproject.toml").write_text(manifest, encoding="utf-8")
    (repository / "backend/uv.lock").write_bytes(lock)
    owner._git(repository, "add", "backend")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "mandatory Hashmarks baseline",
    )
    base = owner._git(repository, "rev-parse", "HEAD").strip()
    (repository / "backend/pyproject.toml").write_text(
        manifest.replace("hashmarks-1.whl", "hashmarks-2.whl"), encoding="utf-8"
    )
    (repository / "backend/uv.lock").write_bytes(
        lock.replace(b'version = "1"', b'version = "2"')
    )
    return base


@pytest.mark.parametrize(
    "producer_rows", ("unavailable", "missing", "verification-support")
)
def test_mandatory_hashmarks_upgrade_requires_unchanged_native_non_target_artifacts(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    producer_rows: str,
) -> None:
    base = _hashmarks_upgrade(repository)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Hashmarks upgrades use native uv and runtime proof")

    monkeypatch.setattr(owner, "require_current_dependency_environment", forbidden)
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    observations: list[dict[str, Any]] = []

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        assert "dependency_base" not in options
        evidence = _dependency_evidence(paths, dependency_base=None, **options)
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[], stale=True)
            if (
                producer_rows == "verification-support"
                and row["changed_path"] == "backend/pyproject.toml"
            ):
                observed = _support_evidence((row["changed_path"],))["observations"][0]
                observed["nominations"] = []
                observed["changed_set"]["targets"] = []
                observed["changed_set"]["changes"][0]["relationships"] = []
                observed["changed_set"]["changes"][0]["classification"]["reason"] = (
                    "pytest-configuration"
                )
                row.clear()
                row.update(observed)
        if producer_rows == "missing":
            evidence["observations"] = []
        observations.extend(copy.deepcopy(evidence["observations"]))
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)
    owner.require_merge_selection(repository, plan)
    owner.require_current_plan(repository, plan)
    assert not plan.unverified
    assert plan.evidence["hashmarks_native_artifacts"]["equivalent"] is True
    assert (
        plan.evidence["hashmarks_native_artifacts"]["authority"] == "native-uv-export"
    )
    assert plan.evidence["observations"] == observations
    assert "dependency_changes" not in plan.evidence
    assert "dependency_admission" not in plan.evidence
    assert plan.evidence["hashmarks_upgrade"] == {
        "authority": "oh-goon-execution-policy",
        "scope": "mandatory-hashmarks-upgrade",
        "consumer_coverage": "not-claimed",
    }
    assert set(HASHMARKS_UPGRADE_TESTS) | set(VERIFICATION_POLICY_TESTS) == set(
        plan.pytest
    )
    assert HASHMARKS_UPGRADE_OBLIGATION in plan.obligations
    assert {"python", "package", "architecture"} <= set(plan.static)
    commands = {
        name: command for name, command, _cwd in owner._commands(repository, plan)
    }
    assert commands["Native package"] == (
        "make",
        "backend-lock-check",
        "backend-python-capability-check",
        "backend-package-build-check",
    )


def test_hashmarks_upgrade_rejects_native_non_target_artifact_change(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _hashmarks_upgrade(repository)
    lock_path = repository / "backend/uv.lock"
    lock = lock_path.read_bytes()
    lock_path.write_bytes(
        lock.replace(
            b'source = { registry = "https://pypi.org/simple" }\n',
            b'source = { registry = "https://pypi.org/simple" }\n'
            b'dependencies = [{ name = "new-transitive-component" }]\n',
            1,
        )
        + b'[[package]]\nname = "new-transitive-component"\nversion = "1"\n'
        + b'source = { registry = "https://pypi.org/simple" }\n'
    )
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        return _dependency_evidence(paths, dependency_base=None, **options)

    plan = owner.admit_change(repository, base=base, nominator=nominate)
    assert plan.evidence["hashmarks_native_artifacts"]["equivalent"] is False
    assert "HASHMARKS_NON_TARGET_ARTIFACT_CHANGED" in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


def test_hashmarks_upgrade_without_changed_lock_cannot_claim_equivalence(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _hashmarks_upgrade(repository)
    (repository / "backend/uv.lock").write_bytes(
        owner._base_lock_bytes(repository, base)
    )
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    plan = owner.admit_change(
        repository,
        base=base,
        nominator=lambda _root, paths, **options: _dependency_evidence(
            paths, dependency_base=None, **options
        ),
    )
    assert "HASHMARKS_ARTIFACT_EQUIVALENCE_UNVERIFIED" in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize("extra", ("manifest", "source", "pytest-config"))
def test_hashmarks_upgrade_does_not_qualify_unrelated_changes(
    repository: Path,
    extra: str,
) -> None:
    base = _hashmarks_upgrade(repository)
    if extra == "manifest":
        with (repository / "backend/pyproject.toml").open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write('\n[project.scripts]\nunrelated = "application:main"\n')
    elif extra == "pytest-config":
        with (repository / "backend/pyproject.toml").open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write('\n[tool.pytest.ini_options]\naddopts = "-q"\n')
    else:
        (repository / "behavior.py").write_text("value = 1\n", encoding="utf-8")

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        if extra in {"manifest", "pytest-config"}:
            assert "dependency_base" in options
        evidence = _dependency_evidence(
            paths, dependency_base=options.pop("dependency_base", None), **options
        )
        for row in evidence["observations"]:
            row.update(state="UNAVAILABLE", nominations=[])
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)
    if extra in {"manifest", "pytest-config"}:
        assert "hashmarks_upgrade" not in plan.evidence
        assert "DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED" in plan.unverified
    else:
        assert "NO_QUALIFIED_VERIFIER:behavior.py" in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


def _required_dependency_evidence(
    paths: tuple[str, ...], **options: Any
) -> dict[str, Any]:
    evidence = _dependency_evidence(paths, **options)
    bundle = evidence["dependency_changes"]
    after, delta = bundle["after_observation"], bundle["delta"]
    parent, child = "node-0", "introduced-node"
    after["selections"][0].update(contexts=["lock"], marker="")
    after["components"].append(
        {
            "component_id": "introduced-component",
            "name": "required-child",
            "ecosystem": "pypi",
        }
    )
    after["selections"].append(
        {
            "node_id": child,
            "component_id": "introduced-component",
            "version": "1",
            "contexts": ["lock"],
            "marker": "",
        }
    )
    edge = {
        "source": parent,
        "target": child,
        "kind": "dependency",
        "context": "lock",
        "marker": "",
        "effective_scope": "",
    }
    parent_edge = {**edge, "source": "application-node", "target": parent}
    after["relationships"] = [parent_edge, edge]
    after["roots"] = [{"node_id": "application-node", "context": "lock"}]
    after["inventory"] = [
        {"node_id": node, "context": "lock"}
        for node in ("application-node", parent, child)
    ]
    delta.update(
        components_added=["introduced-component"],
        inventory_added=[[parent, "lock"], [child, "lock"]],
        inventory_removed=[["old-node-0", "lock"]],
        relationships_added=[
            ["application-node", parent, "dependency", "lock", "", ""],
            [parent, child, "dependency", "lock", "", ""],
        ],
        relationships_removed=[
            ["application-node", "old-node-0", "dependency", "lock", "", ""]
        ],
    )
    delta["selections_added"].append(child)
    bundle["changed_node_ids"].append(child)
    metadata = copy.deepcopy(bundle["metadata"][0])
    metadata.update(
        node_id=child,
        component_id="introduced-component",
        name="required-child",
        version="1",
    )
    bundle["metadata"].append(metadata)
    child_chain = copy.deepcopy(bundle["chains"][0])
    child_chain.update(node_id=child, consumer_node_id=parent)
    bundle["chains"].append(child_chain)
    request = {
        "operation": "paths",
        "node_id": parent,
        "target_id": child,
        "context": "lock",
        "max_depth": 1,
        "max_results": 2,
        "max_visits": 64,
    }
    bundle["dependency_introductions"] = {
        "parent_node_id": parent,
        "node_ids": [child],
        "requests": [request],
        "edges": [edge],
        "queries": {
            "schema": "hashmarks.dependency-query-batch.v1",
            "observation_identity": after["observation_identity"],
            "authority": "qualified-external-observation",
            "results": [
                {
                    "schema": "hashmarks.dependency-query-result.v1",
                    "operation": "paths",
                    "context": "lock",
                    "result": [[parent, child]],
                    "completeness": "complete",
                    "negative_evidence": "not-applicable",
                    "omissions": [],
                    "authority": "qualified-external-observation",
                    "bounds": {
                        "max_depth": 1,
                        "max_results": 2,
                        "max_visits": 64,
                        "visited": 1,
                    },
                }
            ],
        },
    }
    _retain_declared_dependency_evidence(evidence)
    return evidence


def _synthetic_pytest_collection(
    paths: tuple[Path, ...], calls: list[tuple[str, ...]], **options: Any
) -> NativePytestCollection:
    invocation = options["invocation"]
    assert invocation.qualified
    assert invocation.config_file == invocation.cwd / "backend/pyproject.toml"
    assert options["marker"] == "not certification and not slow and not daily"
    files = tuple(path.relative_to(invocation.cwd).as_posix() for path in paths)
    calls.append(files)
    return NativePytestCollection(
        tuple(
            {
                "file": target.split("::", 1)[0],
                "selector": target if "::" in target else target + "::test_behavior",
            }
            for target in files
        ),
        (),
    )


@pytest.fixture
def dependency_collection(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    producer = _DependencyProducerFixture()
    monkeypatch.setattr(sys.modules[__name__], "_dependency_producer", producer)
    # Patch the public adapter boundaries at the module that owns their shared
    # implementation. Calls made by the public introduction-policy helper use
    # these same frozen producer outputs. No native validator is changed.
    adapter = sys.modules[validate_required_dependency_introductions.__module__]
    monkeypatch.setattr(adapter, "validate_dependency_delta", producer.validate_delta)
    monkeypatch.setattr(adapter, "project_dependency_verification", producer.project)
    monkeypatch.setattr(owner, "project_dependency_verification", producer.project)
    calls: list[tuple[str, ...]] = []

    def collect(paths: tuple[Path, ...], **options: Any) -> NativePytestCollection:
        return _synthetic_pytest_collection(paths, calls, **options)

    monkeypatch.setattr(owner, "collect_native_pytest", collect)
    monkeypatch.setattr(
        owner, "require_current_dependency_environment", lambda _bundle: None
    )
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    return calls


@pytest.mark.parametrize("cadence", ("empty", "daily"))
def test_ordinary_collection_keeps_raw_advice_and_prunes_nonexecuting_targets(
    repository: Path, monkeypatch: pytest.MonkeyPatch, cadence: str
) -> None:
    (repository / "behavior.py").write_text("answer = 2\n")
    advisory = "backend/tests/unit/services/test_advisory.py"
    calls: list[tuple[str, ...]] = []

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        projected = copy.deepcopy(evidence["observations"][0]["nominations"][0])
        projected["nomination"]["verification_target"]["path"] = advisory
        evidence["observations"][0]["nominations"].append(projected)
        return evidence

    def collect(paths: tuple[Path, ...], **options: Any) -> NativePytestCollection:
        native = _synthetic_pytest_collection(paths, calls, **options)
        omitted = tuple(row for row in native.selected if row["file"] == advisory)
        return NativePytestCollection(
            tuple(row for row in native.selected if row["file"] != advisory),
            omitted if cadence == "daily" else (),
        )

    monkeypatch.setattr(owner, "collect_native_pytest", collect)
    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)

    owner.require_merge_selection(repository, plan)
    assert len(calls) == 1 and advisory in calls[0] and advisory not in plan.pytest
    admission = plan.evidence["pytest_admission"]
    assert admission["targets_without_selected_members"] == [advisory]
    assert admission["empty_advisory_targets"] == (
        [advisory] if cadence == "empty" else []
    )
    assert bool(admission["collection"]["deselected"]) == (cadence == "daily")
    assert admission["collection_context"]
    assert (
        plan.evidence["observations"][0]["nominations"][-1]["nomination"][
            "verification_target"
        ]["path"]
        == advisory
    )


@pytest.mark.parametrize("missing", ("policy", "changed-test", "linked-source"))
def test_ordinary_collection_cannot_drop_required_behavior_or_policy(
    repository: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    changed = (
        "backend/tests/unit/services/test_changed.py"
        if missing == "changed-test"
        else "behavior.py"
    )
    source = repository / changed
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("answer = 2\n")
    if missing == "policy":
        (repository / "README.md").write_text("Updated governing guidance.\n")
    target = (
        VERIFICATION_POLICY_TESTS[0]
        if missing == "policy"
        else "backend/tests/unit/services/test_example.py"
    )

    def nominate(
        _root: Path, paths: tuple[str, ...], *, required: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        evidence = _evidence(paths)
        evidence["required_checks"] = [
            {
                "nomination": {
                    "available": True,
                    "runner_evidence": "pytest",
                    "verification_target": {"path": path},
                }
            }
            for path in required
        ]
        row = next(
            row for row in evidence["observations"] if row["changed_path"] == changed
        )
        row["nominations"] = row["nominations"][:1]
        if missing == "changed-test":
            row["state"] = "CHANGED_TEST"
            row["nominations"][0]["nomination"]["verification_target"]["path"] = changed
        return evidence

    baseline = owner.admit_change(repository, base="HEAD", nominator=nominate)
    owner.require_merge_selection(repository, baseline)

    def collect(paths: tuple[Path, ...], **options: Any) -> NativePytestCollection:
        native = _synthetic_pytest_collection(paths, [], **options)
        omitted = changed if missing == "changed-test" else target
        return NativePytestCollection(
            tuple(row for row in native.selected if row["file"] != omitted),
            tuple(row for row in native.selected if row["file"] == omitted),
        )

    monkeypatch.setattr(owner, "collect_native_pytest", collect)
    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)
    reason = (
        "VERIFICATION_POLICY_PROTECTION_UNAVAILABLE"
        if missing == "policy"
        else f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{changed}"
        if missing == "changed-test"
        else f"NO_EXECUTABLE_VERIFIER:{changed}"
    )
    assert reason in plan.unverified
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize("scope", ("file", "named", "parametrized"))
def test_ordinary_admission_uses_real_native_collection_for_cadence_and_empty_files(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
) -> None:
    from oh_goon.repository_tooling.pytest_member_selection import collect_native_pytest

    backend = repository / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\nmarkers = ["daily", "slow", "certification"]\n'
    )
    root = backend / "tests/unit/services"
    root.mkdir(parents=True)
    files = ("test_ordinary.py", "test_daily.py", "test_empty.py")
    behavior = (
        "import pytest\n@pytest.mark.parametrize('value', [1, 2])\n"
        "def test_behavior(value):\n    assert value > 0\n"
        if scope == "parametrized"
        else "def test_behavior():\n    assert True\n"
    )
    (root / files[0]).write_text(behavior + "def test_unrelated():\n    assert True\n")
    (root / files[1]).write_text(
        "import pytest\n@pytest.mark.daily\ndef test_exhaustive():\n    assert True\n"
    )
    (root / files[2]).write_text("VALUE = 1\n")
    owner._git(repository, "add", ".")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "native collector fixture",
    )
    (repository / "behavior.py").write_text("answer = 2\n")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        original = evidence["observations"][0]["nominations"][0]
        evidence["observations"][0]["nominations"] = []
        for name in files:
            projected = copy.deepcopy(original)
            projected["nomination"]["verification_target"]["path"] = (
                "backend/tests/unit/services/"
                + name
                + ("::test_behavior" if name == files[0] and scope != "file" else "")
            )
            evidence["observations"][0]["nominations"].append(projected)
        return evidence

    monkeypatch.setattr(owner, "collect_native_pytest", collect_native_pytest)
    plan = owner.admit_change(repository, base="HEAD", nominator=nominate)

    owner.require_merge_selection(repository, plan)
    target = "backend/tests/unit/services/test_ordinary.py"
    assert plan.pytest == (target + ("::test_behavior" if scope != "file" else ""),)
    admission = plan.evidence["pytest_admission"]
    assert {row["selector"] for row in admission["collection"]["selected"]} == (
        {target + "::test_behavior", target + "::test_unrelated"}
        if scope == "file"
        else {target + "::test_behavior"}
        if scope == "named"
        else {target + "::test_behavior[1]", target + "::test_behavior[2]"}
    )
    assert admission["empty_advisory_targets"] == [
        "backend/tests/unit/services/test_empty.py"
    ]
    assert [row["file"] for row in admission["collection"]["deselected"]] == [
        "backend/tests/unit/services/test_daily.py"
    ]


@pytest.mark.parametrize("package", ("ordinary-library", "hashmarks"))
def test_dependency_admission_preserves_incomplete_scope_and_native_base_provenance(
    repository: Path, dependency_collection: list[tuple[str, ...]], package: str
) -> None:
    base, before_lock, _manifest = _dependency_update(repository, (package,))
    captured: list[dict[str, Any]] = []

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        captured.append(options["dependency_base"])
        return _dependency_evidence(paths, packages=(package,), **options)

    plan = owner.admit_change(repository, base=base, nominator=nominate)

    assert not plan.unverified
    assert captured == [
        {"lock": before_lock, "base_revision": base, "lock_path": "backend/uv.lock"}
    ]
    assert len(dependency_collection) == 1
    assert set(VERIFICATION_POLICY_TESTS) <= set(plan.pytest)
    assert "backend/tests/unit/integrations/test_dependency_user_0.py" in plan.pytest
    bundle = plan.evidence["dependency_changes"]
    assert bundle["consumer_scope"]["completeness"] == "incomplete"
    assert bundle["consumer_scope"]["negative_evidence"] == "not-admissible"
    assert (
        bundle["before_assessment"]["source_scope"]["source_equivalence"] == "mismatch"
    )
    assert (
        bundle["chains"][0]["changed_verification"]["changes"][0]["consumer_scope"][
            "truncated"
        ]
        is True
    )
    assert bundle["chains"][0]["changed_verification"]["changed_paths"] == [
        "backend/src/oh_goon/dependency_user_0.py"
    ]
    assert (
        plan.evidence["dependency_admission"]["authority"] == "oh-goon-execution-policy"
    )
    assert (
        "complete impact is not claimed"
        in plan.evidence["dependency_admission"]["rationale"]
    )
    owner.require_current_plan(repository, plan)


def test_required_dependency_addition_uses_the_executed_parent_consumer_chain(
    repository: Path, dependency_collection: list[tuple[str, ...]]
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    plan = owner.admit_change(
        repository,
        base=base,
        nominator=lambda _root, paths, **options: _required_dependency_evidence(
            paths, **options
        ),
    )

    assert not plan.unverified
    assert len(dependency_collection) == 1
    assert set(plan.static) >= {"python", "package", "architecture"}
    bundle = plan.evidence["dependency_changes"]
    child = next(
        chain for chain in bundle["chains"] if chain["node_id"] == "introduced-node"
    )
    assert child["consumer_node_id"] == "node-0"
    assert child["consumer"]["distribution_nodes"] == ["node-0"]
    assert (
        child["nomination"]["nomination"]["verification_target"]["path"] in plan.pytest
    )
    assert bundle["dependency_introductions"]["queries"]["results"][0]["result"] == [
        ["node-0", "introduced-node"]
    ]
    assert bundle["consumer_scope"]["completeness"] == "incomplete"
    assert bundle["consumer_scope"]["negative_evidence"] == "not-admissible"
    owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize(
    "fault",
    (
        "missing-introduction",
        "wrong-parent",
        "foreign-observation",
        "wrong-selector",
        "incomplete-path",
        "omitted-path",
        "optional-edge",
        "conditional-edge",
        "direct-root-edge",
        "root-child",
        "optional-parent",
        "development-parent",
        "conditional-parent",
        "wrong-consumer-parent",
        "claimed-child-import",
        "missing-parent-chain",
        "missing-child-chain",
        "missing-child-metadata",
        "foreign-child-version",
        "boolean-bound",
    ),
)
def test_required_dependency_addition_refuses_unqualified_or_forged_parent_proof(
    repository: Path, dependency_collection: list[tuple[str, ...]], fault: str
) -> None:
    base, _lock, _manifest = _dependency_update(repository)

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        evidence = _required_dependency_evidence(paths, **options)
        bundle = evidence["dependency_changes"]
        introduction = bundle["dependency_introductions"]
        child = bundle["chains"][1]
        if fault == "missing-introduction":
            bundle.pop("dependency_introductions")
        elif fault == "wrong-parent":
            introduction["parent_node_id"] = "foreign-parent"
        elif fault == "foreign-observation":
            introduction["queries"]["observation_identity"] = "foreign-observation"
        elif fault == "wrong-selector":
            introduction["requests"][0]["target_id"] = "foreign-child"
        elif fault == "incomplete-path":
            introduction["queries"]["results"][0]["completeness"] = "incomplete"
        elif fault == "omitted-path":
            introduction["queries"]["results"][0]["omissions"] = [
                {"reason": "result-limit"}
            ]
        elif fault in {"optional-edge", "conditional-edge"}:
            introduction["edges"][0][
                "effective_scope" if fault == "optional-edge" else "marker"
            ] = (
                "extra:feature"
                if fault == "optional-edge"
                else 'sys_platform == "linux"'
            )
        elif fault == "direct-root-edge":
            edge = copy.deepcopy(introduction["edges"][0])
            edge["source"] = "application-node"
            bundle["after_observation"]["relationships"].append(edge)
        elif fault == "root-child":
            bundle["after_observation"]["roots"].append(
                {"node_id": "introduced-node", "context": "lock"}
            )
        elif fault in {"optional-parent", "development-parent", "conditional-parent"}:
            parent_edge = bundle["after_observation"]["relationships"][0]
            if fault == "conditional-parent":
                parent_edge["marker"] = 'sys_platform == "linux"'
            else:
                parent_edge["effective_scope"] = (
                    "extra:feature" if fault == "optional-parent" else "group:dev"
                )
        elif fault == "wrong-consumer-parent":
            child["consumer_node_id"] = "foreign-parent"
        elif fault == "claimed-child-import":
            child["consumer"]["distribution_nodes"] = ["introduced-node"]
        elif fault == "missing-parent-chain":
            del bundle["chains"][0]
        elif fault == "missing-child-chain":
            del bundle["chains"][1]
        elif fault == "missing-child-metadata":
            bundle["metadata"] = bundle["metadata"][:1]
        elif fault == "foreign-child-version":
            bundle["metadata"][1]["version"] = "99"
        else:
            introduction["queries"]["results"][0]["bounds"]["max_depth"] = True
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)

    assert "DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED" in plan.unverified
    assert dependency_collection == []
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


def test_required_dependency_addition_cannot_use_an_uncollected_parent_verifier(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependency_collection: list[tuple[str, ...]],
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    target = "backend/tests/unit/integrations/test_dependency_user_0.py"

    def native_selection(
        paths: tuple[Path, ...], **options: Any
    ) -> NativePytestCollection:
        result = _synthetic_pytest_collection(paths, dependency_collection, **options)
        return NativePytestCollection(
            tuple(row for row in result.selected if row["file"] != target), ()
        )

    monkeypatch.setattr(owner, "collect_native_pytest", native_selection)
    plan = owner.admit_change(
        repository,
        base=base,
        nominator=lambda _root, paths, **options: _required_dependency_evidence(
            paths, **options
        ),
    )

    assert "DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED" in plan.unverified
    assert target not in plan.pytest
    assert len(dependency_collection) == 1


def test_dependency_collection_preserves_admitted_asset_policy_with_advisory_nominations(
    repository: Path, dependency_collection: list[tuple[str, ...]]
) -> None:
    base, before_lock, _manifest = _dependency_update(repository)
    path = "docs/assets/evidence.bin"
    asset = repository / path
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"\x89PNG\r\n\x1a\n")
    (repository / "docs/guide.md").write_text(
        "![Evidence](assets/evidence.bin)\n", encoding="utf-8"
    )
    assets = observe_repository_assets(repository, (path,))

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        assert options.pop("asset_paths") == (path,)
        assert options["dependency_base"]["lock"] == before_lock
        evidence = _dependency_evidence(paths, **options)
        evidence["asset_evidence"] = assets
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)

    assert not plan.unverified
    assert plan.behavioral_status == "REQUIRED"
    assert DOCUMENTATION_ASSET_OBLIGATION in plan.obligations
    assert len(dependency_collection) == 1
    assert plan.evidence["asset_evidence"] == assets
    raw_asset = next(
        row for row in plan.evidence["observations"] if row["changed_path"] == path
    )
    assert raw_asset["state"] == "LINKED"
    assert raw_asset["nominations"]
    assert all(
        row["nomination"]["verification_target"]["path"] not in plan.pytest
        for row in raw_asset["nominations"]
    )
    owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize(
    "fault",
    (
        "stale-lock",
        "unknown-equivalence",
        "foreign-base",
        "foreign-consumers",
        "truncated-consumers",
        "source-unavailable",
        "missing-metadata",
        "foreign-producer",
        "unknown-consumer",
        "ambiguous-consumer",
        "stale-verifier",
        "unrelated-verifier",
        "missing-nomination",
        "changed-component",
        "boolean-chain-index",
        "boolean-lock-row-index",
        "empty-change",
    ),
)
def test_dependency_admission_refuses_unqualified_evidence_before_native_collection(
    repository: Path, dependency_collection: list[tuple[str, ...]], fault: str
) -> None:
    base, _lock, _manifest = _dependency_update(repository)

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        evidence = _dependency_evidence(paths, **options)
        bundle = evidence["dependency_changes"]
        chain = bundle["chains"][0]
        if fault == "stale-lock":
            bundle["after_assessment"]["source_scope"]["freshness"] = "stale"
        elif fault == "unknown-equivalence":
            bundle["after_assessment"]["source_scope"]["source_equivalence"] = "unknown"
        elif fault == "foreign-base":
            bundle["base_revision"] = "0" * 40
        elif fault == "foreign-consumers":
            bundle["consumer_packets"][0]["repository_binding"] = {
                "repository_identity": "other",
                "generation": 1,
            }
        elif fault == "truncated-consumers":
            bundle["consumer_packets"][0]["truncation"] = "truncated"
        elif fault == "source-unavailable":
            bundle["consumer_packets"][0]["source_scope"]["unavailable"] = [
                chain["source_path"]
            ]
        elif fault == "missing-metadata":
            bundle["metadata"] = []
        elif fault == "foreign-producer":
            bundle["environment"]["producer_implementation_identity"] = (
                "sha256:" + "0" * 64
            )
        elif fault == "unknown-consumer":
            chain["consumer"]["distribution_state"] = "unknown"
        elif fault == "ambiguous-consumer":
            chain["consumer"]["distribution_state"] = "resolved-ambiguous"
            chain["consumer"]["distribution_nodes"].append("another-node")
        elif fault == "stale-verifier":
            chain["changed_verification"]["freshness"] = "stale"
        elif fault == "unrelated-verifier":
            chain["changed_verification"]["changed_paths"] = ["different.py"]
        elif fault == "missing-nomination":
            next(
                row
                for row in evidence["observations"]
                if row["changed_path"] == "backend/uv.lock"
            )["nominations"] = []
        elif fault == "changed-component":
            bundle["delta"]["components_changed"] = ["component-0"]
        elif fault == "boolean-chain-index":
            chain["producer_chain_index"] = False
        elif fault == "boolean-lock-row-index":
            lock = next(
                row
                for row in evidence["observations"]
                if row["changed_path"] == "backend/uv.lock"
            )
            lock["dependency_chain"] = copy.deepcopy(bundle["chains"])
            lock["dependency_chain"][0]["producer_chain_index"] = False
        else:
            bundle["changed_node_ids"] = []
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)

    assert "DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED" in plan.unverified
    assert dependency_collection == []
    with pytest.raises(ValueError, match="SELECTION_UNVERIFIED"):
        owner.require_merge_selection(repository, plan)


@pytest.mark.parametrize(
    "unsupported",
    (
        "requires-python",
        "dynamic",
        "optional-dependencies",
        "dependency-groups",
        "build-system",
        "uv-context",
        "hatch",
        "setuptools",
        "manifest-only",
        "frontend-lock",
    ),
)
def test_runtime_dependency_policy_does_not_admit_other_dependency_context_changes(
    repository: Path, dependency_collection: list[tuple[str, ...]], unsupported: str
) -> None:
    base, before_lock, _manifest = _dependency_update(repository)
    manifest = repository / "backend/pyproject.toml"
    text = manifest.read_text()
    if unsupported == "requires-python":
        text = text.replace(">=3.12", ">=3.13")
    elif unsupported == "dynamic":
        text += 'dynamic = ["version"]\n'
    elif unsupported == "optional-dependencies":
        text += '\n[project.optional-dependencies]\nextra = ["extra-library"]\n'
    elif unsupported == "dependency-groups":
        text += '\n[dependency-groups]\ndev = ["pytest"]\n'
    elif unsupported == "build-system":
        text += '\n[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
    elif unsupported == "uv-context":
        text += "\n[tool.uv]\ndefault-groups = []\n"
    elif unsupported == "hatch":
        text += '\n[tool.hatch.build.targets.wheel]\npackages = ["other/src"]\n'
    elif unsupported == "setuptools":
        text += '\n[tool.setuptools.packages.find]\nwhere = ["other/src"]\n'
    elif unsupported == "manifest-only":
        (repository / "backend/uv.lock").write_bytes(before_lock)
    else:
        frontend = repository / "frontend"
        frontend.mkdir()
        (frontend / "package-lock.json").write_text("{}\n")
    manifest.write_text(text)

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        return _dependency_evidence(
            paths,
            dependency_base=options.get("dependency_base"),
            required=options.get("required", ()),
        )

    plan = owner.admit_change(repository, base=base, nominator=nominate)

    assert "DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED" in plan.unverified
    assert dependency_collection == []


def _add_dependency_target(evidence: dict[str, Any], target: str) -> None:
    bundle = evidence["dependency_changes"]
    chain = copy.deepcopy(bundle["chains"][0])
    chain["nomination"]["nomination"]["verification_target"]["path"] = target
    chain["changed_verification"]["targets"][0]["path"] = target
    chain["changed_verification"]["changes"][0]["relationships"][0]["target"] = target
    bundle["chains"].append(chain)
    lock = next(
        row
        for row in evidence["observations"]
        if row["changed_path"] == "backend/uv.lock"
    )
    lock["nominations"].append(chain["nomination"])
    _retain_declared_dependency_evidence(evidence)


@pytest.mark.parametrize("cadence", ("empty", "daily"))
def test_dependency_collection_preserves_raw_nominations_and_distinguishes_empty_from_deselected(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependency_collection: list[tuple[str, ...]],
    cadence: str,
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    advisory = "backend/tests/factories/dependency_support.py"

    def without_advisory(
        paths: tuple[Path, ...], **options: Any
    ) -> NativePytestCollection:
        result = _synthetic_pytest_collection(paths, dependency_collection, **options)
        omitted = tuple(row for row in result.selected if row["file"] == advisory)
        return NativePytestCollection(
            tuple(row for row in result.selected if row["file"] != advisory),
            omitted if cadence == "daily" else (),
        )

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        evidence = _dependency_evidence(paths, **options)
        _add_dependency_target(evidence, advisory)
        return evidence

    monkeypatch.setattr(owner, "collect_native_pytest", without_advisory)

    plan = owner.admit_change(repository, base=base, nominator=nominate)

    assert not plan.unverified
    assert len(dependency_collection) == 1
    assert advisory not in plan.pytest
    admission = plan.evidence["dependency_admission"]
    assert admission["targets_without_selected_members"] == [advisory]
    assert admission["empty_advisory_targets"] == (
        [advisory] if cadence == "empty" else []
    )
    assert bool(admission["collection"]["deselected"]) == (cadence == "daily")
    assert any(
        chain["nomination"]["nomination"]["verification_target"]["path"] == advisory
        for chain in plan.evidence["dependency_changes"]["chains"]
    )


def test_one_collected_dependency_chain_cannot_qualify_another_unselected_changed_node(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependency_collection: list[tuple[str, ...]],
) -> None:
    packages = ("first-library", "second-library")
    base, _lock, _manifest = _dependency_update(repository, packages)
    unselected = "backend/tests/unit/integrations/test_dependency_user_1.py"

    def native_selection(
        paths: tuple[Path, ...], **options: Any
    ) -> NativePytestCollection:
        result = _synthetic_pytest_collection(paths, dependency_collection, **options)
        return NativePytestCollection(
            tuple(row for row in result.selected if row["file"] != unselected),
            tuple(row for row in result.selected if row["file"] == unselected),
        )

    monkeypatch.setattr(owner, "collect_native_pytest", native_selection)
    plan = owner.admit_change(
        repository,
        base=base,
        nominator=lambda _root, paths, **options: _dependency_evidence(
            paths, packages=packages, **options
        ),
    )

    assert len(dependency_collection) == 1
    assert "DEPENDENCY_CONSUMER_SCOPE_UNVERIFIED" in plan.unverified
    assert unselected not in plan.pytest
    assert plan.evidence["dependency_admission"]["empty_advisory_targets"] == []


@pytest.mark.parametrize("missing", ("policy", "changed-test"))
def test_dependency_native_selection_cannot_drop_required_policy_or_changed_test(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependency_collection: list[tuple[str, ...]],
    missing: str,
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    target = VERIFICATION_POLICY_TESTS[0]
    if missing == "changed-test":
        target = "backend/tests/unit/integrations/test_changed.py"
        changed = repository / target
        changed.parent.mkdir(parents=True)
        changed.write_text("def test_changed():\n    assert True\n")

    def native_selection(
        paths: tuple[Path, ...], **options: Any
    ) -> NativePytestCollection:
        result = _synthetic_pytest_collection(paths, dependency_collection, **options)
        return NativePytestCollection(
            tuple(row for row in result.selected if row["file"] != target), ()
        )

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        evidence = _dependency_evidence(paths, **options)
        if missing == "changed-test":
            row = next(
                row for row in evidence["observations"] if row["changed_path"] == target
            )
            row["state"] = "CHANGED_TEST"
            row["nominations"] = [
                {
                    "workspace_prefix": "",
                    "nomination": {
                        "available": True,
                        "runner_evidence": "pytest",
                        "verification_target": {"path": target},
                    },
                }
            ]
        return evidence

    monkeypatch.setattr(owner, "collect_native_pytest", native_selection)
    plan = owner.admit_change(repository, base=base, nominator=nominate)

    reason = (
        "VERIFICATION_POLICY_PROTECTION_UNAVAILABLE"
        if missing == "policy"
        else f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{target}"
    )
    assert reason in plan.unverified


def test_retained_dependency_proof_cannot_omit_a_node_still_present_in_native_delta(
    repository: Path, dependency_collection: list[tuple[str, ...]]
) -> None:
    packages = ("first-library", "second-library")
    base, _lock, _manifest = _dependency_update(repository, packages)
    plan = owner.admit_change(
        repository,
        base=base,
        nominator=lambda _root, paths, **options: _dependency_evidence(
            paths, packages=packages, **options
        ),
    )
    assert not plan.unverified
    altered = copy.deepcopy(plan.evidence)
    bundle = altered["dependency_changes"]
    bundle["changed_node_ids"] = ["node-0"]
    bundle["metadata"] = bundle["metadata"][:1]
    bundle["chains"] = bundle["chains"][:1]
    for row in altered["observations"]:
        if row["changed_path"] == "backend/uv.lock":
            row["dependency_chain"] = bundle["chains"]
            row["nominations"] = row["nominations"][:1]
    for packet in bundle["consumer_packets"]:
        packet["selected_node_ids"] = ["node-0"]
    altered["dependency_admission"]["changed_node_ids"] = ["node-0"]

    with pytest.raises(ValueError, match="Bounded dependency proof changed"):
        owner.require_current_plan(
            repository, plan.model_copy(update={"evidence": altered})
        )


@pytest.mark.parametrize("retain_annotation", (True, False))
def test_dependency_metadata_drift_refuses_execution_before_any_native_owner(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependency_collection: list[tuple[str, ...]],
    retain_annotation: bool,
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    plan = owner.admit_change(
        repository,
        base=base,
        nominator=lambda _root, paths, **options: _dependency_evidence(
            paths, **options
        ),
    )
    assert not plan.unverified
    if not retain_annotation:
        evidence = copy.deepcopy(plan.evidence)
        evidence.pop("dependency_admission")
        plan = plan.model_copy(update={"evidence": evidence})

    def drift(_bundle: dict[str, Any]) -> None:
        raise ValueError("Installed dependency metadata changed")

    def forbidden(*_args: Any) -> list[Any]:
        raise AssertionError("metadata must be current before command planning")

    monkeypatch.setattr(owner, "require_current_dependency_environment", drift)
    monkeypatch.setattr(owner, "_commands", forbidden)
    with pytest.raises(ValueError, match="metadata changed"):
        owner.execute_change(repository, plan, mode="merge", workers=1)


def test_dependency_policy_does_not_weaken_unrelated_source_owner_selection(
    repository: Path, dependency_collection: list[tuple[str, ...]]
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    (repository / "behavior.py").write_text("value = 1\n")

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        evidence = _dependency_evidence(paths, **options)
        next(
            row
            for row in evidence["observations"]
            if row["changed_path"] == "behavior.py"
        )["changed_set"]["changed_paths"] = ["another.py"]
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)
    assert "PRODUCER_CHANGE_SCOPE_UNVERIFIED:behavior.py" in plan.unverified
    assert dependency_collection == []


def test_native_base_lock_transport_never_relabels_normalized_newlines_as_original_bytes(
    repository: Path,
) -> None:
    _dependency_update(repository)
    lock = repository / "backend/uv.lock"
    lock.write_bytes(b"version = 1\r\nrevision = 1\r\n")
    owner._git(repository, "-c", "core.autocrlf=false", "add", "backend/uv.lock")
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "CRLF historical lock",
    )
    base = owner._git(repository, "rev-parse", "HEAD").strip()
    lock.write_bytes(b"version = 1\nrevision = 2\n")

    def forbidden(*_args: Any, **_options: Any) -> dict[str, Any]:
        raise AssertionError("lossy base lock bytes cannot reach producer evidence")

    with pytest.raises(ValueError, match="exact source bytes"):
        owner.admit_change(repository, base=base, nominator=forbidden)


def _phase_test_plan() -> owner.ChangeVerificationPlan:
    return owner.ChangeVerificationPlan(
        base="a" * 40,
        candidate="b" * 40,
        source_identity="sha256:" + "c" * 64,
        changed_paths=("backend/src/behavior.py",),
        static=("architecture", "generated"),
        pytest=("backend/tests/unit/test_behavior.py::test_behavior",),
        frontend=("frontend/src/behavior.test.ts",),
        unverified=(),
        evidence={},
        behavioral_status="REQUIRED",
        policy_status="ORDINARY",
    )


def _phase_test_parts(plan: owner.ChangeVerificationPlan) -> list[dict[str, Any]]:
    node = plan.pytest[0] if plan.pytest else "unused.py::test_unused"
    native = {
        "status": "PASS",
        "source_identity": plan.source_identity,
        "native_collection": {"discovered": [node], "deselected": []},
        "membership_receipt": {
            "selected": [node],
            "passed": [node],
            "terminal_success": True,
            "effective_pytest_outcomes": [
                {
                    "member": node,
                    "status": "PASSED",
                    "attempt_identity": "original-native-attempt",
                    "pytest_outcomes": [{"nodeid": node, "outcome": "PASSED"}],
                }
            ],
        },
        "original_native_provenance": {"retained": "unchanged"},
    }
    frontend = {
        "success": True,
        "numTotalTests": 1,
        "numPassedTests": 1,
        "numFailedTests": 0,
        "numPendingTests": 0,
        "numTodoTests": 0,
        "numTotalTestSuites": 1,
        "numPassedTestSuites": 1,
        "numFailedTestSuites": 0,
        "numPendingTestSuites": 0,
        "testResults": [
            {
                "name": "src/behavior.test.ts",
                "assertionResults": [
                    {"status": "passed", "title": "original behavior"}
                ],
            }
        ],
    }
    return [
        {
            "plan": plan.model_dump(mode="json"),
            "phase": "static",
            "status": "CHECKS_PASSED",
            "outcomes": [
                {"owner": "Architecture", "returncode": 0},
                {"owner": "Generated contracts", "returncode": 0},
            ],
        },
        {
            "plan": plan.model_dump(mode="json"),
            "phase": "behavioral",
            "status": "CHECKS_PASSED",
            "outcomes": [
                {
                    "owner": "Frontend behavior",
                    "returncode": 0,
                    "native_project_root": "/native/frontend",
                    "native_report": frontend,
                },
                {"owner": "Native pytest", "returncode": 0, "native_report": native},
            ],
        },
    ]


def test_split_execution_preserves_full_selection_commands_and_native_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Declared native-result fixture: execution/membership owners retain their
    # own physical qualification tests; this checks transport without rerunning them.
    plan = _phase_test_plan().model_copy(
        update={"obligations": (STATIC_PROJECT_OBLIGATION,)}
    )
    parts = _phase_test_parts(plan)
    original = plan.model_dump(mode="json")
    commands: list[tuple[str, ...]] = []
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    context = {
        "source_identity": plan.source_identity,
        "native_tools": "original context",
    }
    monkeypatch.setattr(
        owner, "admitted_static_projects", lambda *_args: {"frontend": {}}
    )
    monkeypatch.setattr(owner, "static_project_context", lambda *_args: context)

    def execute(*argv: str, **_options: Any) -> Any:
        commands.append(argv)
        if argv[:3] == ("npm", "run", "test"):
            report = next(
                value.split("=", 1)[1]
                for value in argv
                if value.startswith("--outputFile=")
            )
            Path(report).write_text(
                json.dumps(parts[1]["outcomes"][0]["native_report"])
            )
        elif "oh_goon.repository_tooling.test_batches" in argv:
            assert argv[-1:] == plan.pytest
            assert argv[argv.index("--report-projection") + 1] == "verification"
            Path(argv[argv.index("--report-path") + 1]).write_text(
                json.dumps(parts[1]["outcomes"][1]["native_report"])
            )
        return SimpleNamespace(
            returncode=0,
            argv=argv,
            supervisor=SimpleNamespace(final_process_group_quiescent=True),
        )

    monkeypatch.setattr(owner, "run_command", execute)
    results: dict[str, dict[str, Any]] = {}
    executions: dict[str, list[tuple[str, ...]]] = {}
    for phase in ("all", "static", "behavioral"):
        commands.clear()
        results[phase] = owner.execute_change(
            tmp_path,
            plan,
            mode="merge",
            workers=1,
            phase=phase,
        )
        # Native temporary report paths differ; their presence and receipts do not.
        executions[phase] = [
            tuple(
                "REPORT" if value.startswith("--outputFile=") else value
                for value in command
            )
            for command in commands
        ]
    assert [row["owner"] for row in results["static"]["outcomes"]] == [
        "Architecture",
        "Generated contracts",
    ]
    assert [row["owner"] for row in results["behavioral"]["outcomes"]] == [
        "Frontend behavior",
        "Native pytest",
    ]
    assert len(executions["all"]) == len(executions["static"]) + len(
        executions["behavioral"]
    )
    assert executions["all"][:2] == executions["static"]
    for phase in ("static", "behavioral"):
        parts[0 if phase == "static" else 1].update(results[phase])
    joined = owner.aggregate_change(tmp_path, plan, list(reversed(parts)), mode="merge")
    assert joined == results["all"]
    assert joined["outcomes"][1]["static_project_context"] == context
    assert (
        joined["outcomes"][-1]["native_report"]
        == parts[1]["outcomes"][-1]["native_report"]
    )
    assert plan.model_dump(mode="json") == original


def test_phase_cli_is_non_merge_ready_until_exact_original_parts_are_aggregated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    plan = _phase_test_plan()
    # The admitted plan and native receipt each fit their own budget, while
    # their combined phase and final result exceed a single input budget.
    plan.evidence["source_observations"] = "p" * (6 * 1024 * 1024)
    parts = _phase_test_parts(plan)
    parts[1]["outcomes"][1]["native_report"]["diagnostics"] = "r" * (3 * 1024 * 1024)
    selected = control / "plan.json"
    owner._write_transport(selected, plan.model_dump(mode="json"), source)
    calls: list[str] = []
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)

    def execute(
        _root: Path, original: owner.ChangeVerificationPlan, **options: Any
    ) -> Any:
        assert original == plan
        phase = options["phase"]
        calls.append(phase)
        assert phase in {"static", "behavioral"}, "Aggregation must never execute work"
        part = parts[0 if phase == "static" else 1]
        return {"status": part["status"], "outcomes": part["outcomes"]}

    monkeypatch.setattr(owner, "execute_change", execute)
    monkeypatch.setattr(
        owner, "admit_change", lambda *_args, **_options: pytest.fail("No readmission")
    )
    reports: list[Path] = []
    for phase in ("static", "behavioral"):
        report = control / f"part-{phase}.json"
        reports.append(report)
        assert (
            owner.main(
                [
                    "--root",
                    str(source),
                    "--execute",
                    str(selected),
                    "--mode",
                    "merge",
                    "--phase",
                    phase,
                    "--report",
                    str(report),
                ]
            )
            == 0
        )
        partial = owner._read_json(report, combined=True)
        assert partial["status"] == "CHECKS_PASSED" and partial["phase"] == phase
        assert partial["plan"] == plan.model_dump(mode="json")
        assert "merge_authority" not in partial
    result_path = control / "result.json"
    assert (
        owner.main(
            [
                "--root",
                str(source),
                "--execute",
                str(selected),
                "--mode",
                "merge",
                "--aggregate",
                "--aggregate-part",
                str(reports[1]),
                "--aggregate-part",
                str(reports[0]),
                "--report",
                str(result_path),
            ]
        )
        == 0
    )
    result = owner._read_json(result_path, combined=True)
    assert result == gate_owner._read(result_path, combined=True)
    assert result["status"] == "MERGE_PROOF_READY"
    assert result["plan"] == plan.model_dump(mode="json")
    assert result["outcomes"] == parts[0]["outcomes"] + parts[1]["outcomes"]
    assert "phase" not in result and calls == ["static", "behavioral"]
    capsys.readouterr()


@pytest.mark.parametrize(
    "mutation",
    (
        "missing",
        "duplicate-phase",
        "extra-phase",
        "foreign-candidate",
        "foreign-source",
        "foreign-selection",
        "failed",
        "cancelled",
        "incomplete",
        "failed-owner",
        "missing-owner",
        "duplicate-owner",
        "extra-owner",
        "reordered-owner",
        "owner-cancelled",
        "foreign-native",
        "missing-native",
        "incomplete-native",
    ),
)
def test_phase_aggregation_refuses_missing_foreign_or_non_pass_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    plan = _phase_test_plan()
    parts = _phase_test_parts(plan)
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    assert (
        owner.aggregate_change(tmp_path, plan, [*parts], mode="merge")["status"]
        == "CHECKS_PASSED"
    )
    invalid = copy.deepcopy(parts)
    if mutation == "missing":
        invalid.pop()
    elif mutation == "duplicate-phase":
        invalid.append(copy.deepcopy(invalid[0]))
    elif mutation == "extra-phase":
        invalid.append({**invalid[0], "phase": "daily"})
    elif mutation == "foreign-candidate":
        invalid[1]["plan"]["candidate"] = "d" * 40
    elif mutation == "foreign-source":
        invalid[1]["plan"]["source_identity"] = "sha256:" + "d" * 64
    elif mutation == "foreign-selection":
        invalid[1]["plan"]["pytest"] = ["another.py::test_other"]
    elif mutation in {"failed", "cancelled", "incomplete"}:
        invalid[1]["status"] = mutation.upper()
    elif mutation == "failed-owner":
        invalid[0]["outcomes"][0]["returncode"] = 1
    elif mutation == "missing-owner":
        invalid[0]["outcomes"].pop()
    elif mutation == "duplicate-owner":
        invalid[0]["outcomes"].append(copy.deepcopy(invalid[0]["outcomes"][0]))
    elif mutation == "extra-owner":
        invalid[0]["outcomes"].append({"owner": "Daily proof", "returncode": 0})
    elif mutation == "reordered-owner":
        invalid[0]["outcomes"].reverse()
    elif mutation == "owner-cancelled":
        invalid[0]["outcomes"][0]["status"] = "CANCELLED"
    elif mutation == "foreign-native":
        invalid[1]["outcomes"][-1]["native_report"]["source_identity"] = (
            "sha256:" + "d" * 64
        )
    elif mutation == "missing-native":
        invalid[1]["outcomes"][-1].pop("native_report")
    else:
        invalid[1]["outcomes"][-1]["native_report"]["membership_receipt"]["passed"] = []
    with pytest.raises(ValueError):
        owner.aggregate_change(tmp_path, plan, [*invalid], mode="merge")


@pytest.mark.parametrize("applicable", ("static", "behavioral", "none"))
def test_only_applicable_phases_are_expected_without_dummy_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, applicable: str
) -> None:
    plan = _phase_test_plan()
    if applicable == "static":
        plan = plan.model_copy(
            update={"pytest": (), "frontend": (), "behavioral_status": "NOT_APPLICABLE"}
        )
    elif applicable == "behavioral":
        plan = plan.model_copy(update={"static": ()})
    else:
        plan = plan.model_copy(
            update={
                "static": (),
                "pytest": (),
                "frontend": (),
                "behavioral_status": "NOT_APPLICABLE",
            }
        )
    parts = _phase_test_parts(plan)
    selected = (
        [parts[0]]
        if applicable == "static"
        else [parts[1]]
        if applicable == "behavioral"
        else []
    )
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    result = owner.aggregate_change(tmp_path, plan, [*selected], mode="merge")
    assert result["status"] == "CHECKS_PASSED"
    assert result["outcomes"] == (
        [row for part in selected for row in part["outcomes"]]
    )
    if applicable != "none":
        other = "behavioral" if applicable == "static" else "static"
        with pytest.raises(ValueError, match="no admitted owners"):
            owner.execute_change(tmp_path, plan, mode="merge", workers=1, phase=other)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="extra"):
            owner.aggregate_change(tmp_path, plan, [*parts], mode="merge")


def test_explicit_empty_aggregation_does_not_fall_back_to_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    plan = _phase_test_plan().model_copy(
        update={
            "static": (),
            "pytest": (),
            "frontend": (),
            "behavioral_status": "NOT_APPLICABLE",
        }
    )
    selected = control / "plan.json"
    owner._write_transport(selected, plan.model_dump(mode="json"), source)
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    monkeypatch.setattr(
        owner, "execute_change", lambda *_args, **_options: pytest.fail("No execution")
    )
    assert (
        owner.main(["--root", str(source), "--execute", str(selected), "--aggregate"])
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert (
        result["status"] == "FOCUSED / NOT_FULLY_VERIFIED" and result["outcomes"] == []
    )


def _incomplete_support_plan(
    repository: Path, *, focused_feedback: bool = True
) -> owner.ChangeVerificationPlan:
    qualified = "backend/tests/factories/qualified.py"
    unresolved = "backend/tests/factories/unresolved.py"
    for relative in (qualified, unresolved):
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("VALUE = 1\n")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _support_evidence(paths)
        for row in evidence["observations"]:
            if row["changed_path"] == unresolved:
                row.update(state="UNAVAILABLE", nominations=[])
        return evidence

    return owner.admit_change(
        repository, base="HEAD", nominator=nominate, focused_feedback=focused_feedback
    )


def test_focused_support_plan_executes_and_aggregates_without_claiming_merge(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = _incomplete_support_plan(repository)
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    assert plan.unverified == (
        "NO_QUALIFIED_VERIFIER:backend/tests/factories/unresolved.py",
    )
    assert plan.evidence["verification_support_admission"]["paths"] == [
        "backend/tests/factories/qualified.py"
    ]
    owner.require_current_plan(repository, plan)
    controls = repository.parent / (repository.name + "-controls")
    controls.mkdir(mode=0o700)
    selected = controls / "plan.json"
    monkeypatch.setattr(owner, "admit_change", lambda *_args, **_options: plan)
    assert (
        owner.main(
            ["--root", str(repository), "--mode", "focused", "--plan", str(selected)]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["unverified"] == list(plan.unverified)
    original_command = run_command
    commands: list[tuple[str, ...]] = []
    members = [
        row["selector"]
        for row in plan.evidence["pytest_admission"]["collection"]["selected"]
    ]
    native = _phase_test_parts(plan)[1]["outcomes"][-1]["native_report"]
    native["native_collection"]["discovered"] = members
    native["membership_receipt"].update(
        selected=members,
        passed=members,
        effective_pytest_outcomes=[
            {
                "member": member,
                "status": "PASSED",
                "attempt_identity": "native-test-attempt",
                "pytest_outcomes": [{"nodeid": member, "outcome": "PASSED"}],
            }
            for member in members
        ],
    )

    def execute(*argv: str, **options: Any) -> Any:
        if argv[0] == "git":
            return original_command(*argv, **options)
        commands.append(argv)
        if "oh_goon.repository_tooling.test_batches" in argv:
            Path(argv[argv.index("--report-path") + 1]).write_text(json.dumps(native))
        return SimpleNamespace(
            returncode=0,
            argv=argv,
            supervisor=SimpleNamespace(final_process_group_quiescent=True),
        )

    monkeypatch.setattr(owner, "run_command", execute)
    parts = []
    for phase in ("static", "behavioral"):
        report = controls / (phase + ".json")
        assert (
            owner.main(
                [
                    "--root",
                    str(repository),
                    "--execute",
                    str(selected),
                    "--mode",
                    "focused",
                    "--phase",
                    phase,
                    "--report",
                    str(report),
                ]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)["unverified"] == list(
            plan.unverified
        )
        receipt = owner._read_json(report)
        assert receipt["status"] == "CHECKS_PASSED" and receipt["unverified"] == list(
            plan.unverified
        )
        parts.extend(["--aggregate-part", str(report)])
    final = controls / "result.json"
    assert (
        owner.main(
            [
                "--root",
                str(repository),
                "--execute",
                str(selected),
                "--mode",
                "focused",
                "--aggregate",
                *parts,
                "--report",
                str(final),
            ]
        )
        == 0
    )
    assert (
        json.loads(capsys.readouterr().out)["status"] == "FOCUSED / NOT_FULLY_VERIFIED"
    )
    assert owner._read_json(final)["unverified"] == list(plan.unverified)
    assert "merge_authority" not in owner._read_json(final)
    commands.clear()
    assert (
        owner.main(
            [
                "--root",
                str(repository),
                "--execute",
                str(selected),
                "--mode",
                "merge",
                "--phase",
                "static",
            ]
        )
        == 2
    )
    assert (
        "NO_QUALIFIED_VERIFIER:backend/tests/factories/unresolved.py"
        in capsys.readouterr().err
    )
    assert commands == []
    monkeypatch.setattr(
        owner, "canonical_source_identity", lambda _root: "sha256:" + "d" * 64
    )
    assert (
        owner.main(
            [
                "--root",
                str(repository),
                "--execute",
                str(selected),
                "--mode",
                "focused",
                "--phase",
                "static",
            ]
        )
        == 2
    )
    assert "source changed" in capsys.readouterr().err
    assert commands == []


@pytest.mark.parametrize(
    "fault",
    [
        "missing-ledger",
        "foreign-path",
        "unqualified-path",
        "missing-obligation",
        "missing-consumer",
    ],
)
def test_incomplete_support_still_rejects_forged_claimed_proof(
    repository: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    plan = _incomplete_support_plan(repository)
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    owner.require_current_plan(repository, plan)
    invalid = plan.model_dump(mode="json")
    if fault == "missing-ledger":
        invalid["evidence"].pop("verification_support_admission")
    elif fault == "foreign-path":
        invalid["evidence"]["verification_support_admission"]["paths"] = ["other.py"]
    elif fault == "unqualified-path":
        invalid["evidence"]["verification_support_admission"]["paths"] = [
            "backend/tests/factories/unresolved.py"
        ]
    elif fault == "missing-obligation":
        invalid["obligations"] = []
    else:
        invalid["pytest"] = []
    with pytest.raises(ValueError, match="verification-support"):
        owner.require_current_plan(
            repository, owner.ChangeVerificationPlan.model_validate(invalid)
        )
    with pytest.raises(ValueError, match="executed qualified consumer"):
        require_verification_support_proof(
            plan.model_dump(mode="json"),
            plan.evidence,
            {path.split("::", 1)[0] for path in plan.pytest},
        )


def test_support_with_no_native_selected_consumer_remains_unclaimed_feedback(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    support = repository / "backend/tests/factories/support.py"
    support.parent.mkdir(parents=True)
    support.write_text("VALUE = 1\n")
    baseline = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _support_evidence(paths)
    )
    assert (
        not baseline.unverified
        and VERIFICATION_SUPPORT_OBLIGATION in baseline.obligations
    )
    monkeypatch.setattr(
        owner,
        "collect_native_pytest",
        lambda *_args, **_options: NativePytestCollection((), ()),
    )
    plan = owner.admit_change(
        repository,
        base="HEAD",
        nominator=lambda _root, paths: _support_evidence(paths),
        focused_feedback=True,
    )
    assert (
        "SHARED_FIXTURE_CONSUMER_SCOPE_UNVERIFIED:backend/tests/factories/support.py"
        in plan.unverified
    )
    assert not plan.pytest
    assert "verification_support_admission" not in plan.evidence
    assert VERIFICATION_SUPPORT_OBLIGATION not in plan.obligations
    monkeypatch.setattr(
        owner, "require_loaded_hashmarks_runtime", lambda: "sha256:" + "b" * 64
    )
    owner.require_current_plan(repository, plan)


def test_dependency_collection_also_establishes_qualified_support_consumers(
    repository: Path, dependency_collection: list[tuple[str, ...]]
) -> None:
    base, _lock, _manifest = _dependency_update(repository)
    relative = "backend/tests/factories/support.py"
    source = repository / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("VALUE = 1\n")

    def nominate(_root: Path, paths: tuple[str, ...], **options: Any) -> dict[str, Any]:
        evidence = _dependency_evidence(paths, **options)
        support = _support_evidence((relative,))["observations"][0]
        evidence["observations"] = [
            support if row["changed_path"] == relative else row
            for row in evidence["observations"]
        ]
        return evidence

    plan = owner.admit_change(repository, base=base, nominator=nominate)
    assert not plan.unverified
    assert "collection" in plan.evidence["dependency_admission"]
    assert "pytest_admission" not in plan.evidence
    assert plan.evidence["verification_support_admission"]["paths"] == [relative]
    owner.require_current_plan(repository, plan)


def _synthetic_vitest_collection(
    root: Path, targets: tuple[str, ...]
) -> dict[str, Any]:
    return {
        "requested": list(targets),
        "selected": [{"file": path, "projectName": "unit"} for path in targets],
        "unavailable_advisory_targets": [],
        "native_project_root": str(root / "frontend"),
        "native_execution": {
            "argv": [
                "npm",
                "exec",
                "--offline",
                "--no",
                "--",
                "vitest",
                "list",
                *("./" + path.removeprefix("frontend/") for path in targets),
                "--filesOnly",
                "--json=/tmp/declared-native-vitest-collection.json",
            ],
            "returncode": 0,
            "process_group_quiescent": True,
        },
    }


@pytest.mark.parametrize("focused", [False, True])
def test_incomplete_collection_is_explicit_focused_feedback_only(
    repository: Path, monkeypatch: pytest.MonkeyPatch, focused: bool
) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        owner,
        "collect_native_pytest",
        lambda paths, **options: _synthetic_pytest_collection(paths, calls, **options),
    )
    plan = _incomplete_support_plan(repository, focused_feedback=focused)
    assert plan.unverified
    assert bool(calls) is focused
    assert ("verification_support_admission" in plan.evidence) is focused


@pytest.mark.parametrize("focused", [False, True])
def test_new_python_eligibility_failure_stops_merge_frontend_collection(
    repository: Path, monkeypatch: pytest.MonkeyPatch, focused: bool
) -> None:
    (repository / "behavior.py").write_text("VALUE = 1\n")
    frontend = repository / "frontend/src/behavior.ts"
    frontend.parent.mkdir(parents=True)
    frontend.write_text("export const value = 1;\n")
    calls: list[tuple[str, ...]] = []

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            if row["changed_path"].startswith("frontend/"):
                row["nominations"] = [
                    {
                        "workspace_prefix": "",
                        "nomination": {
                            "available": True,
                            "runner_evidence": "vitest",
                            "verification_target": {
                                "path": "frontend/src/behavior.test.ts"
                            },
                        },
                    }
                ]
        return evidence

    def collect(root: Path, targets: tuple[str, ...]) -> dict[str, Any]:
        calls.append(targets)
        return _synthetic_vitest_collection(root, targets)

    monkeypatch.setattr(
        owner,
        "collect_native_pytest",
        lambda *_args, **_options: NativePytestCollection((), ()),
    )
    monkeypatch.setattr(owner, "collect_native_vitest", collect)
    plan = owner.admit_change(
        repository, base="HEAD", nominator=nominate, focused_feedback=focused
    )
    assert "NO_EXECUTABLE_VERIFIER:behavior.py" in plan.unverified
    assert bool(calls) is focused


@pytest.mark.parametrize("missing_all", [False, True])
def test_frontend_support_claims_only_actual_native_consumers(
    repository: Path, monkeypatch: pytest.MonkeyPatch, missing_all: bool
) -> None:
    relative = "frontend/e2e/fixtures/support.ts"
    source = repository / relative
    source.parent.mkdir(parents=True)
    source.write_text("export const value = 1;\n")
    baseline = owner.admit_change(
        repository, base="HEAD", nominator=lambda _root, paths: _support_evidence(paths)
    )
    assert not baseline.unverified and baseline.frontend
    raw_observations = baseline.evidence["observations"]

    def collect(root: Path, targets: tuple[str, ...]) -> dict[str, Any]:
        result = _synthetic_vitest_collection(root, targets)
        result["selected"] = [] if missing_all else result["selected"][:1]
        result["unavailable_advisory_targets"] = (
            list(targets) if missing_all else list(targets[1:])
        )
        return result

    monkeypatch.setattr(owner, "collect_native_vitest", collect)
    plan = owner.admit_change(
        repository,
        base="HEAD",
        nominator=lambda _root, paths: _support_evidence(paths),
        focused_feedback=True,
    )
    assert plan.evidence["observations"] == raw_observations
    assert len(plan.frontend) == (0 if missing_all else 1)
    assert plan.evidence["frontend_admission"]["collection"][
        "unavailable_advisory_targets"
    ]
    assert ("verification_support_admission" in plan.evidence) is not missing_all
    if missing_all:
        assert f"SHARED_FIXTURE_CONSUMER_SCOPE_UNVERIFIED:{relative}" in plan.unverified
        assert VERIFICATION_SUPPORT_OBLIGATION not in plan.obligations
    else:
        assert not plan.unverified
        assert plan.evidence["verification_support_admission"]["paths"] == [relative]


def test_changed_frontend_verifier_without_native_members_remains_unverified(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relative = "frontend/e2e/changed.spec.ts"
    source = repository / relative
    source.parent.mkdir(parents=True)
    source.write_text("test('browser', () => {});\n")

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        evidence["observations"][0].update(
            state="CHANGED_TEST",
            nominations=[
                {
                    "workspace_prefix": "",
                    "nomination": {
                        "available": True,
                        "runner_evidence": "vitest",
                        "verification_target": {"path": relative},
                    },
                }
            ],
        )
        return evidence

    def collect(root: Path, targets: tuple[str, ...]) -> dict[str, Any]:
        result = _synthetic_vitest_collection(root, targets)
        result.update(selected=[], unavailable_advisory_targets=list(targets))
        return result

    monkeypatch.setattr(owner, "collect_native_vitest", collect)
    plan = owner.admit_change(
        repository, base="HEAD", nominator=nominate, focused_feedback=True
    )
    assert not plan.frontend
    assert f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{relative}" in plan.unverified


def test_frontend_phase_and_aggregation_refuse_omitted_native_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _phase_test_plan().model_copy(
        update={
            "static": (),
            "pytest": (),
            "frontend": (
                "frontend/src/behavior.test.ts",
                "frontend/--config=other.test.ts",
            ),
        }
    )
    evidence = {
        "frontend_admission": {
            "collection": _synthetic_vitest_collection(tmp_path, plan.frontend)
        }
    }
    plan = plan.model_copy(update={"evidence": evidence})
    native = _phase_test_parts(plan)[1]["outcomes"][0]["native_report"]
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)

    def execute(*argv: str, **_options: Any) -> Any:
        assert argv[4:6] == ("./src/behavior.test.ts", "./--config=other.test.ts")
        report = next(
            value.split("=", 1)[1]
            for value in argv
            if value.startswith("--outputFile=")
        )
        Path(report).write_text(json.dumps(native))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(owner, "run_command", execute)
    result = owner.execute_change(
        tmp_path, plan, mode="focused", workers=1, phase="behavioral"
    )
    assert result["status"] == "INCOMPLETE"
    assert "missing, duplicated or extra" in result["reason"]
    partial = {
        "plan": plan.model_dump(mode="json"),
        "phase": "behavioral",
        "status": "CHECKS_PASSED",
        "outcomes": [
            {
                "owner": "Frontend behavior",
                "returncode": 0,
                "native_report": native,
            }
        ],
    }
    with pytest.raises(ValueError, match="missing, duplicated or extra"):
        owner.aggregate_change(tmp_path, plan, [partial], mode="focused")


def test_frontend_execution_refuses_source_scratch_before_starting_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _phase_test_plan().model_copy(
        update={"frontend": ("frontend/src/behavior.test.ts",)}
    )
    assert not native_frontend_temporary_base(tmp_path).is_relative_to(tmp_path)
    monkeypatch.setattr(owner, "require_current_plan", lambda *_args: None)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    effects: list[str] = []

    def unexpected_effect(*_args: Any, **_options: Any) -> Any:
        effects.append("effect")
        raise AssertionError("Invalid scratch authority must stop before checks")

    monkeypatch.setattr(owner, "run_command", unexpected_effect)
    monkeypatch.setattr(tempfile, "TemporaryDirectory", unexpected_effect)
    with pytest.raises(ValueError, match="outside source"):
        owner.execute_change(tmp_path, plan, mode="focused", workers=1)
    assert effects == []


def _controller_browser_report(root: Path, *, executed: bool) -> dict[str, Any]:
    project = root / "frontend"
    return {
        "config": {
            "configFile": str(project / "playwright.config.ts"),
            "rootDir": str(project / "e2e"),
            "version": "declared-native-browser-fixture",
            "forbidOnly": True,
            "projects": [
                {
                    "id": name,
                    "name": name,
                    "repeatEach": 1,
                    "retries": 0,
                    "testDir": str(project / "e2e"),
                }
                for name in ("chromium", "firefox", "webkit", "mobile", "tablet")
            ],
        },
        "suites": [
            {
                "title": "native[case].ts",
                "specs": [
                    {
                        "id": f"native-browser-{index}",
                        "title": f"native browser case {index}",
                        "file": "native[case].ts",
                        "line": index + 1,
                        "column": 1,
                        "ok": True,
                        "tests": [
                            {
                                "projectId": "chromium",
                                "projectName": "chromium",
                                "expectedStatus": "passed",
                                "status": "expected" if executed else "skipped",
                                "results": [
                                    {"status": "passed", "retry": 0, "errors": []}
                                ]
                                if executed
                                else [],
                            }
                        ],
                    }
                    for index in range(2)
                ],
            }
        ],
        "errors": [],
        "stats": {
            "expected": 2 if executed else 0,
            "skipped": 0 if executed else 2,
            "unexpected": 0,
            "flaky": 0,
        },
    }


def _controller_browser_plan(root: Path) -> owner.ChangeVerificationPlan:
    from oh_goon.repository_tooling.frontend_test_results import (
        native_playwright_arguments,
    )

    project = root / "frontend"
    project.mkdir(exist_ok=True)
    target = "frontend/e2e/native[case].ts"
    head = owner._git(root, "rev-parse", "HEAD").strip()
    collection = {
        "requested": [target],
        "unavailable_advisory_targets": [],
        "selected": [
            {
                "id": f"native-browser-{index}",
                "title": f"native browser case {index}",
                "file": target,
                "line": index + 1,
                "column": 1,
                "project_id": "chromium",
                "project_name": "chromium",
                "occurrence": 0,
            }
            for index in range(2)
        ],
        "native_project_root": str(project),
        "native_report": _controller_browser_report(root, executed=False),
        "native_execution": {
            "argv": [
                "npm",
                "exec",
                "--offline",
                "--no",
                "--",
                "playwright",
                "test",
                "--list",
                "--reporter=json",
                "--pass-with-no-tests",
                *native_playwright_arguments(project, (target,)),
                "--output=/tmp/declared-browser-proof/artifacts",
            ],
            "returncode": 0,
            "process_group_quiescent": True,
            "report_path": "/tmp/declared-browser-proof/collection.json",
        },
    }
    return _phase_test_plan().model_copy(
        update={
            "base": head,
            "candidate": head,
            "source_identity": canonical_source_identity(root),
            "changed_paths": (target,),
            "static": (),
            "pytest": (),
            "frontend": (),
            "browser": (target,),
            "evidence": {"browser_admission": {"collection": collection}},
        }
    )


@pytest.mark.parametrize("defect", ("omitted", "skipped", "context", "unsettled"))
def test_browser_controller_executes_original_owner_and_rejects_partial_receipts(
    repository: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    import re

    monkeypatch.setattr(owner, "canonical_source_identity", canonical_source_identity)
    plan = _controller_browser_plan(repository)
    owner.require_current_plan(repository, plan)
    native = _controller_browser_report(repository, executed=True)
    metadata = {
        "actualWorkers": 1,
        "ci": {"type": "github-actions"},
        "gitCommit": {"sha": "a" * 40},
    }
    config = native["config"]
    for row in (config, *config["projects"]):
        row["metadata"] = dict(metadata)
    expected_report = copy.deepcopy(native)
    git_diff = "diff --git a/fixture b/fixture\n" * 4096
    for row in (config, *config["projects"]):
        row["metadata"]["gitDiff"] = git_diff
    execution_state = {"settled": True}
    calls: list[tuple[str, ...]] = []
    original_command = run_command
    selected_cache = repository.parent / "selected browser cache"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(selected_cache))

    def execute(*argv: str, **options: Any) -> Any:
        if argv[0] == "git":
            return original_command(*argv, **options)
        calls.append(argv)
        assert argv[:5] == ("npm", "run", "browser:test", "--", "--reporter=json")
        assert argv[5] == "--project=chromium"
        assert re.fullmatch(argv[6], str(repository / plan.browser[0]))
        assert len(argv) == 8 and argv[7].startswith("--output=")
        assert options["cwd"] == repository / "frontend"
        assert options["require_process_group_quiescence"] is True
        assert options["parent_death_signal"] is True
        assert options["env"]["PLAYWRIGHT_BROWSERS_PATH"] == str(selected_cache)
        assert options["env"]["OH_GOON_BROWSER_REUSE_SERVER"] == "0"
        report = Path(options["env"]["PLAYWRIGHT_JSON_OUTPUT_FILE"])
        assert report.parent.stat().st_mode & 0o077 == 0
        assert not report.is_relative_to(repository)
        Path(report).write_text(json.dumps(native))
        return SimpleNamespace(
            argv=argv,
            returncode=0,
            supervisor=SimpleNamespace(
                final_process_group_quiescent=execution_state["settled"]
            ),
        )

    monkeypatch.setattr(owner, "run_command", execute)
    baseline = owner.execute_change(
        repository, plan, mode="focused", workers=1, phase="behavioral"
    )
    assert baseline["status"] == "CHECKS_PASSED"
    assert len(calls) == 1
    outcome = baseline["outcomes"][0]
    assert outcome["owner"] == "Frontend browser"
    assert outcome["native_report"] == expected_report
    assert outcome["native_execution"] == {
        "argv": list(calls[0]),
        "process_group_quiescent": True,
    }
    part = {"plan": plan.model_dump(mode="json"), "phase": "behavioral", **baseline}
    assert (
        owner.aggregate_change(repository, plan, [part], mode="focused")["status"]
        == "CHECKS_PASSED"
    )

    if defect == "omitted":
        native["suites"][0]["specs"].pop()
        native["stats"]["expected"] = 1
    elif defect == "skipped":
        native["suites"][0]["specs"][0]["tests"][0]["results"][0]["status"] = "skipped"
    elif defect == "context":
        native["config"]["version"] = "changed-native-browser"
    else:
        execution_state["settled"] = False
    refused = owner.execute_change(
        repository, plan, mode="focused", workers=1, phase="behavioral"
    )
    assert refused["status"] == "INCOMPLETE"
    damaged = copy.deepcopy(part)
    damaged["outcomes"][0]["native_report"] = copy.deepcopy(native)
    damaged["outcomes"][0]["native_execution"]["process_group_quiescent"] = (
        execution_state["settled"]
    )
    with pytest.raises(ValueError):
        owner.aggregate_change(repository, plan, [damaged], mode="focused")


def test_admission_uses_configured_native_browser_membership_without_relabeling_unknown_scope(
    repository: Path, monkeypatch: pytest.MonkeyPatch, native_frontend_toolchain: None
) -> None:
    import shutil

    from oh_goon.repository_tooling.frontend_test_results import (
        collect_native_playwright,
        collect_native_vitest,
    )

    toolchain = Path(__file__).resolve().parents[2] / "frontend/node_modules"
    if (
        shutil.which("npm") is None
        or not (toolchain / "@playwright/test/package.json").is_file()
    ):
        pytest.skip("initialized native npm/Playwright environment required")
    project = repository / "frontend"
    project.mkdir()
    (project / "node_modules").symlink_to(toolchain, target_is_directory=True)
    (repository / ".gitignore").write_text("frontend/node_modules\n")
    owner._git(repository, "add", ".gitignore")
    configuration = {
        "package.json": '{"name":"native-admission-fixture","private":true,"type":"module"}',
        "vitest.config.ts": 'export default {test:{include:["unit-only.test.ts"]}};\n',
        "playwright.config.ts": 'export default {testDir:"./e2e",testMatch:"**/advised_check.ts",projects:[{name:"chromium"}],forbidOnly:true};\n',
    }
    for filename, text in configuration.items():
        (project / filename).write_text(text)
        owner._git(repository, "add", "frontend/" + filename)
    owner._git(
        repository,
        "-c",
        "user.name=Verifier",
        "-c",
        "user.email=verifier@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "native frontend contexts",
    )
    target = "frontend/e2e/advised_check.ts"
    source = repository / target
    source.parent.mkdir()
    source.write_text(
        'import {test} from "@playwright/test";\ntest("configured native browser case",()=>{throw new Error("collection must not execute assertions");});\n'
    )
    unknown = "frontend/src/unqualified.ts"
    unqualified = repository / unknown
    unqualified.parent.mkdir()
    unqualified.write_text("export const unknown = 1;\n")
    original_observations: list[dict[str, Any]] = []

    def nominate(_root: Path, paths: tuple[str, ...]) -> dict[str, Any]:
        evidence = _evidence(paths)
        for row in evidence["observations"]:
            if row["changed_path"] == target:
                row.update(
                    state="CHANGED_TEST",
                    nominations=[
                        {
                            "workspace_prefix": "",
                            "nomination": {
                                "available": True,
                                "runner_evidence": "vitest",
                                "verification_target": {"path": target},
                            },
                        }
                    ],
                )
            else:
                row.update(state="UNAVAILABLE", nominations=[])
                row["qualification"]["completeness"] = "unknown"
        original_observations.extend(copy.deepcopy(evidence["observations"]))
        return evidence

    native_calls: list[tuple[str, tuple[str, ...]]] = []

    def vitest(root: Path, targets: tuple[str, ...]) -> dict[str, Any]:
        native_calls.append(("vitest", targets))
        return collect_native_vitest(root, targets)

    def browser(root: Path, targets: tuple[str, ...]) -> dict[str, Any]:
        native_calls.append(("playwright", targets))
        return collect_native_playwright(root, targets)

    monkeypatch.setattr(owner, "collect_native_vitest", vitest)
    monkeypatch.setattr(owner, "collect_native_playwright", browser)
    plan = owner.admit_change(
        repository, base="HEAD", nominator=nominate, focused_feedback=True
    )
    assert native_calls == [("vitest", (target,)), ("playwright", (target,))]
    assert plan.frontend == () and plan.browser == (target,)
    assert plan.evidence["frontend_admission"]["collection"]["selected"] == []
    assert plan.evidence["browser_admission"]["collection"]["selected"]
    assert plan.evidence["observations"] == original_observations
    assert f"CHANGED_TEST_HAS_NO_NATIVE_MEMBERS:{target}" not in plan.unverified
    assert plan.unverified == (f"NO_QUALIFIED_VERIFIER:{unknown}",)


@pytest.fixture
def native_frontend_toolchain() -> None:
    """Declare the locked npm capability without running setup in collection."""


@pytest.mark.parametrize("admission", ("pytest_admission", "dependency_admission"))
@pytest.mark.parametrize("selected_native", (False, True))
def test_native_pytest_frontend_capability_prepares_tools_without_static_obligation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    admission: str,
    selected_native: bool,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    outputs = control / "outputs"
    native = {
        "file": "scripts/tests/test_native_owner.py",
        "selector": "scripts/tests/test_native_owner.py::test_native",
        "native_frontend": "true",
    }
    portable = {
        "file": "scripts/tests/test_native_owner.py",
        "selector": "scripts/tests/test_native_owner.py::test_portable",
    }
    plan = _phase_test_plan().model_copy(
        update={
            "static": (),
            "frontend": (),
            "browser": (),
            "evidence": {
                admission: {
                    "collection": {
                        "selected": [portable, native]
                        if selected_native
                        else [portable],
                        "deselected": [] if selected_native else [native],
                    }
                }
            },
        }
    )
    original = plan.model_dump(mode="json")
    monkeypatch.setattr(owner, "admit_change", lambda *_args, **_options: plan)
    assert (
        owner.main(
            [
                "--root",
                str(source),
                "--mode",
                "focused",
                "--plan",
                str(control / "plan.json"),
                "--github-output",
                str(outputs),
            ]
        )
        == 0
    )
    exported = dict(row.split("=", 1) for row in outputs.read_text().splitlines())
    assert exported["frontend"] == str(selected_native).lower()
    assert exported["browser"] == "false"
    assert exported["static_phase"] == "false"
    assert exported["behavioral_phase"] == "true"
    assert owner._read_json(control / "plan.json") == original
    assert plan.static == () and plan.frontend == () and plan.browser == ()
