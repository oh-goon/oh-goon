"""Isolated replay for reviewed Lean contracts. No checkout or prebuilt project modules."""

from __future__ import annotations

import os
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile

import pytest


def replay_lean_contract(
    tmp_path: Path,
    *,
    namespace: str,
    spec: bytes,
    spec_sha256: str,
    proof: bytes,
    trace: bytes | None = None,
) -> bytes:
    """Check a pinned specification and axiom-free theorem, then optionally emit a trace."""
    root = os.environ.get("OH_GOON_LEAN_ROOT")
    if not root:
        pytest.skip("Select the reviewed Lean 4.37.1 distribution with OH_GOON_LEAN_ROOT")
    toolchain = Path(root).resolve(strict=True)
    if sha256(spec).hexdigest() != spec_sha256:
        pytest.fail(f"{namespace} specification changed. Review the contract before replay.")
    source = tmp_path / "src"
    source.mkdir()
    (source / f"{namespace}.lean").write_bytes(spec)
    (source / f"{namespace}Proof.lean").write_bytes(proof)
    if trace is not None:
        (source / "Trace.lean").write_bytes(trace)
    (source / "Check.lean").write_text(
        f"""import {namespace}Proof
example : {namespace}.Contract := {namespace}.verified
/-- info: '{namespace}.verified' does not depend on any axioms -/
#guard_msgs in
#print axioms {namespace}.verified
""",
        encoding="utf-8",
    )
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
            for module in "$1" "${1}Proof"; do
                /lean/bin/lean -j1 -DwarningAsError=true -R /src -o "$module.olean" "/src/$module.lean"
            done
            /lean/bin/lean -j1 -DwarningAsError=true -R /src /src/Check.lean
            if test -f /src/Trace.lean; then
                /lean/bin/lean -j1 -DwarningAsError=true -R /src --run /src/Trace.lean
            fi
            """,
        "lean-replay",
        namespace,
    ]
    with TemporaryFile() as output:
        run = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=60)
        output.seek(0)
        data = output.read(65537)
        assert len(data) <= 65536, "Lean trace output exceeded 64 KiB"
        assert run.returncode == 0, data.decode(errors="replace")
        return data
