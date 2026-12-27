"""Sanitized blind snapshot preparation from a frozen Agent source capture.

M06 owner for the workspace-safety-blind-verification campaign. Preparation
materializes *only* the bytes of an already-verified
:class:`~oh_goon.core.models.agent_source.FrozenAgentSourceCapture`
repository tree into a fresh directory. It never re-opens the original
checkout, never runs Git, and never creates ``.git`` metadata, symlinks,
live dotenv state, transient material, or grader-private paths. A manifest
inside the prepared target binds the snapshot digest to the candidate
identity (the captured repository ``content_identity``) and to the full
capture identity, so a prepared target remains attributable to the
candidate it was prepared from.

Preparation is a filesystem materialization, not a sandbox and not an
admission: it grants no execution authority. The caller must expose only
the prepared target to a blind agent. Every binding or safety failure is
fail-closed: no destination is published when preparation cannot prove
that the snapshot is blind and candidate-bound.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models import agent_source
from oh_goon.core.product_identity import stable_id
from oh_goon.core.source_tree_policy import (
    is_grader_private_source_path,
    is_live_dotenv_state,
    is_transient_source_path,
)

MANIFEST_NAME = ".oh-goon-blind-snapshot.json"
MANIFEST_SCHEMA = "oh-goon.blind-snapshot/v1"
_SNAPSHOT_ID_PREFIX = "blind-snapshot-v1"
_MANIFEST_KEYS = {
    "schema",
    "authority",
    "candidate_identity",
    "capture_identity",
    "repository_content_identity",
    "repository_reference",
    "snapshot_digest",
    "members",
}


@dataclass(frozen=True, slots=True)
class BlindSnapshotMember:
    path: str
    sha256: str
    bytes: int


@dataclass(frozen=True, slots=True)
class PreparedBlindSnapshot:
    """A prepared (or re-verified) blind target bound to its candidate."""

    destination: Path
    candidate_identity: str
    capture_identity: str
    repository_content_identity: str
    repository_reference: str
    snapshot_digest: str
    members: tuple[BlindSnapshotMember, ...]

    @property
    def manifest_path(self) -> Path:
        return self.destination / MANIFEST_NAME


def _fail(message: str) -> FleetPlanInvalid:
    return FleetPlanInvalid(f"Blind snapshot preparation refused: {message}")


def _require_safe_member_path(path: str) -> PurePosixPath:
    if type(path) is not str or not path or path.startswith("/") or "\\" in path or "\x00" in path:
        raise _fail(f"unsafe member path: {path!r}")
    relative = PurePosixPath(path)
    if (
        relative.is_absolute()
        or not relative.parts
        or any(part in {"", ".", ".."} for part in relative.parts)
        or any(ord(char) < 32 for char in path)
    ):
        raise _fail(f"unsafe member path: {path!r}")
    if ".git" in relative.parts:
        raise _fail(f"member carries Git metadata: {path}")
    if is_grader_private_source_path(relative):
        raise _fail(f"member is grader-private: {path}")
    if is_live_dotenv_state(relative):
        raise _fail(f"member is live dotenv state: {path}")
    if is_transient_source_path(relative):
        raise _fail(f"member is transient material: {path}")
    if path == MANIFEST_NAME:
        raise _fail("member collides with the blind snapshot manifest")
    return relative


def _manifest_members(
    members: tuple[BlindSnapshotMember, ...],
) -> list[dict[str, Any]]:
    return [{"path": item.path, "sha256": item.sha256, "bytes": item.bytes} for item in members]


def _snapshot_digest(
    *,
    candidate_identity: str,
    capture_identity: str,
    repository_content_identity: str,
    members: tuple[BlindSnapshotMember, ...],
) -> str:
    return stable_id(
        _SNAPSHOT_ID_PREFIX,
        {
            "candidate_identity": candidate_identity,
            "capture_identity": capture_identity,
            "repository_content_identity": repository_content_identity,
            "members": _manifest_members(members),
        },
    )


def _validate_capture_and_binding(
    capture: agent_source.FrozenAgentSourceCapture,
    *,
    candidate_identity: object,
    expected_capture_identity: object,
) -> tuple[str, str]:
    if type(capture) is not agent_source.FrozenAgentSourceCapture:
        raise _fail("a frozen Agent source capture is required")
    if type(candidate_identity) is not str or not candidate_identity:
        raise _fail("candidate identity is required to bind the snapshot")
    if expected_capture_identity is not None and (
        type(expected_capture_identity) is not str or not expected_capture_identity
    ):
        raise _fail("expected capture identity is invalid")
    # Verify before any binding decision: digests, ordering, budgets and
    # grader/dotenv exclusion are re-proven from the retained bytes.
    capture.verify()
    if candidate_identity != capture.repository.content_identity:
        raise _fail("candidate identity does not bind to the captured repository")
    if (
        expected_capture_identity is not None
        and expected_capture_identity != capture.capture_identity
    ):
        raise _fail("expected capture identity does not bind to the capture")
    members = tuple(
        BlindSnapshotMember(path=item.path, sha256=item.sha256, bytes=len(item.data))
        for item in capture.repository.members
    )
    if [item.path for item in members] != sorted(item.path for item in members) or len(
        {item.path for item in members}
    ) != len(members):
        raise _fail("captured repository members are not uniquely ordered")
    for item in members:
        _require_safe_member_path(item.path)
    return capture.capture_identity, capture.repository.content_identity


def _require_preparable_destination(destination: Path) -> Path:
    if not isinstance(destination, Path):
        raise _fail("destination must be a Path")
    parent = destination.parent
    if not parent.is_dir() or parent.is_symlink():
        raise _fail("destination parent must be an existing regular directory")
    resolved_parent = parent.resolve(strict=True)
    resolved = resolved_parent / destination.name
    if os.path.lexists(resolved):
        raise _fail("destination already exists")
    # Parent-path exposure: a prepared target nested inside a Git checkout
    # or the grader-private namespace would let a blind agent reach the
    # original repository through ``..``. Fail closed instead of relying
    # on the caller to pick an outside location.
    for ancestor in (resolved, *resolved.parents):
        if is_grader_private_source_path(ancestor):
            raise _fail("destination is inside the grader-private namespace")
        try:
            ancestor.lstat()
        except OSError:
            continue
        if os.path.lexists(ancestor / ".git"):
            raise _fail("destination is nested inside a Git checkout")
    return resolved


def prepare_blind_snapshot(
    capture: agent_source.FrozenAgentSourceCapture,
    *,
    destination: Path,
    candidate_identity: str,
    expected_capture_identity: str | None = None,
) -> PreparedBlindSnapshot:
    """Materialize a sanitized blind target from a frozen capture.

    Only captured repository members are written, byte-for-byte, as
    regular files. The snapshot is staged beside its destination and
    re-verified before publication; on any failure the staging directory
    is removed and the destination is never created.
    """
    capture_identity, repository_content_identity = _validate_capture_and_binding(
        capture,
        candidate_identity=candidate_identity,
        expected_capture_identity=expected_capture_identity,
    )
    resolved = _require_preparable_destination(destination)
    members = tuple(
        BlindSnapshotMember(path=item.path, sha256=item.sha256, bytes=len(item.data))
        for item in capture.repository.members
    )
    digest = _snapshot_digest(
        candidate_identity=candidate_identity,
        capture_identity=capture_identity,
        repository_content_identity=repository_content_identity,
        members=members,
    )
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "authority": "BLIND_SNAPSHOT_PREPARED_NOT_ADMITTED",
        "candidate_identity": candidate_identity,
        "capture_identity": capture_identity,
        "repository_content_identity": repository_content_identity,
        "repository_reference": capture.repository_reference,
        "snapshot_digest": digest,
        "members": _manifest_members(members),
    }
    staging = Path(
        tempfile.mkdtemp(prefix=f".{resolved.name}.blind-staging-", dir=str(resolved.parent))
    )
    try:
        for member in capture.repository.members:
            relative = _require_safe_member_path(member.path)
            target = staging.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as handle:
                handle.write(member.data)
        (staging / MANIFEST_NAME).write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        prepared = verify_blind_snapshot(
            staging,
            expected_candidate_identity=candidate_identity,
            expected_capture_identity=capture_identity,
            expected_snapshot_digest=digest,
        )
        if os.path.lexists(resolved):
            raise _fail("destination appeared during preparation")
        os.rename(staging, resolved)
        return PreparedBlindSnapshot(
            destination=resolved,
            candidate_identity=prepared.candidate_identity,
            capture_identity=prepared.capture_identity,
            repository_content_identity=prepared.repository_content_identity,
            repository_reference=prepared.repository_reference,
            snapshot_digest=prepared.snapshot_digest,
            members=prepared.members,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _fail("manifest contains a duplicate JSON key")
        result[key] = value
    return result


def _parse_manifest(destination: Path) -> dict[str, Any]:
    try:
        mode = (destination / MANIFEST_NAME).lstat().st_mode
    except OSError as exc:
        raise _fail("blind snapshot manifest is missing") from exc
    if not stat.S_ISREG(mode) or stat.S_ISLNK(mode):
        raise _fail("blind snapshot manifest is not a regular file")
    try:
        raw = (destination / MANIFEST_NAME).read_bytes()
    except OSError as exc:
        raise _fail("blind snapshot manifest cannot be read") from exc
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_json_object)
    except ValueError as exc:
        raise _fail("blind snapshot manifest is not valid JSON") from exc
    if type(parsed) is not dict or set(parsed) != _MANIFEST_KEYS:
        raise _fail("blind snapshot manifest schema is invalid")
    if parsed["schema"] != MANIFEST_SCHEMA:
        raise _fail("blind snapshot manifest schema is not recognized")
    if parsed["authority"] != "BLIND_SNAPSHOT_PREPARED_NOT_ADMITTED":
        raise _fail("blind snapshot manifest authority is invalid")
    for key in (
        "candidate_identity",
        "capture_identity",
        "repository_content_identity",
        "repository_reference",
        "snapshot_digest",
    ):
        if type(parsed[key]) is not str or not parsed[key]:
            raise _fail(f"blind snapshot manifest field {key} is invalid")
    if parsed["candidate_identity"] != parsed["repository_content_identity"]:
        raise _fail("blind snapshot manifest does not bind candidate to repository content")
    if type(parsed["members"]) is not list or not parsed["members"]:
        raise _fail("blind snapshot manifest members are invalid")
    members: list[BlindSnapshotMember] = []
    for entry in parsed["members"]:
        if type(entry) is not dict or set(entry) != {"path", "sha256", "bytes"}:
            raise _fail("blind snapshot manifest member schema is invalid")
        if (
            type(entry["path"]) is not str
            or type(entry["sha256"]) is not str
            or len(entry["sha256"]) != 64
            or type(entry["bytes"]) is not int
            or entry["bytes"] < 0
        ):
            raise _fail("blind snapshot manifest member fields are invalid")
        _require_safe_member_path(entry["path"])
        members.append(
            BlindSnapshotMember(path=entry["path"], sha256=entry["sha256"], bytes=entry["bytes"])
        )
    if [item.path for item in members] != sorted(item.path for item in members) or len(
        {item.path for item in members}
    ) != len(members):
        raise _fail("blind snapshot manifest members are not uniquely ordered")
    return parsed


def _walk_prepared_tree(destination: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    count = 0

    def visit(directory: Path, prefix: PurePosixPath) -> None:
        nonlocal count
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise _fail(f"prepared target cannot be inspected: {prefix}") from exc
        for entry in entries:
            count += 1
            if count > agent_source.MAX_SOURCE_ENTRIES + 1 or len(prefix.parts) > 64:
                raise _fail("prepared target exceeds inspection budget")
            relative = prefix / entry.name if prefix.parts else PurePosixPath(entry.name)
            if entry.is_symlink():
                raise _fail(f"prepared target contains a symlink: {relative.as_posix()}")
            if entry.is_dir(follow_symlinks=False):
                if entry.name == ".git":
                    raise _fail("prepared target contains Git metadata")
                visit(Path(entry.path), relative)
            elif entry.is_file(follow_symlinks=False):
                if relative.as_posix() != MANIFEST_NAME:
                    _require_safe_member_path(relative.as_posix())
                found[relative.as_posix()] = Path(entry.path)
            else:
                raise _fail(f"prepared target contains a non-regular entry: {relative.as_posix()}")

    visit(destination, PurePosixPath())
    return found


def verify_blind_snapshot(
    destination: Path,
    *,
    expected_candidate_identity: str,
    expected_capture_identity: str | None = None,
    expected_snapshot_digest: str | None = None,
) -> PreparedBlindSnapshot:
    """Re-prove a prepared target from disk and return its binding.

    Fails closed on any planted file, symlink, Git metadata, excluded
    path, digest mismatch, or candidate/capture binding mismatch. The
    returned value is re-derived from the manifest and the on-disk
    bytes, never trusted from the manifest alone.
    """
    if type(expected_candidate_identity) is not str or not expected_candidate_identity:
        raise _fail("expected candidate identity is required to verify a blind snapshot")
    if not isinstance(destination, Path):
        raise _fail("destination must be a Path")
    try:
        mode = destination.lstat().st_mode
    except OSError as exc:
        raise _fail("prepared target is missing") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise _fail("prepared target is not a regular directory")
    manifest = _parse_manifest(destination)
    if manifest["candidate_identity"] != expected_candidate_identity:
        raise _fail("prepared target is bound to a different candidate")
    if (
        expected_capture_identity is not None
        and manifest["capture_identity"] != expected_capture_identity
    ):
        raise _fail("prepared target is bound to a different capture")
    members = tuple(
        BlindSnapshotMember(
            path=str(entry["path"]), sha256=str(entry["sha256"]), bytes=int(entry["bytes"])
        )
        for entry in manifest["members"]
    )
    if (
        _snapshot_digest(
            candidate_identity=str(manifest["candidate_identity"]),
            capture_identity=str(manifest["capture_identity"]),
            repository_content_identity=str(manifest["repository_content_identity"]),
            members=members,
        )
        != manifest["snapshot_digest"]
    ):
        raise _fail("blind snapshot digest does not bind the manifest members")
    if (
        expected_snapshot_digest is not None
        and manifest["snapshot_digest"] != expected_snapshot_digest
    ):
        raise _fail("prepared target has a different snapshot digest")
    found = _walk_prepared_tree(destination)
    expected_paths = {item.path for item in members} | {MANIFEST_NAME}
    if set(found) != expected_paths:
        raise _fail("prepared target does not contain exactly the manifest members")
    for item in members:
        try:
            data = found[item.path].read_bytes()
        except OSError as exc:
            raise _fail(f"prepared member cannot be read: {item.path}") from exc
        if len(data) != item.bytes or hashlib.sha256(data).hexdigest() != item.sha256:
            raise _fail(f"prepared member digest mismatch: {item.path}")
    return PreparedBlindSnapshot(
        destination=destination,
        candidate_identity=str(manifest["candidate_identity"]),
        capture_identity=str(manifest["capture_identity"]),
        repository_content_identity=str(manifest["repository_content_identity"]),
        repository_reference=str(manifest["repository_reference"]),
        snapshot_digest=str(manifest["snapshot_digest"]),
        members=members,
    )
