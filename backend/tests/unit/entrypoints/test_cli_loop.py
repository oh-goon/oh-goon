from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path

import pytest

import oh_goon.cli_loop as cli_loop


def _args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "configuration": Path("run.yml"),
        "verify_step": "verify-retry.run",
        "outer_seconds": 7200.0,
        "inner_seconds": 360.0,
        "as_json": True,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_loop_unit_name_is_deterministic() -> None:
    assert cli_loop._loop_unit_name(_args()) == cli_loop._loop_unit_name(_args())
    assert cli_loop._loop_unit_name(_args()) != cli_loop._loop_unit_name(_args(inner_seconds=60.0))


def test_detach_admits_named_systemd_user_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured.append(command)
        return type("Result", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_loop.subprocess, "run", fake_run)
    monkeypatch.setenv("OH_GOON_DB", "/state/runtime.sqlite")
    assert cli_loop._detach_loop_verify(_args(detach=True), "/venv/bin/oh-goon") == 0
    assert len(captured) == 1
    command = captured[0]
    assert command[:2] == ["/usr/bin/systemd-run", "--user"]
    assert any(part.startswith("--unit=oh-goon-loop-") for part in command)
    assert "--property=Restart=no" in command
    assert "--setenv=OH_GOON_DB=/state/runtime.sqlite" in command
    child = command[command.index("/venv/bin/oh-goon") :]
    assert child[:3] == ["/venv/bin/oh-goon", "loop", "verify"]
    assert "--detach" not in child
    assert "--json" in child


def test_detach_fails_closed_without_systemd_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: None)
    assert cli_loop._detach_loop_verify(_args(detach=True), "/venv/bin/oh-goon") == 2


def test_detach_forwards_only_explicit_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured.append(command)
        return type("Result", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_loop.subprocess, "run", fake_run)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-leak")
    monkeypatch.setenv("OH_GOON_UNRELATED", "must-not-leak")
    monkeypatch.setenv("XDG_STATE_HOME", "/state")
    assert cli_loop._detach_loop_verify(_args(detach=True), "/venv/bin/oh-goon") == 0
    forwarded = [part for part in captured[0] if part.startswith("--setenv=")]
    assert all("must-not-leak" not in part for part in forwarded)
    assert "--setenv=XDG_STATE_HOME=/state" in forwarded


def test_detach_json_admission_is_one_json_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_run(command: list[str], **kwargs: object) -> object:
        return type("Result", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_loop.subprocess, "run", fake_run)
    assert cli_loop._detach_loop_verify(_args(detach=True), "/venv/bin/oh-goon") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["detached"] is True
    assert report["unit"].startswith("oh-goon-loop-")


def test_run_once_signal_death_is_interrupted_not_error(tmp_path: Path) -> None:
    fake = tmp_path / "self-kill"
    fake.write_text(
        f"#!{sys.executable}\nimport os, signal; os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    fake.chmod(0o755)
    outcome = cli_loop._run_once(str(fake), Path("run.yml"), timeout=10.0)
    assert outcome["status"] == "interrupted"
    assert outcome["signal"] == signal.SIGKILL


def test_detach_rejects_unit_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **kwargs: object) -> object:
        return type("Result", (), {"returncode": 1, "stderr": "Unit already exists"})()

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_loop.subprocess, "run", fake_run)
    assert cli_loop._detach_loop_verify(_args(detach=True), "/venv/bin/oh-goon") == 2


def test_run_once_timeout_kills_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child-survived"
    child = tmp_path / "child.py"
    child.write_text(f"import time\ntime.sleep(3)\nopen({str(marker)!r}, 'w').write('x')\n")
    fake = tmp_path / "fake-oh-goon"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, time\n"
        f"subprocess.Popen([{sys.executable!r}, {str(child)!r}])\n"
        "time.sleep(30)\n"
    )
    fake.chmod(0o755)
    outcome = cli_loop._run_once(str(fake), Path("run.yml"), timeout=1.0)
    assert outcome == {"status": "timeout", "fleet_run_id": None}
    time.sleep(4)
    assert not marker.exists(), "child process survived the group kill"


def test_rejected_admission_stops_loop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli_loop, "_oh_goon_executable", lambda: "oh-goon")
    monkeypatch.setattr(
        cli_loop,
        "_run_once",
        lambda *a, **k: {"status": "error", "fleet_run_id": None, "stderr": "rejected"},
    )
    assert cli_loop.run_loop_verify_command(_args()) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["action"] == "stop_incomplete"
    assert report["reason"] == "admission_rejected"
    assert report["iterations"] == []


def test_scope_change_after_iteration_reports_bound_scope_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli_loop, "_oh_goon_executable", lambda: "oh-goon")
    calls = {"count": 0}

    def fake_run_once(*a: object, **k: object) -> dict[str, object]:
        calls["count"] += 1
        if calls["count"] == 1:
            return {"status": "ok", "fleet_run_id": "fleet-1"}
        return {"status": "error", "fleet_run_id": None, "stderr": "goons_changed"}

    monkeypatch.setattr(cli_loop, "_run_once", fake_run_once)
    monkeypatch.setattr(cli_loop, "_verify_step_passed", lambda *a, **k: False)
    assert cli_loop.run_loop_verify_command(_args()) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["action"] == "stop_incomplete"
    assert report["reason"] == "bound_scope_changed"
    assert len(report["iterations"]) == 1


def test_passing_verify_ends_loop_with_single_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli_loop, "_oh_goon_executable", lambda: "oh-goon")
    monkeypatch.setattr(
        cli_loop,
        "_run_once",
        lambda *a, **k: {"status": "ok", "fleet_run_id": "fleet-1"},
    )
    monkeypatch.setattr(cli_loop, "_verify_step_passed", lambda *a, **k: True)
    assert cli_loop.run_loop_verify_command(_args()) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["action"] == "pass"
    assert report["iterations"][0]["fleet_run_id"] == "fleet-1"
    assert report["iterations"][0]["verify_passed"] is True


def test_final_scope_loop_requires_explicit_authorization() -> None:
    assert cli_loop.run_loop_verify_command(_args(scope="final")) == 2


def test_final_scope_loop_with_authorization_passes_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli_loop, "_oh_goon_executable", lambda: "/bin/true")
    monkeypatch.setattr(
        cli_loop, "_run_once", lambda *a, **k: {"status": "error", "fleet_run_id": None}
    )
    assert (
        cli_loop.run_loop_verify_command(
            _args(scope="final", allow_final_qualification=True, as_json=False)
        )
        == 2
    )
    assert "requires --allow-final-qualification" not in capsys.readouterr().err
