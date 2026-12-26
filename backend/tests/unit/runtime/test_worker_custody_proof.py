"""Replay the Fleet custody model under a separately trusted proof policy."""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from tests.factories.lean_replay import LeanContract, LeanReplay, replay_lean_contracts

ROOT = Path(__file__).resolve().parents[4]
# Review changes to the specification separately from the proof that consumes it.
REVIEWED_SPEC_SHA256 = "4eded2b8bdb7584ff61ba4c90b2e9d89bfd7530a116764d38db54644a241a035"


def _candidate_source(directory: int, name: str) -> bytes:
    limit = 256 * 1024
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Expected a regular {name}")
        with os.fdopen(fd, "rb", closefd=False) as source:
            data = source.read(limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise ValueError(f"{name} exceeds 256 KiB")
    return data


def _custody(candidate: Path | None = None) -> LeanReplay:
    if candidate is None:
        spec = (ROOT / "backend/tests/fixtures/worker_custody/WorkerCustody.lean").read_bytes()
        proof = (
            ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyProof.lean"
        ).read_bytes()
    else:
        # Capture two source files, never run pytest, Lake or project code in this directory.
        directory = os.open(candidate, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            spec = _candidate_source(directory, "WorkerCustody.lean")
            proof = _candidate_source(directory, "WorkerCustodyProof.lean")
        finally:
            os.close(directory)
    return LeanReplay(
        contracts=(LeanContract("WorkerCustody", spec, REVIEWED_SPEC_SHA256, proof),),
        trace=(ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyTrace.lean").read_bytes(),
        expected_trace=(
            ROOT / "backend/tests/fixtures/worker_custody/worker_custody.csv"
        ).read_bytes(),
    )


def _selected_custody() -> LeanReplay:
    candidate = os.environ.get("OH_GOON_CUSTODY_CANDIDATE")
    return _custody(None if candidate is None else Path(candidate))


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_worker_custody_contract(tmp_path: Path) -> None:
    request = _selected_custody()
    receipt = replay_lean_contracts(tmp_path, request)
    receipt.require_current(request)

    # A previous success is scoped even when a change leaves all trace rows identical.
    (contract,) = request.contracts
    for stale in (
        replace(request, contracts=(replace(contract, proof=contract.proof + b"\n"),)),
        replace(request, contracts=(replace(contract, namespace="Other"),)),
        replace(request, trace=request.trace + b"\n"),
        replace(request, expected_trace=request.expected_trace + b"\n"),
        replace(request, compiler_commit="0" * 40),
        replace(request, checker_sha256="0" * 64),
        replace(request, compiler_flags=("-j1",)),
        replace(request, checker_flags=("--verbose",)),
    ):
        with pytest.raises(ValueError, match="Stale Lean result"):
            receipt.require_current(stale)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux candidate directory handles")
def test_candidate_cannot_supply_a_weaker_definition(tmp_path: Path) -> None:
    baseline = _custody()
    (contract,) = baseline.contracts
    spec = tmp_path / "WorkerCustody.lean"
    spec.write_bytes(contract.spec)
    (tmp_path / "WorkerCustodyProof.lean").write_bytes(contract.proof)
    (tmp_path / "CheckWorkerCustody.lean").write_text("example : True := trivial")
    (tmp_path / "WorkerCustody.olean").write_bytes(b"not a compiled dependency")
    assert _custody(tmp_path) == baseline
    spec.write_bytes(
        contract.spec.replace(
            "ticket = s ∧ s.phase = required".encode(),
            "ticket.run = s.run ∧ s.phase = required".encode(),
        )
    )
    with pytest.raises(ValueError, match="specification changed"):
        _custody(tmp_path)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux candidate directory handles")
def test_only_regular_bounded_candidate_sources_are_admitted(tmp_path: Path) -> None:
    (contract,) = _custody().contracts
    spec = tmp_path / "WorkerCustody.lean"
    spec.write_bytes(contract.spec)
    proof = tmp_path / "WorkerCustodyProof.lean"
    proof.write_bytes(contract.proof)
    assert _custody(tmp_path).contracts == (contract,)
    proof.write_bytes(b" " * (256 * 1024 + 1))
    with pytest.raises(ValueError, match="exceeds"):
        _custody(tmp_path)
    proof.unlink()
    proof.symlink_to(spec)
    with pytest.raises(OSError):
        _custody(tmp_path)
    proof.unlink()
    proof.mkdir()
    with pytest.raises((IsADirectoryError, ValueError)):
        _custody(tmp_path)
    assert all(handle.resolve() != proof for handle in Path("/proc/self/fd").iterdir())


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
@pytest.mark.skipif(sys.platform != "linux", reason="Linux candidate directory handles")
@pytest.mark.parametrize(
    ("submission", "diagnostic"),
    [
        pytest.param(
            "set_option warningAsError false\n#guard_msgs (drop warning) in\n"
            "theorem helper : Contract := by sorry\n"
            "theorem verified : Contract := helper",
            "sorryAx",
            id="indirect-placeholder",
        ),
        pytest.param(
            "axiom unapproved : Contract\ntheorem verified : Contract := unapproved",
            "WorkerCustody.unapproved",
            id="custom-axiom",
        ),
        pytest.param(
            "class Evidence : Prop where\n  claim : Contract\n"
            "axiom assumed : Evidence\nattribute [instance] assumed\n"
            "theorem verified [e : Evidence] : Contract := e.claim",
            "WorkerCustody.assumed",
            id="assumption-in-implicit-argument",
        ),
        pytest.param("theorem verified : True := trivial", "Type mismatch", id="weakened"),
        pytest.param("theorem different : True := trivial", "Unknown identifier", id="absent"),
    ],
)
def test_trusted_challenge_rejects_invalid_submission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, submission: str, diagnostic: str
) -> None:
    # Exercise the same external input selection as the successful replay.
    spec = ROOT / "backend/tests/fixtures/worker_custody/WorkerCustody.lean"
    (tmp_path / "WorkerCustody.lean").write_bytes(spec.read_bytes())
    proof = f"import WorkerCustody\nnamespace WorkerCustody\n{submission}\nend WorkerCustody\n"
    (tmp_path / "WorkerCustodyProof.lean").write_text(proof, encoding="utf-8")
    monkeypatch.setenv("OH_GOON_CUSTODY_CANDIDATE", str(tmp_path))
    candidate = _selected_custody()
    with pytest.raises(AssertionError, match="^CheckWorkerCustody failed") as failure:
        replay_lean_contracts(tmp_path, candidate)
    assert diagnostic in str(failure.value)


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_unapproved_build_diagnostic_cannot_pass(tmp_path: Path) -> None:
    request = _custody()
    (contract,) = request.contracts
    noisy = replace(contract, proof=contract.proof + b"\n#check WorkerCustody.verified\n")
    with pytest.raises(AssertionError, match="^Unexpected diagnostics from WorkerCustodyProof"):
        replay_lean_contracts(tmp_path, replace(request, contracts=(noisy,)))


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_witness_requires_a_possible_claim(tmp_path: Path) -> None:
    request = _custody()
    (contract,) = request.contracts
    # Deliberately admit this test model to exercise the witness independently of the pin.
    blocked = contract.spec.replace(
        b"a.final = a.initial then", "a.final = a.initial ∧ False then".encode()
    )
    assert blocked != contract.spec
    model = replace(contract, spec=blocked, spec_sha256=sha256(blocked).hexdigest())
    assert b"worker,claim,ok,run-a,WORKER_OWNED" in request.expected_trace
    with pytest.raises(AssertionError, match="^Trace differs from frozen predictions") as failure:
        replay_lean_contracts(tmp_path, replace(request, contracts=(model,)))
    assert "worker,claim,denied,run-a,ADMITTED_UNCLAIMED" in str(failure.value)


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_failed_kernel_replay_cannot_issue_a_result(tmp_path: Path) -> None:
    request = _custody()
    failed = replace(request, checker_flags=(*request.checker_flags, "MissingModule"))
    with pytest.raises(AssertionError, match="^leanchecker failed") as failure:
        replay_lean_contracts(tmp_path, failed)
    assert "MissingModule" in str(failure.value)
