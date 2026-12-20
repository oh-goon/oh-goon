"""Isolated replay for reviewed Lean contracts. No checkout or prebuilt project modules."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile

import pytest


@dataclass(frozen=True)
class LeanContract:
    namespace: str
    spec: bytes
    spec_sha256: str
    proof: bytes


def replay_lean_contracts(
    tmp_path: Path,
    first: LeanContract,
    *following: LeanContract,
    trace: bytes | None = None,
) -> bytes:
    """Verify each pinned contract in dependency order before emitting a trace."""
    root = os.environ.get("OH_GOON_LEAN_ROOT")
    if not root:
        pytest.skip("Select the reviewed Lean 4.37.1 distribution with OH_GOON_LEAN_ROOT")
    toolchain = Path(root).resolve(strict=True)
    source = tmp_path / "src"
    source.mkdir()
    contracts = (first, *following)
    for contract in contracts:
        namespace = contract.namespace
        if sha256(contract.spec).hexdigest() != contract.spec_sha256:
            pytest.fail(f"{namespace} specification changed. Review the contract before replay.")
        (source / f"{namespace}.lean").write_bytes(contract.spec)
        (source / f"{namespace}Proof.lean").write_bytes(contract.proof)
        (source / f"Check{namespace}.lean").write_text(
            f"""import {namespace}Proof
example : {namespace}.Contract := {namespace}.verified
/-- info: '{namespace}.verified' does not depend on any axioms -/
#guard_msgs in
#print axioms {namespace}.verified
""",
            encoding="utf-8",
        )
    if trace is not None:
        (source / "Trace.lean").write_bytes(trace)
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
            for name in "$@"; do
                for module in "$name" "${name}Proof"; do
                    /lean/bin/lean -j1 -DwarningAsError=true -R /src -o "$module.olean" "/src/$module.lean"
                done
                /lean/bin/lean -j1 -DwarningAsError=true -R /src "/src/Check$name.lean"
            done
            if test -f /src/Trace.lean; then
                /lean/bin/lean -j1 -DwarningAsError=true -R /src --run /src/Trace.lean
            fi
            """,
        "lean-replay",
        *(contract.namespace for contract in contracts),
    ]
    with TemporaryFile() as output:
        run = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=60)
        output.seek(0)
        data = output.read(65537)
        assert len(data) <= 65536, "Lean trace output exceeded 64 KiB"
        assert run.returncode == 0, data.decode(errors="replace")
        return data
