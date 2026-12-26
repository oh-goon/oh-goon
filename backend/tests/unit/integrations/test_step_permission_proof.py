"""Opt-in replay of Step permissions, observations and frozen predictions."""

from pathlib import Path

import pytest

from tests.factories.lean_replay import LeanContract, LeanReplay, replay_lean_contracts

ROOT = Path(__file__).resolve().parents[4]
# Review changes to the specification separately from the proof that consumes it.
PERMISSIONS_SHA256 = "e03e24e654a875e045c0fffa57fc4bc3a740d9befe4ad6ff999e016fa3fa1ce1"
OBSERVATIONS_SHA256 = "412a844d2d88ed49ee058a7d9504bea2e6cd232a69f56e73bd1e7dcec83a4339"


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_step_permission_contract(tmp_path: Path) -> None:
    permissions = LeanContract(
        namespace="StepPermissions",
        spec=(ROOT / "backend/tests/fixtures/step_permissions/StepPermissions.lean").read_bytes(),
        spec_sha256=PERMISSIONS_SHA256,
        proof=(
            ROOT / "backend/tests/fixtures/step_permissions/StepPermissionsProof.lean"
        ).read_bytes(),
    )
    observations = LeanContract(
        namespace="StepObservations",
        spec=(ROOT / "backend/tests/fixtures/step_observations/StepObservations.lean").read_bytes(),
        spec_sha256=OBSERVATIONS_SHA256,
        proof=(
            ROOT / "backend/tests/fixtures/step_observations/StepObservationsProof.lean"
        ).read_bytes(),
    )
    expected = (
        ROOT / "backend/tests/fixtures/step_observations/step_observations.csv"
    ).read_bytes()
    request = LeanReplay(
        contracts=(permissions, observations),
        expected_trace=expected,
        trace=(
            ROOT / "backend/tests/fixtures/step_observations/StepObservationsTrace.lean"
        ).read_bytes(),
    )
    replay_lean_contracts(tmp_path, request).require_current(request)
