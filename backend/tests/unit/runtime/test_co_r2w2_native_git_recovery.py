"""Workspace recovery with native Git, captured source and real process-exit cuts."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from oh_goon.core.errors import WorkspaceStateStale
from oh_goon.core.models.workspace import WorkspaceRef
from oh_goon.core.vocabulary.workspace import WorkspaceKind, WorkspaceLifecycleState
from oh_goon.integrations.source_snapshot import SourceSnapshotBinding
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ("git", *args), cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _setup(
    root: Path,
) -> tuple[RepositoryWorkspaceAuthority, Path, SourceSnapshotBinding, WorkspaceRef]:
    source = root / "original"
    source.mkdir()
    _git("init", "-q", cwd=source)
    _git("config", "user.name", "Owner Regression", cwd=source)
    _git("config", "user.email", "test@example.invalid", cwd=source)
    (source / "app.py").write_text("VERSION = 1\n")
    _git("add", ".", cwd=source)
    _git("commit", "-qm", "source", cwd=source)
    revision = _git("rev-parse", "HEAD", cwd=source)
    owner = RepositoryWorkspaceAuthority(
        LocalDatabase(root / "state" / "oh-goon.db", journal_mode="DELETE")
    )
    read = owner.request(
        repository_id="repo", base_revision=revision, kind=WorkspaceKind.READ_SNAPSHOT
    )
    owner.allocate(read.workspace_id, expected_state_version=0)
    _ready, binding = owner.materialize_read_snapshot(read, source, expected_state_version=1)
    workspace = owner.request(
        repository_id="repo", base_revision=revision, kind=WorkspaceKind.WORKTREE
    )
    owner.allocate(workspace.workspace_id, expected_state_version=0)
    return owner, source, binding, workspace


_CHILD = r"""
import os, sys
from pathlib import Path
from oh_goon.integrations.source_snapshot import SourceSnapshotBinding, source_snapshot_identity
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.workspaces import RepositoryWorkspaceAuthority
import oh_goon.runtime.workspaces as module

root, source_path, read_path, workspace_id, cut = sys.argv[1:]
owner = RepositoryWorkspaceAuthority(LocalDatabase(Path(root) / 'state' / 'oh-goon.db', journal_mode='DELETE'))
workspace = owner.reference(workspace_id)
identity_value = source_snapshot_identity(Path(read_path))
binding = SourceSnapshotBinding(snapshot_path=Path(read_path), identity=identity_value)
if cut == 'before_commit':
    owner._write_state_with_checkpoint = lambda *a, **kw: os._exit(91)
elif cut == 'after_commit':
    owner._clear_worktree_marker = lambda *a, **kw: os._exit(92)
elif cut == 'partial_git':
    module.shutil.copytree = lambda *a, **kw: os._exit(93)
