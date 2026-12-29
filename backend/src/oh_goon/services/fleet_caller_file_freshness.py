"""One read-only source freshness owner shared by CLI and Fleet admission/worker.

File identity is a necessary stale-work guard, not a trust root or certificate.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from oh_goon.core.errors import RunConfigurationInvalid
from oh_goon.core.models.caller_input_file import CallerInputFileIdentity
from oh_goon.core.models.target import FleetPlanTarget

_MAX_BYTES = 65536


def require_application_fresh(target: FleetPlanTarget) -> None:
    """Last live source check. A claimed worker consumes only the admitted delivery."""
    from oh_goon.core.errors import FleetPlanSourceStale
    from oh_goon.core.execution_lock_identity import build_execution_lock, verify_execution_lock
    from oh_goon.core.models.git_sources import LocalApplicationSource
    from oh_goon.core.models.target import application_project
    from oh_goon.core.product_identity import repository_subject_instance_id
    from oh_goon.integrations.python_goon_projects import python_goon_generated_paths
    from oh_goon.integrations.source_snapshot import source_snapshot_identity
    from oh_goon.services.execution_lock_persistence import LOCK_FILE_NAME, load_execution_lock

    subject = target.application
    caller = target.caller_input_file
    if subject is None or caller is None:
        raise FleetPlanSourceStale("Application admission lacks caller authority")
    project = application_project(target.plan)
    if isinstance(project.application, LocalApplicationSource):
        root = Path(project.application.path)
        if repository_subject_instance_id(root) != subject.local_instance_id:
            raise FleetPlanSourceStale("The captured application directory was replaced")
        current = source_snapshot_identity(
            root, exclude_paths=python_goon_generated_paths(target.plan), reject_dotenv_state=True
        )
        if (
            current.sha256 != project.content_sha256
            or current.entry_count != project.entry_count
            or current.byte_count != project.byte_count
            or repository_subject_instance_id(root) != subject.local_instance_id
        ):
            raise FleetPlanSourceStale("Application source changed before admission")
    verify_execution_lock(
        build_execution_lock(target.plan, external_identities=target.lock_artifacts),
        load_execution_lock(caller.caller_root / LOCK_FILE_NAME),
    )
    require_caller_file_fresh(caller)


def locate_caller_file(path: Path, *, root: Path) -> tuple[Path, str]:
    # Re-prove the workflow root itself. Resolving it first would silently
    # follow a replaced directory symlink even if the file inode stayed equal.
    root = root.absolute()
    current_root = Path(root.anchor)
    for part in root.parts[1:]:
        current_root /= part
        try:
            info = current_root.lstat()
        except OSError as exc:
            raise RunConfigurationInvalid("caller configuration root is unavailable") from exc
        if stat.S_ISLNK(info.st_mode):
            raise RunConfigurationInvalid(
                "caller configuration root cannot contain symlink components"
            )
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise RunConfigurationInvalid("caller configuration root changed during selection") from exc
    if ".." in path.parts:
        raise RunConfigurationInvalid(
            "caller configuration file cannot contain parent-directory traversal"
        )
    selected = path if path.is_absolute() else root / path
    normalized = Path(os.path.normpath(selected))
    relative = normalized.relative_to(root) if normalized.is_relative_to(root) else None
    if (
        relative is None
        or not relative.parts
        or any(part in {"..", "."} for part in relative.parts)
    ):
        raise RunConfigurationInvalid(
            "caller configuration file must be a file contained in the caller working directory"
        )
    current = root
    for part in relative.parts:
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise RunConfigurationInvalid(
                "caller configuration file path is not a readable regular file"
            ) from exc
        if stat.S_ISLNK(info.st_mode):
            raise RunConfigurationInvalid(
                "caller configuration file symlink components are not allowed"
            )
    if not stat.S_ISREG(info.st_mode):
        raise RunConfigurationInvalid("caller configuration file must refer to a regular file")
    return current, relative.as_posix()


def stat_caller_file(path: Path) -> os.stat_result:
    """Observe the selected source without following a final replacement link."""
    try:
        return path.stat(follow_symlinks=False)
    except OSError as exc:
        raise RunConfigurationInvalid(
            "caller configuration source changed during observation"
        ) from exc


def read_caller_file_bytes(
    path: Path, *, expected: os.stat_result, max_bytes: int = _MAX_BYTES
) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (before.st_dev, before.st_ino) != (expected.st_dev, expected.st_ino):
                raise RunConfigurationInvalid(
                    "caller configuration file was replaced before its bytes could be captured"
                )
            if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
                raise RunConfigurationInvalid(
                    f"caller configuration file must be a regular file of at most {max_bytes} bytes"
                )
            contents = stream.read(max_bytes + 1)
            after = os.fstat(stream.fileno())
            if len(contents) > max_bytes or (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise RunConfigurationInvalid(
                    "caller configuration file is oversized or changed during snapshot"
                )
            return contents
    except OSError as exc:
        raise RunConfigurationInvalid(
            "caller configuration file cannot be read as an ordinary regular file"
        ) from exc


def require_caller_file_fresh(identity: CallerInputFileIdentity) -> None:
    """Re-prove transported identity, never reparse YAML or select replacement values."""
    selected, relative = locate_caller_file(Path(identity.relative_path), root=identity.caller_root)
    if relative != identity.relative_path:
        raise RunConfigurationInvalid(
            "caller configuration file source path no longer matches its frozen identity"
        )
    initial = stat_caller_file(selected)
    if (initial.st_dev, initial.st_ino) != (identity.source_device, identity.source_inode):
        raise RunConfigurationInvalid(
            "caller configuration file source was replaced after snapshot"
        )
    observed = read_caller_file_bytes(selected, expected=initial)
    selected_after, relative_after = locate_caller_file(
        Path(identity.relative_path), root=identity.caller_root
    )
    final = stat_caller_file(selected_after)
    if (
        selected_after != selected
        or relative_after != relative
        or (final.st_dev, final.st_ino) != (identity.source_device, identity.source_inode)
        or (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns)
        or hashlib.sha256(observed).hexdigest() != identity.sha256
    ):
        raise RunConfigurationInvalid(
            "caller configuration file source changed after its frozen snapshot"
        )


def require_target_caller_file_fresh(target: object) -> None:
    """Original Fleet boundaries can call this on any target without a new ingress."""
    from oh_goon.core.models.target import FleetPlanTarget

    if isinstance(target, FleetPlanTarget) and target.caller_input_file is not None:
        require_caller_file_fresh(target.caller_input_file)
