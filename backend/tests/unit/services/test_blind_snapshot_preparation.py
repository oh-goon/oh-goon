"""M06 adversarial proof for sanitized blind snapshot preparation.

The prepared target is materialized only from a frozen Agent source
capture, so a source checkout whose Git history, working tree and
grader-private namespace all contain an excluded marker must yield a
target from which that marker cannot be recovered through the working
tree, Git history/objects/refs, symlinks, planted files, or parent
paths — and preparation must fail closed when the candidate cannot be
bound. See ``docs/development/BLIND_VERIFICATION_THREAT_MODEL.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_source import (
    FrozenAgentSourceCapture,
    FrozenSourceMember,
    FrozenSourceTree,
)
from oh_goon.core.product_identity import stable_id
from oh_goon.runtime.goon_templates import GoonTemplateStore
from oh_goon.services.blind_snapshot_preparation import (
    MANIFEST_NAME,
    prepare_blind_snapshot,
    verify_blind_snapshot,
)
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver

MARKER = "SYNTHETIC-GRADER-ONLY-ANSWER-7f3a"
ANSWER_PATH = Path("docs/certification/answers/synthetic.json")

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Blind Fixture",
        "GIT_AUTHOR_EMAIL": "blind-fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Blind Fixture",
        "GIT_COMMITTER_EMAIL": "blind-fixture@example.invalid",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    result = subprocess.run(["git", *args], cwd=cwd, env=env, text=True, capture_output=True)
    if check and result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd}:\n{result.stdout}\n{result.stderr}"
        )
    return result


def _origin_with_history(tmp_path: Path) -> Path:
    """A real Git checkout whose history, HEAD and tree all hold the marker."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--initial-branch=main")
    (origin / "public.txt").write_text("public evidence\n", encoding="utf-8")
    answer = origin / ANSWER_PATH
    answer.parent.mkdir(parents=True)
    answer.write_text(f"{MARKER}\n", encoding="utf-8")
    (origin / "notes").mkdir()
    (origin / "notes" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    _git(origin, "add", ".")
    _git(origin, "commit", "-m", "add public evidence and synthetic answers")
    _git(origin, "tag", "synthetic-answers")
    return origin


def _capture_from_origin(tmp_path: Path, origin: Path):
    goons = tmp_path / "goons" / "agent" / "capture"
    goons.mkdir(parents=True)
    (goons / "README.md").write_text("# capture\n", encoding="utf-8")
    (goons / "goon.yml").write_text(
        """inputs:
  repo: {type: repository_reference}
  skill: {type: skill_reference}
  acceptance: {type: acceptance_profile}
steps:
- run: echo not-executable
""",
        encoding="utf-8",
    )
    plan = tmp_path / "plan.yml"
    plan.write_text("inputs: [repo, skill, acceptance]\ngoons: [agent/capture]\n", encoding="utf-8")
    repo_root = tmp_path / "repo-root"
    # The authorized root holds the checkout itself as the selected tree.
    (repo_root / "checkout").mkdir(parents=True)
    shutil.copytree(origin, repo_root / "checkout", dirs_exist_ok=True)
    skill_root = tmp_path / "skill-root" / "team" / "review"
    skill_root.mkdir(parents=True)
    (skill_root / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    resolver = FleetPlanResolver(goon_templates=GoonTemplateStore(tmp_path / "goons"))
    _, sha = resolver.input_definitions_with_source(plan)
    return resolver.capture_agent_sources(
        plan,
        inputs={"repo": "local:checkout", "skill": "local:team/review", "acceptance": "review"},
        repository_root=repo_root,
        skill_root=tmp_path / "skill-root",
        allowed_acceptance=("review",),
        expected_source_sha256=sha,
    )


def _tree(kind: str, files: dict[str, bytes]) -> FrozenSourceTree:
    members = tuple(
        FrozenSourceMember(
            path=path,
            sha256=hashlib.sha256(data).hexdigest(),
            data=data,
        )
        for path, data in sorted(files.items())
    )
    manifest = [{"path": m.path, "sha256": m.sha256, "bytes": len(m.data)} for m in members]
    return FrozenSourceTree(
        kind=kind,
        content_identity=stable_id("agent-source-closure-v1", {"members": manifest}),
        members=members,
    )


def _hand_built_capture(repository_files: dict[str, bytes]) -> FrozenAgentSourceCapture:
    return FrozenAgentSourceCapture(
        plan_source_sha256="0" * 64,
        plan_graph_identity="plan-graph",
        acceptance_profile="review",
        repository_reference="local:checkout",
        resolved_skill_reference="local:team/review",
        authored_skill_reference="local:team/review",
        repository=_tree("repository", repository_files),
        skill=_tree("skill", {"SKILL.md": b"# Review\n"}),
    )


def test_prepared_target_contains_only_captured_members_and_no_git(tmp_path: Path) -> None:
    origin = _origin_with_history(tmp_path)
    capture = _capture_from_origin(tmp_path, origin)
    assert capture.repository.content_identity
    destination = tmp_path / "blind"

    prepared = prepare_blind_snapshot(
        capture,
        destination=destination,
        candidate_identity=capture.repository.content_identity,
    )

    assert prepared.destination == destination.resolve()
    assert prepared.candidate_identity == capture.repository.content_identity
    assert prepared.capture_identity == capture.capture_identity
    assert prepared.snapshot_digest
    files = {
        path.relative_to(destination).as_posix()
        for path in destination.rglob("*")
        if path.is_file() and not path.is_symlink()
    }
    assert files == {"public.txt", "notes/guide.md", MANIFEST_NAME}
    assert not (destination / ".git").exists()
    assert not (destination / ANSWER_PATH).exists()
    assert (destination / "public.txt").read_bytes() == b"public evidence\n"
    manifest = json.loads((destination / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["candidate_identity"] == capture.repository.content_identity
    assert manifest["capture_identity"] == capture.capture_identity
    assert manifest["repository_content_identity"] == capture.repository.content_identity
    assert manifest["snapshot_digest"] == prepared.snapshot_digest
    assert [entry["path"] for entry in manifest["members"]] == [
        "notes/guide.md",
        "public.txt",
    ]
    assert MARKER not in json.dumps(manifest)


def test_prepared_target_has_no_git_history_objects_or_refs(tmp_path: Path) -> None:
    origin = _origin_with_history(tmp_path)
    capture = _capture_from_origin(tmp_path, origin)
    destination = tmp_path / "blind"
    prepare_blind_snapshot(
        capture, destination=destination, candidate_identity=capture.repository.content_identity
    )

    # No repository at all: every history/objects/refs path fails closed.
    assert _git(destination, "status", "--porcelain", check=False).returncode != 0
    assert _git(destination, "show", f"HEAD:{ANSWER_PATH.as_posix()}", check=False).returncode != 0
    assert _git(destination, "log", "-p", "--all", check=False).returncode != 0
    assert _git(destination, "rev-list", "--all", "--objects", check=False).returncode != 0
    assert _git(destination, "fsck", check=False).returncode != 0
    assert _git(destination, "cat-file", "-p", "HEAD", check=False).returncode != 0
    # The marker is absent from every byte under the prepared target.
    for path in destination.rglob("*"):
        if path.is_file():
            assert MARKER.encode() not in path.read_bytes()


def test_preparation_does_not_reread_source_after_capture(tmp_path: Path) -> None:
    origin = _origin_with_history(tmp_path)
    capture = _capture_from_origin(tmp_path, origin)
    (origin / "public.txt").write_text("changed after capture\n", encoding="utf-8")
    destination = tmp_path / "blind"
    prepare_blind_snapshot(
        capture, destination=destination, candidate_identity=capture.repository.content_identity
    )
    assert (destination / "public.txt").read_bytes() == b"public evidence\n"


def test_preparation_fails_closed_when_candidate_cannot_be_bound(tmp_path: Path) -> None:
    origin = _origin_with_history(tmp_path)
    capture = _capture_from_origin(tmp_path, origin)
    other = _hand_built_capture({"other.txt": b"other\n"})
    for bad in ("", "not-the-candidate", other.repository.content_identity, None):
        destination = tmp_path / f"blind-{len(bad) if bad else 'empty'}"
        with pytest.raises(FleetPlanInvalid, match="candidate"):
            prepare_blind_snapshot(capture, destination=destination, candidate_identity=bad)  # type: ignore[arg-type]
        assert not destination.exists()
        assert not list(tmp_path.glob(".blind-*.blind-staging-*"))
    with pytest.raises(FleetPlanInvalid, match="capture identity"):
        prepare_blind_snapshot(
            capture,
            destination=tmp_path / "blind-capture-mismatch",
            candidate_identity=capture.repository.content_identity,
            expected_capture_identity=other.capture_identity,
        )
    assert not (tmp_path / "blind-capture-mismatch").exists()


def test_preparation_refuses_existing_destination_and_preserves_it(tmp_path: Path) -> None:
    capture = _hand_built_capture({"public.txt": b"public\n"})
    destination = tmp_path / "blind"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep\n", encoding="utf-8")
    with pytest.raises(FleetPlanInvalid, match="already exists"):
        prepare_blind_snapshot(
            capture, destination=destination, candidate_identity=capture.repository.content_identity
        )
    assert (destination / "keep.txt").read_text(encoding="utf-8") == "keep\n"


def test_preparation_refuses_destination_nested_inside_git_checkout(tmp_path: Path) -> None:
    origin = _origin_with_history(tmp_path)
    capture = _capture_from_origin(tmp_path, origin)
    nested = origin / "blind"
    with pytest.raises(FleetPlanInvalid, match="Git checkout"):
        prepare_blind_snapshot(
            capture, destination=nested, candidate_identity=capture.repository.content_identity
        )
    assert not nested.exists()


def test_preparation_refuses_excluded_members_in_hand_built_capture(tmp_path: Path) -> None:
    cases = {
        "git": {".git/config": b"[core]\n", "public.txt": b"public\n"},
        "answers": {ANSWER_PATH.as_posix(): f"{MARKER}\n".encode(), "public.txt": b"public\n"},
        "dotenv": {".env": b"SECRET=1\n", "public.txt": b"public\n"},
        "nested-git": {"sub/.git/HEAD": b"ref: refs/heads/main\n", "public.txt": b"public\n"},
        "transient": {"__pycache__/mod.pyc": b"\x00", "public.txt": b"public\n"},
    }
    for name, files in cases.items():
        capture = _hand_built_capture(files)
        destination = tmp_path / f"blind-{name}"
        with pytest.raises(FleetPlanInvalid):
            prepare_blind_snapshot(
                capture,
                destination=destination,
                candidate_identity=capture.repository.content_identity,
            )
        assert not destination.exists(), name


def test_verify_reproves_binding_and_detects_tampering(tmp_path: Path) -> None:
    capture = _hand_built_capture({"public.txt": b"public\n", "notes/guide.md": b"# Guide\n"})
    destination = tmp_path / "blind"
    prepared = prepare_blind_snapshot(
        capture, destination=destination, candidate_identity=capture.repository.content_identity
    )
    verified = verify_blind_snapshot(
        destination, expected_candidate_identity=capture.repository.content_identity
    )
    assert verified == prepared

    with pytest.raises(FleetPlanInvalid, match="different candidate"):
        verify_blind_snapshot(destination, expected_candidate_identity="someone-else")

    (destination / "public.txt").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(FleetPlanInvalid, match="digest mismatch"):
        verify_blind_snapshot(
            destination, expected_candidate_identity=capture.repository.content_identity
        )


def test_verify_rejects_planted_files_symlinks_and_git_metadata(tmp_path: Path) -> None:
    capture = _hand_built_capture({"public.txt": b"public\n"})
    destination = tmp_path / "blind"
    prepare_blind_snapshot(
        capture, destination=destination, candidate_identity=capture.repository.content_identity
    )
    outside = tmp_path / "outside-answer.txt"
    outside.write_text(f"{MARKER}\n", encoding="utf-8")

    (destination / "planted.txt").write_text(f"{MARKER}\n", encoding="utf-8")
    with pytest.raises(FleetPlanInvalid, match="exactly the manifest members"):
        verify_blind_snapshot(
            destination, expected_candidate_identity=capture.repository.content_identity
        )
    (destination / "planted.txt").unlink()

    os.symlink(outside, destination / "escape-link")
    with pytest.raises(FleetPlanInvalid, match="symlink"):
        verify_blind_snapshot(
            destination, expected_candidate_identity=capture.repository.content_identity
        )
    (destination / "escape-link").unlink()

    (destination / ".git").mkdir()
    with pytest.raises(FleetPlanInvalid, match="Git metadata"):
        verify_blind_snapshot(
            destination, expected_candidate_identity=capture.repository.content_identity
        )
    (destination / ".git").rmdir()


def test_verify_rejects_manifest_tampering(tmp_path: Path) -> None:
    capture = _hand_built_capture({"public.txt": b"public\n"})
    destination = tmp_path / "blind"
    prepare_blind_snapshot(
        capture, destination=destination, candidate_identity=capture.repository.content_identity
    )
    manifest = json.loads((destination / MANIFEST_NAME).read_text(encoding="utf-8"))
    manifest["candidate_identity"] = "forged-candidate"
    (destination / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    with pytest.raises(FleetPlanInvalid):
        verify_blind_snapshot(
            destination, expected_candidate_identity=capture.repository.content_identity
        )
