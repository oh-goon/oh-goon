"""Opt-in TLC exploration of the Fleet custody model and its controls."""

from __future__ import annotations

import os
import shutil
import subprocess
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryFile

import pytest

ROOT = Path(__file__).resolve().parents[4]
TLC_SHA256 = "b6cd3c359d6b9f5ee8af6699fb8e0e87606cbbff644954fbe79fd8f4b68da6f7"
MODEL_SHA256 = "c12bf0666a447cc9075323a39385c988a30245438cb0f9d4fc467dabb3cb0587"
CONFIG_SHA256 = "1db6167fe8988faa8475e4c546f2fb2e27f4a347405aabbc5e20dac25a3e8459"


@pytest.mark.certification
@pytest.mark.no_resume
@pytest.mark.process
def test_worker_custody_interleavings(tmp_path: Path) -> None:
    selection = os.environ.get("OH_GOON_TLC_ROOT")
    if not selection:
        pytest.skip("Select the reviewed JRE and tla2tools.jar with OH_GOON_TLC_ROOT")
    tools = Path(selection).resolve(strict=True)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    jar = inputs / "tla2tools.jar"
    shutil.copyfile(tools / jar.name, jar)
    with jar.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == TLC_SHA256
    model = (ROOT / "backend/tests/fixtures/worker_custody/FleetCustody.tla").read_bytes()
    base = (ROOT / "backend/tests/fixtures/worker_custody/FleetCustody.cfg").read_bytes()
    assert sha256(model).hexdigest() == MODEL_SHA256
    assert sha256(base).hexdigest() == CONFIG_SHA256
    (inputs / "FleetCustody.tla").write_bytes(model)
    config = tmp_path / "FleetCustody.cfg"
    # TLC's state graph and generated files live only in the private tmpfs.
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
        tools / "jre",
        "/jre",
        "--ro-bind",
        inputs,
        "/model",
        "--ro-bind",
        config,
        "/FleetCustody.cfg",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--chdir",
        "/tmp",
        "--",
        "/jre/bin/java",
        "-Xmx256m",
        "-XX:ActiveProcessorCount=2",
        "-XX:+UseParallelGC",
        "-cp",
        "/model/tla2tools.jar",
        "tlc2.TLC",
        "-workers",
        "1",
        "-fp",
        "0",
        "-seed",
        "1",
        "-tool",
        "-noGenerateSpecTE",
        "-metadir",
        "/tmp/states",
        "-config",
        "/FleetCustody.cfg",
        "/model/FleetCustody.tla",
    ]
    # Check the unmodified model first. Each control starts with a fresh graph.
    for control, violation in [
        ("", None),
        # Each false invariant asks TLC for a witness that this state is reachable.
        ("INVARIANT NoOverlap", "NoOverlap"),
        ("INVARIANT NoTakeover", "NoTakeover"),
        ("INVARIANT NoReadback", "NoReadback"),
        # Each substitution must violate the intended safety property.
        ("CONSTANT Claimable <- StaleClaim", "Exclusive"),
        ("CONSTANT Uncancelled <- IgnoreCancel", "CancellationFence"),
        ("CONSTANT Recoverable <- LiveRecovery", "RecoveryOnly"),
        ("CONSTANT Recoverable <- StaleRecovery", "Exclusive"),
        ("CONSTANT CanRelease <- EarlyRelease", "RetainUntilClosed"),
        ("CONSTANT Resolve <- BlindReplay", "SingleSettlement"),
    ]:
        config.write_bytes(base + (f"{control}\n".encode() if control else b""))
        _check_tlc(command, violation)


def _check_tlc(command: list[str | Path], violation: str | None) -> None:
    with TemporaryFile() as log:
        process = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=60)
        log.seek(0)
        raw = log.read(65537)
        assert len(raw) <= 65536, "TLC diagnostic exceeded the capture limit"
        output = raw.decode("utf-8")
    # TLC 1.8.0 tool messages distinguish temporal completion and success from
    # invariant violations with a trace. A setup or parsing error must fail.
    if violation is None:
        assert process.returncode == 0, output
        assert "@!@!@ENDMSG 2267 " in output, output
        assert "@!@!@ENDMSG 2193 " in output, output
    else:
        assert process.returncode == 12, output
        assert f"@!@!@STARTMSG 2110:1 @!@!@\nInvariant {violation} is violated." in output, output
        assert "@!@!@ENDMSG 2217 " in output, output
