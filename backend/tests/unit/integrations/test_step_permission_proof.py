"""Opt-in native Lean check of the Step permission model."""

from pathlib import Path

import pytest

from tests.factories.lean_replay import replay_lean_contract

ROOT = Path(__file__).resolve().parents[4]
# Review changes to the specification separately from the proof that consumes it.
REVIEWED_SPEC_SHA256 = "e03e24e654a875e045c0fffa57fc4bc3a740d9befe4ad6ff999e016fa3fa1ce1"


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_step_permission_contract(tmp_path: Path) -> None:
    data = replay_lean_contract(
        tmp_path,
        namespace="StepPermissions",
        spec=(ROOT / "backend/tests/fixtures/step_permissions/StepPermissions.lean").read_bytes(),
        spec_sha256=REVIEWED_SPEC_SHA256,
        proof=(
            ROOT / "backend/tests/fixtures/step_permissions/StepPermissionsProof.lean"
        ).read_bytes(),
    )
    assert data == b""
