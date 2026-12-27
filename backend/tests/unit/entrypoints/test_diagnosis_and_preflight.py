from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from oh_goon.core.models.diagnosis import DiagnosisRecord
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import _prerequisite_probe_argv
from oh_goon.integrations.fleet_plan_process_isolation import StandardIsolatedProcessRequest


def _request(
    workspace: Path, argv: tuple[str, ...], *, read_only: bool = False
) -> StandardIsolatedProcessRequest:
    return StandardIsolatedProcessRequest(
        workspace=workspace,
        argv=argv,
        cwd=workspace,
        env={},
        backend_configuration_id="test",
        require_workspace_current=lambda: None,
        read_only_workspace=read_only,
    )


def test_probe_checks_cwd_and_absolute_executable_and_writability(tmp_path: Path) -> None:
    argv = _prerequisite_probe_argv(_request(tmp_path, ("/usr/bin/python3", "-m", "pytest")))
    assert argv[0] == "/bin/sh"
    script = argv[2]
    assert f"test -d {tmp_path}" in script
    assert "test -x /usr/bin/python3" in script
    assert f"test -w {tmp_path}" in script


def test_probe_skips_relative_argv_and_read_only_writability(tmp_path: Path) -> None:
    argv = _prerequisite_probe_argv(_request(tmp_path, ("python3",), read_only=True))
    script = argv[2]
    assert f"test -d {tmp_path}" in script
    assert "test -x" not in script
    assert "test -w" not in script


def _diagnosis(**overrides: object) -> DiagnosisRecord:
    values: dict[str, object] = {
        "failure_ref": "fleet-1/verify.run",
        "candidate_ref": "sha256:abc",
        "classification": "environment",
        "responsible_owner": "execution environment",
        "expected_verification": "Re-run the admitted verify command.",
    }
    values.update(overrides)
    return DiagnosisRecord.model_validate(values)


def test_unresolved_diagnosis_is_valid_without_scope() -> None:
    record = _diagnosis()
    assert record.disposition == "unresolved"
    assert record.proposed_scope == ()


def test_confirmed_diagnosis_requires_reproduction_and_scope() -> None:
    with pytest.raises(ValidationError, match="reproduction_ref"):
        _diagnosis(disposition="confirmed")
    with pytest.raises(ValidationError, match="proposed_scope"):
        _diagnosis(disposition="confirmed", reproduction_ref="fleet-2/verify.run")
    record = _diagnosis(
        disposition="confirmed",
        reproduction_ref="fleet-2/verify.run",
        proposed_scope=("scripts/verify",),
    )
    assert record.disposition == "confirmed"


def test_unresolved_diagnosis_must_not_propose_scope() -> None:
    with pytest.raises(ValidationError, match="must not propose a repair scope"):
        _diagnosis(proposed_scope=("backend/src",))


def test_unknown_classification_rejected() -> None:
    with pytest.raises(ValidationError):
        _diagnosis(classification="magic")


def test_acceptance_gate_requires_confirmed_bound_in_scope_diagnosis() -> None:
    from oh_goon.core.models.diagnosis import diagnosis_authorizes_repair

    confirmed = _diagnosis(
        disposition="confirmed",
        reproduction_ref="fleet-2/verify.run",
        proposed_scope=("scripts/verify",),
    )
    assert diagnosis_authorizes_repair(
        confirmed, failure_ref="fleet-1/verify.run", authorized_scope=("scripts/verify",)
    )
    # Unrelated failure, unresolved disposition, and out-of-scope
    # proposals all fail the gate.
    assert not diagnosis_authorizes_repair(
        confirmed, failure_ref="fleet-99/other.run", authorized_scope=("scripts/verify",)
    )
    assert not diagnosis_authorizes_repair(
        _diagnosis(), failure_ref="fleet-1/verify.run", authorized_scope=("scripts/verify",)
    )
    assert not diagnosis_authorizes_repair(
        confirmed, failure_ref="fleet-1/verify.run", authorized_scope=("backend/src",)
    )
