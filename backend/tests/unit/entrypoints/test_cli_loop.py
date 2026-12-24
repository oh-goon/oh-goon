from __future__ import annotations

import argparse
import json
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
