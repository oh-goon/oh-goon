"""Opt-in native Lean check of the Fleet custody model, independent of production imports."""

from __future__ import annotations

import os
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile

import pytest

ROOT = Path(__file__).resolve().parents[4]
# Review changes to the specification separately from the proof that consumes it.
REVIEWED_SPEC_SHA256 = "4eded2b8bdb7584ff61ba4c90b2e9d89bfd7530a116764d38db54644a241a035"


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_worker_custody_contract(tmp_path: Path) -> None:
    root = os.environ.get("OH_GOON_LEAN_ROOT")
    if not root:
        pytest.skip("Select the reviewed Lean 4.37.1 distribution with OH_GOON_LEAN_ROOT")
    toolchain = Path(root).resolve(strict=True)
    spec = (ROOT / "backend/tests/fixtures/worker_custody/WorkerCustody.lean").read_bytes()
    if sha256(spec).hexdigest() != REVIEWED_SPEC_SHA256:
        pytest.fail("Worker custody specification changed. Review the contract before replay.")
    proof = (ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyProof.lean").read_bytes()
    trace = (ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyTrace.lean").read_bytes()
    expected = (ROOT / "backend/tests/fixtures/worker_custody/worker_custody.csv").read_bytes()
    # Mount only the captured sources, never the checkout or prebuilt proof modules.
    source = tmp_path / "src"
    source.mkdir()
    (source / "WorkerCustody.lean").write_bytes(spec)
    (source / "WorkerCustodyProof.lean").write_bytes(proof)
    (source / "WorkerCustodyTrace.lean").write_bytes(trace)
    command: list[str | Path] = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--ro-bind",
        "/lib",
        "/lib",
        "--ro-bind",
        "/lib64",
        "/lib64",
        "--ro-bind",
        "/bin/sh",
        "/bin/sh",
        "--ro-bind",
        toolchain / "bin/lean",
        "/lean/bin/lean",
        "--ro-bind",
        toolchain / "lib",
        "/lean/lib",
        "--ro-bind",
        source,
        "/src",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/build",
        "--chdir",
        "/build",
        "--setenv",
        "LEAN_PATH",
        "/build",
        "--",
        "/bin/sh",
        "-eu",
        "-c",
        """
            test "$(/lean/bin/lean --githash)" = 6be762c4573d467cf3159beda61a8e74cc269a36
            for module in WorkerCustody WorkerCustodyProof; do
                /lean/bin/lean -j1 -DwarningAsError=true -R /src -o "$module.olean" "/src/$module.lean"
            done
            /lean/bin/lean -j1 -DwarningAsError=true --stdin <<'LEAN'
import WorkerCustodyProof
example : WorkerCustody.Contract := WorkerCustody.verified
/-- info: 'WorkerCustody.verified' does not depend on any axioms -/
#guard_msgs in
#print axioms WorkerCustody.verified
LEAN
            /lean/bin/lean -j1 -DwarningAsError=true -R /src --run /src/WorkerCustodyTrace.lean
            """,
    ]
    # The model cannot read the expected file or any native trace. Check all rows.
    with TemporaryFile() as output:
        run = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=60)
        output.seek(0)
        data = output.read(65537)
        assert len(data) <= 65536, "Lean trace output exceeded 64 KiB"
        assert run.returncode == 0, data.decode(errors="replace")
        assert data == expected
