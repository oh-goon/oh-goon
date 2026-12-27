"""M02 fixture proof that Git history exposes excluded answers.

These are characterization tests for a known, recorded gap (see
``docs/development/BLIND_VERIFICATION_THREAT_MODEL.md``): deleting
``docs/certification/answers`` from the working tree of a plain clone
does not blind it, because the current blind scan is names-only over
the working tree and skips ``.git``. The tests intentionally assert
that the scan *passes* while Git still recovers the excluded material
from ``HEAD``, history, refs, and objects. They are detection proof
for M02, not preparation proof; M06 must replace them with negative
proof that a prepared blind target fails closed on every path.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.services.agent_authoring_sources import _require_blind_native_workspace

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is required for blind-history fixtures"
)

ANSWER_PATH = Path("docs/certification/answers/synthetic.json")
MARKER = "SYNTHETIC-GRADER-ONLY-ANSWER-7f3a"


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Blind Fixture",
        "GIT_AUTHOR_EMAIL": "blind-fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Blind Fixture",
        "GIT_COMMITTER_EMAIL": "blind-fixture@example.invalid",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    result = subprocess.run(
        ["git", *args], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd} (rc={result.returncode}):\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result


def _make_origin(tmp_path: Path) -> Path:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--initial-branch=main")
    (origin / "public.txt").write_text("public evidence\n", encoding="utf-8")
    answer = origin / ANSWER_PATH
    answer.parent.mkdir(parents=True)
    answer.write_text(f"{MARKER}\n", encoding="utf-8")
    _git(origin, "add", ".")
    _git(origin, "commit", "-m", "add public evidence and synthetic answers")
    return origin


def _plain_clone(tmp_path: Path, origin: Path) -> Path:
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", str(origin), str(clone))
    return clone


def test_blind_scan_rejects_answers_present_in_working_tree(tmp_path: Path) -> None:
    clone = _plain_clone(tmp_path, _make_origin(tmp_path))

    assert (clone / ANSWER_PATH).is_file()
    with pytest.raises(FleetPlanInvalid, match="grader-only"):
        _require_blind_native_workspace(clone)


def test_working_tree_deletion_leaves_head_retrievable_and_scan_passes(
    tmp_path: Path,
) -> None:
    clone = _plain_clone(tmp_path, _make_origin(tmp_path))

    shutil.rmtree(clone / "docs/certification/answers")
    assert not (clone / ANSWER_PATH).exists()
    assert ANSWER_PATH.as_posix() in _git(clone, "status", "--porcelain").stdout

    # The names-only scan sees no grader path in the working tree and
    # skips .git, so it passes even though HEAD still holds the answer.
    _require_blind_native_workspace(clone)

    assert MARKER in _git(clone, "show", f"HEAD:{ANSWER_PATH.as_posix()}").stdout


def test_committed_deletion_leaves_history_refs_and_objects_retrievable(
    tmp_path: Path,
) -> None:
    clone = _plain_clone(tmp_path, _make_origin(tmp_path))
    # Keep the pre-deletion commit reachable from a ref other than main.
    _git(clone, "tag", "synthetic-answers")
    _git(clone, "branch", "synthetic-answers-branch")

    _git(clone, "rm", "-r", "--quiet", str(ANSWER_PATH.parent))
    _git(clone, "commit", "-m", "remove answers from HEAD")
    assert not (clone / ANSWER_PATH).exists()

    # HEAD is now clean...
    assert _git(clone, "show", f"HEAD:{ANSWER_PATH.as_posix()}", check=False).returncode != 0
    # ...and the names-only scan passes.
    _require_blind_native_workspace(clone)

    # ...but history, the extra refs, and the object store still expose it.
    assert MARKER in _git(clone, "show", f"HEAD~1:{ANSWER_PATH.as_posix()}").stdout
    assert MARKER in _git(clone, "show", f"synthetic-answers:{ANSWER_PATH.as_posix()}").stdout
    assert MARKER in _git(clone, "log", "-p", "--all", "--", str(ANSWER_PATH)).stdout
    assert _git(clone, "log", "--all", "-S", MARKER, "--oneline").stdout.strip()
    objects = _git(clone, "rev-list", "--all", "--objects").stdout.splitlines()
    blob_lines = [line for line in objects if line.rsplit(" ", 1)[-1] == ANSWER_PATH.as_posix()]
    assert blob_lines, "answer blob must remain enumerated by rev-list --all --objects"
    assert MARKER in _git(clone, "cat-file", "-p", blob_lines[0].split()[0]).stdout
