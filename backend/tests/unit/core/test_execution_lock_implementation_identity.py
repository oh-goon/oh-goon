from __future__ import annotations

import pytest

from oh_goon.core.errors import ExecutionLockRejected
from oh_goon.core.execution_lock_identity import build_execution_lock, verify_execution_lock
from oh_goon.services.execution_lock_persistence import parse_execution_lock, render_execution_lock
from oh_goon.services.fleet_plan_resolver import FleetPlanResolver


def test_lock_requires_original_implementation_after_persistence(tmp_path):
    source = tmp_path / "goon.yml"
    source.write_text("steps:\n- run: echo check\n")
    resolver = FleetPlanResolver()
    lock = build_execution_lock(resolver.resolve_source_graph(resolver.analyze_source(source)))
    text = render_execution_lock(lock)
    actual = parse_execution_lock(text)
    verify_execution_lock(lock, actual)
    with pytest.raises(ExecutionLockRejected) as mismatch:
        verify_execution_lock(lock.model_copy(update={"implementation_version": "other"}), actual)
    assert mismatch.value.reason == "implementation_mismatch"
    with pytest.raises(ExecutionLockRejected):
        parse_execution_lock(
            "\n".join(
                line for line in text.splitlines() if not line.startswith("implementation_version:")
            )
        )