owner.materialize_worktree(workspace, Path(source_path), binding, expected_state_version=1)
"""


def _child(root: Path, source: Path, read: Path, workspace_id: str, cut: str) -> int:
    result = subprocess.run(
        [sys.executable, "-I", "-c", _CHILD, str(root), str(source), str(read), workspace_id, cut],
        env=dict(os.environ),
        text=True,
        capture_output=True,
        timeout=25,
        check=False,
    )
    assert not result.stderr, result.stderr
    return result.returncode


@pytest.mark.skipif(os.name != "posix", reason="native Git and POSIX child-exit test")
@pytest.mark.parametrize(
    "cut,exit_code,original_state",
    [
        ("before_commit", 91, WorkspaceLifecycleState.ALLOCATED),
        ("after_commit", 92, WorkspaceLifecycleState.READY),
    ],
)
def test_real_git_crash_reconciles_against_native_registration(
    tmp_path: Path, cut: str, exit_code: int, original_state: WorkspaceLifecycleState
) -> None:
    owner, source, binding, workspace = _setup(tmp_path)
    assert _child(tmp_path, source, binding.snapshot_path, workspace.workspace_id, cut) == exit_code
    marker = owner._worktree_marker_for_id(workspace.workspace_id)
    assert marker.is_file()
    assert owner.state(workspace.workspace_id).lifecycle_state is original_state
    assert str(owner.physical_path(workspace)) in _git(
        "worktree", "list", "--porcelain", cwd=source
    )
    restarted = RepositoryWorkspaceAuthority(
        LocalDatabase(tmp_path / "state" / "oh-goon.db", journal_mode="DELETE")
    )
    recovered = restarted.reconcile_worktree(workspace)
    assert recovered.lifecycle_state is WorkspaceLifecycleState.READY
    assert not marker.exists()
    assert (restarted.physical_path(workspace) / "app.py").read_text() == "VERSION = 1\n"
    assert restarted.current_candidate_checkpoint(workspace, reprove=False)
    with pytest.raises(WorkspaceStateStale, match="native deregistration"):
        restarted.release(workspace.workspace_id, expected_state_version=recovered.state_version)


@pytest.mark.skipif(os.name != "posix", reason="native Git and POSIX child-exit test")
def test_partial_native_registration_is_preserved_not_falsely_completed(tmp_path: Path) -> None:
    owner, source, binding, workspace = _setup(tmp_path)
    assert (
        _child(tmp_path, source, binding.snapshot_path, workspace.workspace_id, "partial_git") == 93
    )
    marker = owner._worktree_marker_for_id(workspace.workspace_id)
    assert marker.is_file()
    assert owner.state(workspace.workspace_id).lifecycle_state is WorkspaceLifecycleState.ALLOCATED
    with pytest.raises(WorkspaceStateStale, match="incomplete or dirty|content differs"):
        owner.reconcile_worktree(workspace)
    assert marker.exists()
    assert owner.state(workspace.workspace_id).lifecycle_state is WorkspaceLifecycleState.ALLOCATED
    assert str(owner.physical_path(workspace)) in _git(
        "worktree", "list", "--porcelain", cwd=source
    )


def test_tampered_receipt_does_not_authorize_ready(tmp_path: Path) -> None:
    owner, source, binding, workspace = _setup(tmp_path)
    assert (
        _child(tmp_path, source, binding.snapshot_path, workspace.workspace_id, "before_commit")
        == 91
    )
    marker = owner._worktree_marker_for_id(workspace.workspace_id)
    original = marker.read_bytes()
    marker.write_text('{"owner":"forged"}')
    with pytest.raises(WorkspaceStateStale, match="identity changed"):
        owner.reconcile_worktree(workspace)
    assert owner.state(workspace.workspace_id).lifecycle_state is WorkspaceLifecycleState.ALLOCATED
    assert owner.physical_path(workspace).exists()
    marker.write_bytes(original)
    assert owner.reconcile_worktree(workspace).lifecycle_state is WorkspaceLifecycleState.READY


def test_missing_git_marker_cannot_bypass_durable_registration_release(tmp_path: Path) -> None:
    owner, source, binding, workspace = _setup(tmp_path)
    owner.materialize_worktree(workspace, source, binding, expected_state_version=1)
    gitmarker = owner.physical_path(workspace) / ".git"
    gitmarker.unlink()
    with pytest.raises(WorkspaceStateStale, match="native deregistration"):
        owner.release(workspace.workspace_id, expected_state_version=2)
    assert owner.state(workspace.workspace_id).lifecycle_state is WorkspaceLifecycleState.READY


@pytest.mark.parametrize("registered", [False, True], ids=["absent", "registered"])
def test_failed_native_add_reinstates_container_only_after_absence_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registered: bool
) -> None:
    from oh_goon.engine.command import CommandResult, run_command
    from oh_goon.engine.git import GitService

    owner, source, binding, workspace = _setup(tmp_path)
    destination = owner.physical_path(workspace)
    global_config = tmp_path / "gitconfig"
    global_config.write_text('[filter "example"]\nclean = cat\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))

    def fail_add(*args: str, **kwargs: Any) -> CommandResult:
        if "worktree" in args and "add" in args:
            if registered:
                # Git may have completed the effect before a failure is reported.
                assert run_command(*args, **kwargs).returncode == 0
            return CommandResult(returncode=1, stdout="", stderr="registration failed")
        return run_command(*args, **kwargs)

    with pytest.raises(
        WorkspaceStateStale, match="Cannot register candidate Git worktree: registration failed"
    ):
        owner.materialize_worktree(
            workspace,
            source,
            binding,
            expected_state_version=1,
            git=GitService(command_runner=fail_add),
        )
    assert owner.state(workspace.workspace_id).lifecycle_state is WorkspaceLifecycleState.ALLOCATED
    assert (str(destination) in _git("worktree", "list", "--porcelain", cwd=source)) is registered
    assert owner._worktree_marker_for_id(workspace.workspace_id).exists() is registered
    if registered:
        assert (destination / ".git").is_file()
    else:
        assert list(destination.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX receipt lock")
def test_live_git_effect_cannot_be_reconciled_concurrently(tmp_path: Path) -> None:
    owner, source, binding, workspace = _setup(tmp_path)
    state = owner.state(workspace.workspace_id)
    descriptor = owner._prepare_worktree_marker(workspace, state, source, binding.identity)
    try:
        with pytest.raises(WorkspaceStateStale, match="still in flight"):
            owner.reconcile_worktree(workspace)
        assert owner._worktree_marker_for_id(workspace.workspace_id).exists()
        assert (
            owner.state(workspace.workspace_id).lifecycle_state is WorkspaceLifecycleState.ALLOCATED
        )
    finally:
        os.close(descriptor)
    # The real registration never occurred; only the exact absent Git effect
    # can be restored to the original empty ALLOCATED directory.
    assert owner.reconcile_worktree(workspace).lifecycle_state is WorkspaceLifecycleState.ALLOCATED
    assert not owner._worktree_marker_for_id(workspace.workspace_id).exists()
    assert list(owner.physical_path(workspace).iterdir()) == []
