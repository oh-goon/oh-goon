"""Opt-in native Lean check of the Fleet custody model, independent of production imports."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_worker_custody_contract(tmp_path: Path) -> None:
    root = os.environ.get("OH_GOON_LEAN_ROOT")
    if not root:
        pytest.skip("Select the reviewed Lean 4.37.1 distribution with OH_GOON_LEAN_ROOT")
    toolchain = Path(root).resolve(strict=True)
    spec = (ROOT / "backend/tests/fixtures/worker_custody/WorkerCustody.lean").read_bytes()
    proof = (ROOT / "backend/tests/fixtures/worker_custody/WorkerCustodyProof.lean").read_bytes()
    # Mount only the captured sources, never the checkout or prebuilt proof modules.
    source = tmp_path / "src"
    source.mkdir()
    (source / "WorkerCustody.lean").write_bytes(spec)
    (source / "WorkerCustodyProof.lean").write_bytes(proof)
    subprocess.run(
        [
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
            """,
        ],
        check=True,
        timeout=60,
    )
