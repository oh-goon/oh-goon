from __future__ import annotations

import pytest

from oh_goon.core import execution_lock_identity as lock_identity
from oh_goon.core.errors import ExecutionLockRejected
from oh_goon.core.execution_lock_identity import verify_execution_lock
from oh_goon.core.models.execution_lock_models import ExecutionLock


@pytest.fixture(autouse=True)
def _self_consistent_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Treat each fabricated lock as digest-consistent so the identity
    check itself is what is under test."""
    monkeypatch.setattr(
        lock_identity, "_recompute_overall", lambda lock: lock.digest
    )


def _lock(**overrides: object) -> ExecutionLock:
    values: dict[str, object] = {
        "lock_version": 2,
        "plan": "sha256:" + "a" * 64,
        "digest": "sha256:" + "b" * 64,
    }
    values.update(overrides)
    return ExecutionLock.model_validate(values)


def test_implementation_mismatch_is_refused_with_named_cause() -> None:
    expected = _lock(implementation_version="1267.0.1052")
    actual = _lock(implementation_version="1267.0.1051")
    with pytest.raises(ExecutionLockRejected) as excinfo:
        verify_execution_lock(expected, actual)
    assert excinfo.value.reason == "implementation_mismatch"
    assert "different OH-Goon implementation" in str(excinfo.value)


def test_legacy_lock_without_implementation_version_is_accepted() -> None:
    expected = _lock(implementation_version="1267.0.1052")
    actual = _lock(implementation_version=None)
    verify_execution_lock(expected, actual)


def test_matching_implementation_version_is_accepted() -> None:
    expected = _lock(implementation_version="1267.0.1052")
    actual = _lock(implementation_version="1267.0.1052")
    verify_execution_lock(expected, actual)
