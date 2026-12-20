"""Opt-in native Lean check of the Fleet custody model."""

from pathlib import Path

import pytest

from tests.factories.lean_replay import LeanContract, replay_lean_contracts

ROOT = Path(__file__).resolve().parents[4]
# Review changes to the specification separately from the proof that consumes it.
REVIEWED_SPEC_SHA256 = "4eded2b8bdb7584ff61ba4c90b2e9d89bfd7530a116764d38db54644a241a035"


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_worker_custody_contract(tmp_path: Path) -> None:
    expected = (ROOT / "backend/tests/fixtures/worker_custody/worker_custody.csv").read_bytes()
    custody = LeanContract(
        namespace="WorkerCustody",
        spec=(ROOT / "backend/tests/fixtures/worker_custody/WorkerCustody.lean").read_bytes(),
        spec_sha256=REVIEWED_SPEC_SHA256,
        proof=(ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyProof.lean").read_bytes(),
    )
    data = replay_lean_contracts(
        tmp_path,
        custody,
        trace=(ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyTrace.lean").read_bytes(),
    )
    assert data == expected
