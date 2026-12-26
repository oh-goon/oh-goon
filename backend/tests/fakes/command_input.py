"""Linux backpressure for supervised command input tests."""

from __future__ import annotations

import os
import stat

import pytest


def constrain_input_pipe(monkeypatch: pytest.MonkeyPatch, *, marker: bytes) -> dict[str, int]:
    """Count real short writes and EAGAIN only on the marked command input pipe."""
    import fcntl

    original_write = os.write
    selected: tuple[int, os.stat_result] | None = None
    observed = {"partial": 0, "blocked": 0}

    def write(descriptor: int, data: bytes | memoryview) -> int:
        nonlocal selected
        if selected is None:
            if marker not in bytes(data):
                return original_write(descriptor, data)
            info = os.fstat(descriptor)
            if not stat.S_ISFIFO(info.st_mode) or os.get_blocking(descriptor):
                return original_write(descriptor, data)
            fcntl.fcntl(descriptor, fcntl.F_SETPIPE_SZ, 4096)
            selected = descriptor, info
        # The command closes stdin before the patch expires. Its number can be reused.
        elif descriptor != selected[0] or not os.path.samestat(selected[1], os.fstat(descriptor)):
            return original_write(descriptor, data)
        try:
            count = original_write(descriptor, data)
        except BlockingIOError:
            observed["blocked"] += 1
            raise
        observed["partial"] += int(count < len(data))
        return count

    monkeypatch.setattr(os, "write", write)
    return observed
