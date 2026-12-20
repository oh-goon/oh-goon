from __future__ import annotations

import os
import select
from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Protocol

from oh_goon.core.process_birth import observe_process_birth, observe_process_state


class LeaseEnvironment(Protocol):
    def now(self) -> datetime: ...
    def process_id(self) -> int: ...
    def process_alive(self, pid: int) -> bool: ...
    def process_identity(self, pid: int) -> str | None: ...


class SystemLeaseEnvironment:
    def observe_worker_exit(
        self,
        pid: int,
        identity: str,
        *,
        deadline: float,
        cancelled: Callable[[], bool] | None,
    ) -> None:
        """Wait on the original Linux process only. The caller must reread settlement."""
        try:
            descriptor = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            # Bind the descriptor before comparing birth. Never follow a reused PID.
            if self.process_identity(pid) != identity:
                return
            poller = select.poll()
            poller.register(descriptor, select.POLLIN)
            while (remaining := deadline - monotonic()) > 0:
                if cancelled is not None and cancelled():
                    return
                if poller.poll(max(1, int(min(remaining, 0.25) * 1000))):
                    return
        finally:
            os.close(descriptor)

    def now(self) -> datetime:
        return datetime.now(UTC)

    def process_id(self) -> int:
        return os.getpid()

    def process_alive(self, pid: int) -> bool:
        state = observe_process_state(pid)
        if state is not None:
            return state not in {"Z", "X", "x"}
        # A missing/unreadable proc view is not kernel absence. Reuse the
        # original conservative OS lookup before retiring execution ownership.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            # EPERM, platform observability failures and unknown errno are NOT
            # proof that the predecessor is dead. Preserve its lease instead.
            return True
        return True

    def process_identity(self, pid: int) -> str | None:
        """Return the canonical process-birth identity when the host can prove it."""

        birth = observe_process_birth(pid)
        if birth is None:
            return None
        return f"{birth.provider}:{birth.boot_id}:{birth.start_ticks}"
