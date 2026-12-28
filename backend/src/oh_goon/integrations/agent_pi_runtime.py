"""Identify the selected Pi release without executing a discovery command."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import ExitStack
from pathlib import Path

from oh_goon.core.models.agent_providers import PiNativeConfigurationMismatch, PiRuntimeIdentity

# Public bundles currently contain fewer than 100 files and occupy about
# 11 MiB. Never walk the installation prefix or personal store.
_MAX_FILES = 256
_MAX_BYTES = 64 * 1024 * 1024
_MAX_MANIFEST = 128 * 1024


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_member(
    parent: int, name: str, limit: int, *, manifest: bool = False
) -> tuple[str, int, bytes]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=parent)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
            raise ValueError
        digest = hashlib.sha256()
        content = bytearray()
        size = 0
        while block := os.read(fd, min(1024 * 1024, limit - size + 1)):
            size += len(block)
            if size > limit:
                raise ValueError
            digest.update(block)
            if manifest:
                content.extend(block)
        if (
            size != before.st_size
            or _identity(before) != _identity(os.fstat(fd))
            or _identity(before) != _identity(os.stat(name, dir_fd=parent, follow_symlinks=False))
        ):
            raise ValueError
        return digest.hexdigest(), size, bytes(content)
    finally:
        os.close(fd)


def pi_runtime_identity(
    program: Path, roots: tuple[str, ...], executable_sha256: str
) -> PiRuntimeIdentity:
    """Measure the package manifest and direct bundle including all JS chunks.

    The launcher has already been measured by the executable owner. Its name
    and digest participate in the bundle, independently of the install path.
    """
    try:
        entry = program.name
        bundle = program.parent
        package = bundle.parent.parent
        if (
            entry not in ("cli.js", "cli-runtime.js")
            or bundle != package / "dist/bundle"
            or not any(package.is_relative_to(root) for root in roots)
            or program.resolve(strict=True) != program
        ):
            raise ValueError
        with ExitStack() as stack:

            def directory(path: Path | str, parent: int | None = None) -> int:
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, fd)
                return fd

            base = directory(package)
            digest, size, data = _read_member(base, "package.json", _MAX_MANIFEST, manifest=True)
            metadata = json.loads(data)
            if (
                not isinstance(metadata, dict)
                or metadata.get("name") != "@earendil-works/pi-coding-agent"
            ):
                raise ValueError
            files = {"package.json": digest}
            remaining = _MAX_BYTES - size
            selected = directory("bundle", directory("dist", base))
            chunks = directory("chunks", selected)
            launcher = os.stat(entry, dir_fd=selected, follow_symlinks=False)
            if not stat.S_ISREG(launcher.st_mode) or not 0 < launcher.st_size <= remaining:
                raise ValueError
            remaining -= launcher.st_size
            for fd, prefix in ((selected, ""), (chunks, "chunks/")):
                before = os.fstat(fd)
                with os.scandir(fd) as members:
                    for member in members:
                        if fd == selected and member.name == "chunks":
                            continue
                        if len(files) >= _MAX_FILES or not member.name.endswith(".js"):
                            raise ValueError
                        name = prefix + member.name
                        if name == entry:
                            files[name] = executable_sha256
                        else:
                            files[name], size, _ = _read_member(fd, member.name, remaining)
                            remaining -= size
                if _identity(before) != _identity(os.fstat(fd)):
                    raise ValueError
            if _identity(program.lstat()) != _identity(launcher):
                raise ValueError
            if not {"cli.js", "cli-runtime.js"} <= files.keys() or not any(
                name.startswith("chunks/") for name in files
            ):
                raise ValueError
        return PiRuntimeIdentity.model_validate(
            {
                "entrypoint": entry,
                "version": metadata["version"],
                "bundle_sha256": hashlib.sha256(
                    json.dumps(files, sort_keys=True).encode()
                ).hexdigest(),
            }
        )
    except (OSError, ValueError, KeyError, RuntimeError):
        raise PiNativeConfigurationMismatch(
            "Persistent Pi requires a complete public Pi release bundle and runtime root"
        ) from None
