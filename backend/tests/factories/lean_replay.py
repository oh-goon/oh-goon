"""Isolated replay for reviewed Lean contracts. Never load a candidate project."""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass, field
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

import pytest


@dataclass(frozen=True)
class LeanContract:
    namespace: str
    spec: bytes
    spec_sha256: str
    proof: bytes

    def __post_init__(self) -> None:
        name = self.namespace
        if not name.isascii() or not name.isidentifier():
            raise ValueError("Expected one Lean module name")
        if sha256(self.spec).hexdigest() != self.spec_sha256:
            raise ValueError(f"{name} specification changed. Review the contract before replay.")


@dataclass(frozen=True)
class LeanReplay:
    """Trusted request. Keep exact immutable inputs in memory for the life of this test."""

    contracts: tuple[LeanContract, ...]
    trace: bytes
    expected_trace: bytes
    challenges: tuple[bytes, ...] = field(init=False)
    compiler_commit: str = "6be762c4573d467cf3159beda61a8e74cc269a36"
    checker_sha256: str = "437c52be453b0bd769f2c9f852f4a8f1668888a8e7c50b063722e534c5993dd0"
    compiler_flags: tuple[str, ...] = ("-j1", "-DwarningAsError=true", "-R", "/src")
    checker_flags: tuple[str, ...] = ("--fresh", "--verbose")

    def __post_init__(self) -> None:
        names = [c.namespace for c in self.contracts]
        modules = [
            *names,
            *(name + "Proof" for name in names),
            *("Check" + name for name in names),
            "Trace",
        ]
        if not names or len(set(modules)) != len(modules):
            raise ValueError("A replay needs distinct specification, proof and check modules")
        # Check each obligation before later proofs can contribute declarations.
        # Audit the complete term elaborated at the required type.
        previous = ""
        challenges = []
        for name in names:
            challenge = f"""{previous}import {name}Proof
theorem Checked{name} : {name}.Contract := {name}.verified
/-- info: 'Checked{name}' does not depend on any axioms -/
#guard_msgs in
#print axioms Checked{name}
"""
            challenges.append(challenge.encode())
            previous = f"import Check{name}\n"
        object.__setattr__(self, "challenges", tuple(challenges))


@dataclass(frozen=True)
class LeanReceipt:
    """Result held by the trusted process. Never deserialize a candidate's receipt."""

    request: LeanReplay

    def require_current(self, expected: LeanReplay) -> None:
        if self.request != expected:
            raise ValueError("Stale Lean result for a different replay")


def _invoke(command: list[str | Path], stage: str, *, timeout: int = 60) -> bytes:
    with TemporaryFile() as output:
        run = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        output.seek(0)
        data = output.read(65537)
    if len(data) > 65536:
        raise AssertionError(f"{stage} output exceeded 64 KiB")
    if run.returncode:
        raise AssertionError(f"{stage} failed ({run.returncode})\n{data.decode(errors='replace')}")
    return data


def replay_lean_contracts(tmp_path: Path, request: LeanReplay) -> LeanReceipt:
    """Build frozen sources in dependency order, then check each theorem and its imports."""
    root = os.environ.get("OH_GOON_LEAN_ROOT")
    if not root:
        pytest.skip("Select the reviewed Lean 4.37.1 distribution with OH_GOON_LEAN_ROOT")
    toolchain = Path(root).resolve(strict=True)
    checker = toolchain / "bin/leanchecker"
    with checker.open("rb") as binary:
        if file_digest(binary, "sha256").hexdigest() != request.checker_sha256:
            raise ValueError("Unexpected leanchecker binary")
    sandbox: list[str | Path] = [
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
        toolchain / "bin/lean",
        "/lean/bin/lean",
        "--ro-bind",
        checker,
        "/lean/bin/leanchecker",
        "--ro-bind",
        toolchain / "lib",
        "/lean/lib",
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
        "--setenv",
        "LEAN_SYSROOT",
        "/lean",
    ]
    lean = "/lean/bin/lean"
    commit = _invoke([*sandbox, "--", lean, "--githash"], "Lean identity")
    if commit.strip() != request.compiler_commit.encode():
        raise ValueError("Unexpected Lean compiler commit")

    with TemporaryDirectory(dir=tmp_path) as directory:
        work = Path(directory)

        def compile_module(name: str, data: bytes) -> None:
            # Give each compiler only its own output directory. Expose one regular
            # module to subsequent invocations, never the whole writable directory.
            source = work / f"{name}.lean"
            source.write_bytes(data)
            output = work / name
            output.mkdir()
            module = output / f"{name}.olean"
            diagnostics = _invoke(
                [
                    *sandbox,
                    "--ro-bind",
                    source,
                    f"/src/{source.name}",
                    "--bind",
                    output,
                    "/out",
                    "--",
                    lean,
                    *request.compiler_flags,
                    "-o",
                    f"/out/{module.name}",
                    f"/src/{source.name}",
                ],
                name,
            )
            if diagnostics:
                raise AssertionError(
                    f"Unexpected diagnostics from {name}\n{diagnostics.decode(errors='replace')}"
                )
            if not stat.S_ISREG(module.lstat().st_mode):
                raise ValueError(f"Expected a regular {module.name}")
            sandbox.extend(("--ro-bind", module, f"/build/{module.name}"))

        for contract in request.contracts:
            compile_module(contract.namespace, contract.spec)
        # Predictions and positive witnesses depend only on trusted definitions.
        trace_source = work / "Trace.lean"
        trace_source.write_bytes(request.trace)
        trace = _invoke(
            [
                *sandbox,
                "--ro-bind",
                trace_source,
                "/src/Trace.lean",
                "--",
                lean,
                *request.compiler_flags,
                "--run",
                "/src/Trace.lean",
            ],
            "Trace",
        )
        if trace != request.expected_trace:
            raise AssertionError(
                f"Trace differs from frozen predictions\n{trace.decode(errors='replace')}"
            )
        for contract, challenge in zip(request.contracts, request.challenges, strict=True):
            compile_module(contract.namespace + "Proof", contract.proof)
            compile_module("Check" + contract.namespace, challenge)
        # Replay the full import closure once, even when two proofs share dependencies.
        target = "Check" + request.contracts[-1].namespace
        report = _invoke(
            [
                *sandbox,
                "--",
                "/lean/bin/leanchecker",
                *request.checker_flags,
                target,
            ],
            "leanchecker",
            timeout=180,
        )
        if report != f"replaying {target} with --fresh\n".encode():
            raise AssertionError("Missing positive leanchecker replay")
        return LeanReceipt(request)
