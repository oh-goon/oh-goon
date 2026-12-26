"""Linux backpressure for supervised command input tests."""

from __future__ import annotations

import os

import pytest


def constrain_input_pipe(monkeypatch: pytest.MonkeyPatch, *, marker: bytes) -> dict[str, int]:
    """Count real short writes and EAGAIN only on the marked command input pipe."""
    import fcntl

    original_write = os.write
    selected_fd: int | None = None
    observed = {"partial": 0, "blocked": 0}

    def write(descriptor: int, data: bytes | memoryview) -> int:
        nonlocal selected_fd
        if selected_fd is None:
            if marker not in bytes(data):
                return original_write(descriptor, data)
            selected_fd = descriptor
            fcntl.fcntl(descriptor, fcntl.F_SETPIPE_SZ, 4096)
        if descriptor != selected_fd:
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
