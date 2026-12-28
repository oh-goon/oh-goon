"""Source acquisition and Fleet reservation through the original Agent owners.

The resolver captures the authorized trees once and returns the passive core
source contract. The original Fleet transaction consumes that exact delivery;
neither source capture nor its journal bridge launches an Agent Step.

Blindness guarantees for this owner — what the names-only workspace scan
proves and what it does not (Git HEAD, history, objects and refs) — are
recorded in ``docs/development/BLIND_VERIFICATION_THREAT_MODEL.md``.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable, cast

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models import agent_source
from oh_goon.core.models.agent_providers import AgentConnection
from oh_goon.core.models.fleet_plan import AgentStepRequestedEffects
from oh_goon.core.models.fleet_plan_composition import (
    PlanInputDefinition,
    PlanInputType,
    PlanInputValue,
    validate_domain_input_value,
)
from oh_goon.core.product_identity import stable_id
from oh_goon.core.source_tree_policy import (
    is_grader_private_source_path,
    is_live_dotenv_state,
    is_transient_source_path,
)
from oh_goon.engine.errors import OperationCancelledError
from oh_goon.integrations.agent_provider_client import require_provider_key_file_separation

if TYPE_CHECKING:
    from oh_goon.core.enforcer_lace_trust import ReceiptAuthenticator
    from oh_goon.runtime.enforcer_lace_journal import CausalRunJournal
    from oh_goon.runtime.enforcer_lace_signer_trust_epoch import SignerTrustGrant

_NATIVE_PROJECT_DIRECTORY_NAMES = frozenset({".codex", ".opencode"})


def capture_agent_sources(
    definitions: tuple[PlanInputDefinition, ...],
    values: dict[str, PlanInputValue],
    *,
    repository_root: Path,
    skill_root: Path,
    allowed_acceptance: tuple[str, ...],
    plan_source_sha256: str,
    plan_graph_identity: str,
    skill_aliases: Mapping[str, str] | None = None,
    previous_source: agent_source.FrozenAgentSourceCapture | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    tree_cache: dict[tuple[str, str], agent_source.FrozenSourceTree] | None = None,
    expected_repository: Path | None = None,
    private_native_roots: tuple[Path, ...] = (),
    provider_connection: AgentConnection | None = None,
    blind_scan_cache: dict[str, tuple[int, int, int, int]] | None = None,
    blind: bool = False,
) -> agent_source.FrozenAgentSourceCapture:
    """Capture bytes ONCE via the existing AG-01 reader, without effects.

    Not exposed as a CLI writer or agent runner. A future Step must carry these
    bytes through original admission and must not re-open source paths.
    """
    if cancel_requested is not None and cancel_requested():
        raise OperationCancelledError("Agent source capture cancelled")
    if previous_source is not None:
        if private_native_roots:
            for tree in (previous_source.repository, previous_source.skill):
                for member in tree.members:
                    _require_native_project_source_privacy(PurePosixPath(member.path))
        previous_source.verify()
        if agent_source_references(definitions, values) != (
            previous_source.repository_reference,
            previous_source.authored_skill_reference,
            previous_source.acceptance_profile,
        ):
            raise FleetPlanInvalid("Agent repair source selection differs from previous capture")
    captured: dict[str, agent_source.FrozenSourceTree] = {}
    preview = explain_agent_sources(
        definitions,
        values,
        repository_root=repository_root,
        skill_root=skill_root,
        allowed_acceptance=allowed_acceptance,
        plan_source_sha256=plan_source_sha256,
        skill_aliases=skill_aliases,
        _captured=captured,
        cancel_requested=cancel_requested,
        tree_cache=tree_cache,
        expected_repository=expected_repository,
        private_native_roots=private_native_roots,
        provider_connection=provider_connection,
        blind_scan_cache=blind_scan_cache,
        blind=blind,
    )
    frozen = agent_source.FrozenAgentSourceCapture(
        plan_source_sha256=plan_source_sha256,
        plan_graph_identity=plan_graph_identity,
        acceptance_profile=str(cast(dict[str, object], preview["acceptance"])["profile"]),
        repository_reference=str(cast(dict[str, object], preview["repository"])["reference"]),
        resolved_skill_reference=str(cast(dict[str, object], preview["skill"])["reference"]),
        authored_skill_reference=str(preview["authored_skill_reference"]),
        repository=captured["repository"],
        skill=captured["skill"],
    )
    frozen.verify()
    if previous_source is not None and (
        frozen.resolved_skill_reference != previous_source.resolved_skill_reference
        or frozen.skill != previous_source.skill
    ):
        raise FleetPlanInvalid(
            "Agent repair changed the selected Skill; new authorization required"
        )
    if cancel_requested is not None and cancel_requested():
        raise OperationCancelledError("Agent source capture cancelled")
    return frozen


def agent_source_references(
    definitions: tuple[PlanInputDefinition, ...],
    values: dict[str, PlanInputValue],
) -> tuple[str, str, str]:
    """Select the original bound source roles without reacquiring any source bytes."""
    declared: dict[PlanInputType, str] = {}
    for definition in definitions:
        if definition.input_type not in {
            PlanInputType.REPOSITORY_REFERENCE,
            PlanInputType.SKILL_REFERENCE,
            PlanInputType.ACCEPTANCE_PROFILE,
        }:
            continue
        if definition.input_type in declared:
            raise FleetPlanInvalid(f"AG-01 has duplicate {definition.input_type.value} inputs")
        value = values.get(definition.name)
        if not isinstance(value, str) or not value:
            raise FleetPlanInvalid(f"AG-01 requires {definition.input_type.value}")
        declared[definition.input_type] = value
    if set(declared) != {
        PlanInputType.REPOSITORY_REFERENCE,
        PlanInputType.SKILL_REFERENCE,
        PlanInputType.ACCEPTANCE_PROFILE,
    }:
        raise FleetPlanInvalid(
            "AG-01 requires repository_reference, skill_reference and acceptance_profile"
        )

    return (
        declared[PlanInputType.REPOSITORY_REFERENCE],
        declared[PlanInputType.SKILL_REFERENCE],
        declared[PlanInputType.ACCEPTANCE_PROFILE],
    )


def explain_agent_sources(
    definitions: tuple[PlanInputDefinition, ...],
    values: dict[str, PlanInputValue],
    *,
    repository_root: Path,
    skill_root: Path,
    allowed_acceptance: tuple[str, ...],
    plan_source_sha256: str,
    skill_aliases: Mapping[str, str] | None = None,
    _captured: dict[str, agent_source.FrozenSourceTree] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    tree_cache: dict[tuple[str, str], agent_source.FrozenSourceTree] | None = None,
    expected_repository: Path | None = None,
    private_native_roots: tuple[Path, ...] = (),
    provider_connection: AgentConnection | None = None,
    blind_scan_cache: dict[str, tuple[int, int, int, int]] | None = None,
    blind: bool = False,
) -> dict[str, object]:
    """Project immutable read-only identities without admitting or executing work."""
    repo_ref, authored_skill_ref, accepted = agent_source_references(definitions, values)
    if (
        not allowed_acceptance
        or accepted not in allowed_acceptance
        or len(set(allowed_acceptance)) != len(allowed_acceptance)
    ):
        raise FleetPlanInvalid("AG-01 acceptance profile is not explicitly authorized")
    skill_ref = authored_skill_ref
    prepared = None
    if not skill_ref.startswith("local:"):
        if skill_aliases is None or skill_ref not in skill_aliases:
            raise FleetPlanInvalid("AG-01 skill alias has no explicit frozen expansion")
        from oh_goon.services.agent_skill_registry import FrozenSkillRegistry

        if isinstance(skill_aliases, FrozenSkillRegistry):
            prepared = skill_aliases.prepared.get(skill_ref)
        skill_ref = "local:" + prepared.path if prepared else skill_aliases[skill_ref]
        try:
            validate_domain_input_value(
                PlanInputDefinition(name="skill", input_type=PlanInputType.SKILL_REFERENCE),
                skill_ref,
                label="alias expansion",
            )
        except ValueError as exc:
            raise FleetPlanInvalid(
                "AG-01 skill alias expands to an invalid source reference"
            ) from exc
        if not skill_ref.startswith("local:"):
            raise FleetPlanInvalid("AG-01 chained aliases are not allowed")
    if not repo_ref.startswith("local:"):
        raise FleetPlanInvalid(
            "AG-01 repository acquisition requires an explicitly authorized local root"
        )
    if not skill_ref.startswith("local:"):
        raise FleetPlanInvalid("AG-01 skill must use a bounded, immutable source reference")

    selections = (
        (repository_root, repo_ref),
        (prepared.root if prepared else skill_root, skill_ref),
    )
    for root, reference in selections:
        _require_public_agent_source_selection(root, reference)

    source_roots = tuple(root / reference.removeprefix("local:") for root, reference in selections)
    require_provider_key_file_separation(provider_connection, source_roots)
    if private_native_roots:
        # Reject both source selections before the first fd-anchored byte read.
        # Native homes are explicit directory scopes; no store files are opened.
        _require_private_native_source_separation(private_native_roots, source_roots)

    repository = _snapshot_authorized_tree(
        repository_root,
        repo_ref,
        label="repository",
        max_bytes=agent_source.MAX_REPOSITORY_BYTES,
        captured=_captured,
        cancel_requested=cancel_requested,
        tree_cache=tree_cache,
        expected_directory=expected_repository,
        private_native_roots=private_native_roots,
        blind_scan_cache=blind_scan_cache,
        blind=blind,
    )
    skill = _snapshot_authorized_tree(
        prepared.root if prepared else skill_root,
        skill_ref,
        label="skill",
        max_bytes=agent_source.MAX_SKILL_BYTES,
        captured=_captured,
        cancel_requested=cancel_requested,
        tree_cache=tree_cache,
        private_native_roots=private_native_roots,
    )
    if prepared is not None:
        skill["reference"] = prepared.reference
        skill["source_origin"] = "LOCKED_GIT_SOURCE"
    if "SKILL.md" not in {item["path"] for item in skill["members"]}:
        raise FleetPlanInvalid("AG-01 skill package must include a regular SKILL.md at its root")
    return {
        "schema": "oh-goon.agent-authoring-source-preview/v1",
        "authority": "READ_ONLY_PREWORK_NOT_ADMITTED",
        "plan_source_sha256": plan_source_sha256,
        "repository": repository,
        "skill": skill,
        "authored_skill_reference": authored_skill_ref,
        "acceptance": {"profile": accepted, "authorization": "EXPLICIT_CALLER_ALLOWLIST"},
        "capability_authority": "NONE",
        "runtime_provider": "UNRESOLVED_AG02",
        "egress_recipients": [],
        "original_enforcer_admission": "NOT_ATTEMPTED",
        "native_containment": "NOT_QUALIFIED",
        "transported_immutable_snapshot": False,
    }


def _require_private_native_source_separation(
    private_native_roots: tuple[Path, ...], source_directories: tuple[Path, ...]
) -> None:
    from oh_goon.core.models.agent_providers import AgentProviderError
    from oh_goon.integrations.agent_native_execution import (
        require_codex_authentication_home_separation,
    )

    try:
        for native_root in private_native_roots:
            require_codex_authentication_home_separation(native_root, source_directories)
    except AgentProviderError:
        raise FleetPlanInvalid(
            "Agent source scope overlaps native authentication/configuration state"
        ) from None


def _require_native_project_source_privacy(relative: PurePosixPath) -> None:
    if any(part.casefold() in _NATIVE_PROJECT_DIRECTORY_NAMES for part in relative.parts) or (
        relative.name.casefold() in {"opencode.json", "opencode.jsonc"}
    ):
        raise FleetPlanInvalid("Agent source includes native authentication/configuration state")


def _require_no_live_dotenv_source_path(path: Path) -> None:
    relative = path.relative_to(path.anchor) if path.is_absolute() else path
    if is_live_dotenv_state(relative):
        raise FleetPlanInvalid("Agent source includes live dotenv state")


def require_native_agent_source_path_privacy(root: Path, relative: Path, directory: bool) -> None:
    """Apply existing Agent privacy before an inspection snapshot opens member bytes.

    Empty reserved native directories remain permitted. A descendant entry is
    rejected before copying. Native names are scoped to the selected tree, so
    an unrelated host ancestor such as Codex's worktree storage is not source.
    """
    if is_grader_private_source_path(root / relative):
        raise FleetPlanInvalid("Native Agent workspace contains grader-only material")
    _require_no_live_dotenv_source_path(
        Path(os.path.abspath(root)) if not relative.parts else relative
    )
    selected = PurePosixPath(relative.as_posix())
    if root.name.casefold() in _NATIVE_PROJECT_DIRECTORY_NAMES:
        selected = PurePosixPath(root.name) / selected
    if directory and selected.name.casefold() in _NATIVE_PROJECT_DIRECTORY_NAMES:
        _require_native_project_source_privacy(selected.parent)
    else:
        _require_native_project_source_privacy(selected)


def _require_public_agent_source_selection(root: Path, reference: str) -> None:
    selected = root / reference.removeprefix("local:")
    resolved = selected.resolve()
    if any(is_grader_private_source_path(path) for path in (root, reference, selected, resolved)):
        raise FleetPlanInvalid("Agent source selects grader-only material")
    _require_no_live_dotenv_source_path(Path(os.path.abspath(selected)))
    _require_no_live_dotenv_source_path(resolved)


def _require_blind_native_workspace(
    workspace: Path, *, cancel_requested: Callable[[], bool] | None = None
) -> None:
    """Prove a native workspace is blind without capturing its bytes.

    Used only when the evidence scope is a strict subdirectory of the
    native workspace. The walk is fd-anchored, names-only and bounded;
    it rejects grader-only and live dotenv paths anywhere in the
    workspace and fails closed when the walk itself exceeds budget.
    ``.git`` metadata is not workspace source, matching capture.
    """
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        raise FleetPlanInvalid("AG-02 native workspace requires fd-anchored inspection")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    visited = 0
    directory_count = 0

    def read_dir(dir_fd: int, subpath: Path, depth: int) -> None:
        nonlocal visited, directory_count
        if cancel_requested is not None and cancel_requested():
            raise OperationCancelledError("Agent source capture cancelled")
        directory_count += 1
        if directory_count > agent_source.MAX_SOURCE_ENTRIES or depth > 64:
            raise FleetPlanInvalid("Native Agent workspace exceeds blind-scan budget")
        with os.scandir(dir_fd) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            visited += 1
            if visited > 4 * agent_source.MAX_SOURCE_ENTRIES:
                raise FleetPlanInvalid("Native Agent workspace exceeds blind-scan budget")
            rel = subpath / entry.name
            if is_grader_private_source_path(rel) or is_live_dotenv_state(rel):
                raise FleetPlanInvalid(
                    "Native Agent workspace contains grader-only material; select a blind checkout"
                )
            # DirEntry type checks use the cached d_type when available;
            # a stat is only needed for entries whose type is unknown.
            if entry.is_dir(follow_symlinks=False):
                if entry.name in {".git", ".venv"}:
                    # VCS metadata and generated virtualenvs are not
                    # workspace source, matching capture's exclusions.
                    continue
                next_fd = os.open(entry.name, dir_flags, dir_fd=dir_fd)
                try:
                    read_dir(next_fd, rel, depth + 1)
                finally:
                    os.close(next_fd)
            elif not entry.is_file(follow_symlinks=False):
                raise FleetPlanInvalid(
                    f"Native Agent workspace contains non-regular source: {rel.as_posix()}"
                )

    root_fd = os.open(workspace, dir_flags)
    try:
        read_dir(root_fd, Path("."), 0)
    finally:
        os.close(root_fd)


def _snapshot_authorized_tree(
    root: Path,
    reference: str,
    *,
    label: str,
    max_bytes: int,
    captured: dict[str, agent_source.FrozenSourceTree] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    tree_cache: dict[tuple[str, str], agent_source.FrozenSourceTree] | None = None,
    expected_directory: Path | None = None,
    private_native_roots: tuple[Path, ...] = (),
    blind_scan_cache: dict[str, tuple[int, int, int, int]] | None = None,
    blind: bool = False,
) -> dict[str, Any]:
    """Read exactly once from an fd-anchored authorized tree.

    Every child open is relative to its already verified parent directory fd.
    Pathname re-resolution or symlink swaps cannot redirect reads outside the
    chosen authorized root. Descriptor identities are checked across traversal.
    """
    if cancel_requested is not None and cancel_requested():
        raise OperationCancelledError("Agent source capture cancelled")
    _require_public_agent_source_selection(root, reference)
    workspace: Path | None = None
    if expected_directory is not None:
        # The evidence scope may be the native workspace itself or one
        # contained subdirectory of it. A scope outside the workspace is
        # never captured: native execution still runs in the workspace,
        # so evidence must be drawn from inside it.
        selected = (root / reference.removeprefix("local:")).resolve(strict=True)
        workspace = expected_directory.resolve(strict=True)
        if selected != workspace and not selected.is_relative_to(workspace):
            raise FleetPlanInvalid(
                "Captured Agent repository differs from the explicit native workspace"
            )
    if private_native_roots:
        _require_private_native_source_separation(
            private_native_roots, (root / reference.removeprefix("local:"),)
        )
    # A public evidence capture may omit grader material; it cannot prove that
    # the native tool's original working directory contains no such material.
    # Keep that stronger initial inspection in its own operation-local scope.
    cache_scope = str(root) + "\0" + reference
    if expected_directory is not None:
        cache_scope += "\0native-workspace:" + str(expected_directory)
    cache_key = (label, cache_scope)
    if tree_cache is not None and cache_key in tree_cache:
        frozen = tree_cache[cache_key]
        frozen.verify()
        if private_native_roots:
            for member in frozen.members:
                _require_native_project_source_privacy(PurePosixPath(member.path))
        if captured is not None:
            captured[label] = frozen
        return {
            "reference": reference,
            "content_identity": frozen.content_identity,
            "members": [
                {"path": item.path, "sha256": item.sha256, "bytes": len(item.data)}
                for item in frozen.members
            ],
        }
    relative = PurePosixPath(reference.removeprefix("local:"))
    if not relative.parts or any(
        part in {"", ".", ".."} or part.startswith(".") for part in relative.parts
    ):
        raise FleetPlanInvalid(f"AG-01 {label} path contains a forbidden component")
    if (
        workspace is not None
        and (root / reference.removeprefix("local:")).resolve(strict=True) != workspace
    ):
        # Scoped evidence does not weaken the blind-workspace guarantee:
        # the capture below proves the selected scope only, so prove the
        # rest of the native workspace separately, by name, before any
        # member bytes are read. One scan per workspace root identity
        # per capture session: a changed root re-scans.
        root_stat = os.stat(workspace)
        root_identity = (
            root_stat.st_dev,
            root_stat.st_ino,
            root_stat.st_mtime_ns,
            root_stat.st_ctime_ns,
        )
        if blind_scan_cache is None or blind_scan_cache.get(str(workspace)) != root_identity:
            _require_blind_native_workspace(workspace, cancel_requested=cancel_requested)
            if blind_scan_cache is not None:
                blind_scan_cache[str(workspace)] = root_identity
    if root.is_symlink() or not root.is_dir():
        raise FleetPlanInvalid(f"AG-01 {label} authorized root must be a regular directory")

    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        raise FleetPlanInvalid(f"AG-02 {label} requires native fd-anchored source acquisition")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    opened_dirs: list[int] = []
    opened_states: list[os.stat_result] = []
    members: list[dict[str, object]] = []
    frozen_members: list[agent_source.FrozenSourceMember] = []
    total = 0
    directory_count = 0

    def identity(item: os.stat_result) -> tuple[int, ...]:
        return (
            item.st_dev,
            item.st_ino,
            item.st_mode,
            item.st_size,
            item.st_mtime_ns,
            item.st_ctime_ns,
        )

    def read_dir(dir_fd: int, subpath: Path, depth: int, root_device: int) -> None:
        nonlocal total, directory_count
        if cancel_requested is not None and cancel_requested():
            raise OperationCancelledError("Agent source capture cancelled")
        directory_count += 1
        if directory_count > agent_source.MAX_SOURCE_ENTRIES or depth > 64:
            raise FleetPlanInvalid(f"AG-01 {label} closure exceeds directory budget")
        before_dir = os.fstat(dir_fd)
        if before_dir.st_dev != root_device:
            raise FleetPlanInvalid(f"AG-01 {label} crosses a foreign filesystem")
        with os.scandir(dir_fd) as iterator:
            if private_native_roots and any(
                part.casefold() in _NATIVE_PROJECT_DIRECTORY_NAMES for part in subpath.parts
            ):
                # Native sandbox setup may retain an empty reserved directory.
                # Empty directories have no source members. Any entry is private
                # state and rejects this capture before its stat or content open.
                if next(iterator, None) is not None:
                    raise FleetPlanInvalid(
                        "Agent source includes native authentication/configuration state"
                    )
                entries = []
            else:
                entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            if cancel_requested is not None and cancel_requested():
                raise OperationCancelledError("Agent source capture cancelled")
            rel = subpath / entry.name
            _require_no_live_dotenv_source_path(rel)
            if is_grader_private_source_path(rel):
                if label == "repository" and expected_directory is not None and not blind:
                    raise FleetPlanInvalid(
                        "Native Agent workspace contains grader-only material; "
                        "select a blind checkout"
                    )
                # Blind mode: grader-private paths are excluded from the
                # capture (and therefore from any blind snapshot built
                # from it); never read or disclose them.
                continue
            if (
                rel in ignored
                or ".git" in rel.parts
                or (label == "repository" and is_transient_source_path(rel))
            ):
                continue
            before = os.stat(entry.name, dir_fd=dir_fd, follow_symlinks=False)
            if private_native_roots and not (
                entry.name.casefold() in _NATIVE_PROJECT_DIRECTORY_NAMES
                and stat.S_ISDIR(before.st_mode)
            ):
                _require_native_project_source_privacy(PurePosixPath(rel))
            if stat.S_ISDIR(before.st_mode):
                next_fd = os.open(entry.name, dir_flags, dir_fd=dir_fd)
                try:
                    if identity(os.fstat(next_fd)) != identity(before):
                        raise FleetPlanInvalid(f"AG-01 {label} directory changed: {rel.as_posix()}")
                    read_dir(next_fd, rel, depth + 1, root_device)
                    after = os.stat(entry.name, dir_fd=dir_fd, follow_symlinks=False)
                    if identity(after) != identity(before):
                        raise FleetPlanInvalid(f"AG-01 {label} directory changed: {rel.as_posix()}")
                finally:
                    os.close(next_fd)
                continue
            if len(members) >= agent_source.MAX_SOURCE_ENTRIES:
                raise FleetPlanInvalid(f"AG-01 {label} closure exceeds entry budget")
            if before.st_nlink != 1:
                raise FleetPlanInvalid(f"AG-01 {label} contains hardlink: {rel.as_posix()}")
            if not stat.S_ISREG(before.st_mode):
                raise FleetPlanInvalid(
                    f"AG-01 {label} contains non-regular source: {rel.as_posix()}"
                )
            if before.st_dev != root_device:
                raise FleetPlanInvalid(
                    f"AG-01 {label} contains foreign filesystem file: {rel.as_posix()}"
                )
            if (
                before.st_size > agent_source.MAX_SOURCE_FILE_BYTES
                or total + before.st_size > max_bytes
            ):
                raise FleetPlanInvalid(f"AG-01 {label} exceeds source byte budget")
            fd = os.open(entry.name, file_flags, dir_fd=dir_fd)
            try:
                if identity(os.fstat(fd)) != identity(before):
                    raise FleetPlanInvalid(
                        f"AG-01 {label} source changed before read: {rel.as_posix()}"
                    )
                digest = hashlib.sha256()
                chunks: list[bytes] | None = [] if captured is not None else None
                count = 0
                while chunk := os.read(
                    fd, min(1024 * 1024, agent_source.MAX_SOURCE_FILE_BYTES + 1 - count)
                ):
                    if cancel_requested is not None and cancel_requested():
                        raise OperationCancelledError("Agent source capture cancelled")
                    count += len(chunk)
                    if count > agent_source.MAX_SOURCE_FILE_BYTES or total + count > max_bytes:
                        raise FleetPlanInvalid(f"AG-01 {label} source grew beyond budget")
                    digest.update(chunk)
                    if chunks is not None:
                        chunks.append(chunk)
                after_fd = os.fstat(fd)
            finally:
                os.close(fd)
            after_path = os.stat(entry.name, dir_fd=dir_fd, follow_symlinks=False)
            if (
                identity(before) != identity(after_fd)
                or identity(after_fd) != identity(after_path)
                or count != before.st_size
            ):
                raise FleetPlanInvalid(
                    f"AG-01 {label} source changed during inspection: {rel.as_posix()}"
                )
            total += count
            members.append({"path": rel.as_posix(), "sha256": digest.hexdigest(), "bytes": count})
            if chunks is not None:
                frozen_members.append(
                    agent_source.FrozenSourceMember(
                        path=rel.as_posix(),
                        sha256=digest.hexdigest(),
                        data=b"".join(chunks),
                    )
                )
        if identity(before_dir) != identity(os.fstat(dir_fd)):
            raise FleetPlanInvalid(f"AG-01 {label} directory changed during inspection")

    try:
        root_before = root.lstat()
        root_fd = os.open(root, dir_flags)
        opened_dirs.append(root_fd)
        opened_states.append(root_before)
        if identity(root_before) != identity(os.fstat(root_fd)):
            raise FleetPlanInvalid(f"AG-01 {label} authorized root changed")
        current = root_fd
        for part in relative.parts:
            next_before = os.stat(part, dir_fd=current, follow_symlinks=False)
            next_fd = os.open(part, dir_flags, dir_fd=current)
            opened_dirs.append(next_fd)
            opened_states.append(next_before)
            if identity(next_before) != identity(os.fstat(next_fd)):
                raise FleetPlanInvalid(f"AG-01 {label} selection changed")
            current = next_fd
        ignored: frozenset[Path] = frozenset()
        if label == "repository":
            from oh_goon.services.fleet_plan_candidate import workspace_control_git

            scope = root / relative
            git_root = workspace or scope
            if (git_root / ".git").exists():
                ignored = workspace_control_git().ignored_source_paths(scope, cancel_requested)
        read_dir(current, Path("."), 0, root_before.st_dev)
        for index, fd in enumerate(opened_dirs):
            ancestor_now = (
                root.lstat()
                if index == 0
                else os.stat(
                    relative.parts[index - 1], dir_fd=opened_dirs[index - 1], follow_symlinks=False
                )
            )
            if identity(os.fstat(fd)) != identity(opened_states[index]) or identity(
                ancestor_now
            ) != identity(opened_states[index]):
                raise FleetPlanInvalid(f"AG-01 {label} source ancestry changed")
        # The original path still names the opened root, not a replacement.
        if identity(root.lstat()) != identity(os.fstat(root_fd)):
            raise FleetPlanInvalid(f"AG-01 {label} authorized root changed")
    except (OSError, NotADirectoryError) as exc:
        raise FleetPlanInvalid(f"AG-01 {label} invalid or changed source directory") from exc
    finally:
        for fd in reversed(opened_dirs):
            os.close(fd)

    members.sort(key=lambda member: str(member["path"]))
    if not members:
        raise FleetPlanInvalid(f"AG-01 {label} source closure is empty")
    content_id = stable_id("agent-source-closure-v1", {"members": members})
    if captured is not None:
        frozen = agent_source.FrozenSourceTree(
            kind=label,
            content_identity=content_id,
            members=tuple(sorted(frozen_members, key=lambda item: item.path)),
        )
        frozen.verify()
        captured[label] = frozen
        if tree_cache is not None:
            tree_cache[cache_key] = frozen
    return {
        "reference": reference,
        "content_identity": content_id,
        "members": members,
        "entry_count": len(members),
        "byte_count": total,
        "source_origin": "AUTHORIZED_LOCAL_ROOT",
        "snapshot_custody": "READ_ONCE_PREVIEW_ONLY",
    }


def reserve_verified_agent_source_in(
    journal: "CausalRunJournal",
    run_id: str,
    *,
    epoch: int,
    lease_identity: str,
    auth: "ReceiptAuthenticator",
    signer_grant: "SignerTrustGrant",
    step_id: str,
    attempt_identity: str,
    executor_generation: int,
    packet: bytes,
    expected_handoff_identity: str,
    after_reservation: Callable[[agent_source.FrozenAgentStepHandoff, int], None] | None = None,
) -> int:
    """Single AG-02B2A canonical decoder -> original Fleet journal write cut.

    This non-executable bridge owns no transaction, signer, scheduler or new
    journal. It must be called by the original signed admitted Fleet owner.
    Neither this prework method nor its receipt can launch an Agent Step.
    """
    from oh_goon.runtime.enforcer_lace_journal import CausalJournalError, CausalRunJournal

    if type(journal) is not CausalRunJournal or not journal.connection.in_transaction:
        raise CausalJournalError("original Fleet journal write transaction required")
    handoff = agent_source.FrozenAgentStepHandoff.decode_prework_delivery(
        packet,
        expected_handoff_identity=expected_handoff_identity,
    )
    if handoff.step_id != step_id:
        raise CausalJournalError("agent delivery Step differs from admitted Step")
    reservation_seq = journal.reserve_agent_source_prework_in(
        run_id,
        epoch=epoch,
        lease_identity=lease_identity,
        auth=auth,
        signer_grant=signer_grant,
        step_id=step_id,
        attempt_identity=attempt_identity,
        executor_generation=executor_generation,
        packet=packet,
        expected_handoff_identity=expected_handoff_identity,
        # SKILL-3C: only the original, fully verified AG-02 source is allowed
        # to supply an effect demand to the original Enforcer journal cut.
        # This is NOT a grant, even when the Run envelope agrees with it.
        requested_effects=(
            handoff.requested_effects.model_dump(mode="json")
            if handoff.requested_effects != AgentStepRequestedEffects()
            else None
        ),
    )
    if after_reservation is not None:
        after_reservation(handoff, reservation_seq)
    return reservation_seq
