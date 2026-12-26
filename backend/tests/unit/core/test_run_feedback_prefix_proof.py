"""Opt-in proof of the search boundary, separate from the native JSON comparison."""

from pathlib import Path

import pytest

from oh_goon.core.models.run_feedback import MAX_RUN_FEEDBACK_STEPS
from tests.factories.lean_replay import LeanContract, LeanReplay, replay_lean_contracts

ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_run_feedback_prefix_contract(tmp_path: Path) -> None:
    contract = LeanContract(
        namespace="RunFeedbackPrefix",
        spec=(
            ROOT / "backend/tests/fixtures/run_feedback_prefix/RunFeedbackPrefix.lean"
        ).read_bytes(),
        spec_sha256="c6eba261ebe99f500e0bf58416483af06178bc7526ce7af56b273691bacd8cc0",
        proof=(
            ROOT / "backend/tests/fixtures/run_feedback_prefix/RunFeedbackPrefixProof.lean"
        ).read_bytes(),
    )
    # Each row has the total, cutoff, linear answer and search answer.
    expected = "".join(
        f"{total},{cut},{cut},{cut}\n"
        for total in range(1, MAX_RUN_FEEDBACK_STEPS + 1)
        for cut in range(total)
    )
    request = LeanReplay(
        contracts=(contract,),
        trace=(
            ROOT / "backend/tests/fixtures/run_feedback_prefix/RunFeedbackPrefixTrace.lean"
        ).read_bytes(),
        expected_trace=expected.encode(),
    )
    replay_lean_contracts(tmp_path, request).require_current(request)
