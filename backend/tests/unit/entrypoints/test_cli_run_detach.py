from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import oh_goon.cli_run_detach as cli_run_detach
from oh_goon import cli


def _fake_systemd_run(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    captured: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured.append(command)
        return type("Result", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(cli_run_detach.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_run_detach.subprocess, "run", fake_run)
    return captured


def test_detach_keeps_exact_selection_and_never_promises_a_new_milestone_run(monkeypatch, capsys):
    captured = _fake_systemd_run(monkeypatch)
    options = [
        "run",
        "--phase=P1",
        "--authorize-repair",
        "--implementation-plan",
        "scope plan.yml",
        "--allow-final-qualification",
        "--json",
        "--",
        "--detach",
    ]
    assert cli._main(["run", "--detach", *options[1:]]) == 0
    assert captured[0][captured[0].index(sys.executable) :] == [
        sys.executable,
        "-I",
        "-m",
        "oh_goon",
        *options,
    ]
    report = json.loads(capsys.readouterr().out)
    assert report["detached"] is True
    assert "fleet_run_id" not in report and "observe_command" not in report


def test_detach_run_admits_named_systemd_user_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    monkeypatch.setenv("OH_GOON_DB", "/state/runtime.sqlite")
    assert cli._main(["run", "run.yml", "--detach", "--json", "--no-input"]) == 0
    assert len(captured) == 1
    command = captured[0]
    assert command[:2] == ["/usr/bin/systemd-run", "--user"]
    assert any(part.startswith("--unit=oh-goon-run-") for part in command)
    assert "--property=Restart=no" in command
    assert "--setenv=OH_GOON_DB=/state/runtime.sqlite" in command
    child = command[command.index("oh_goon") :]
    assert child[:3] == ["oh_goon", "run", "run.yml"]
    assert "--detach" not in child
    assert "--no-input" in child
    assert "--json" in child


def test_detach_run_forwards_run_options_without_detach(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    assert (
        cli._main(
            [
                "run",
                "run.yml",
                "--detach",
                "--yes",
                "--fleet-run-id",
                "fleet-42",
                "--authorize-repair",
            ]
        )
        == 0
    )
    child = captured[0][captured[0].index("oh_goon") :]
    assert "--yes" in child
    assert child[child.index("--fleet-run-id") + 1] == "fleet-42"
    assert "--authorize-repair" in child
    assert "--detach" not in child


def test_detach_run_forwards_supervise_repair_in_its_original_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    # _main mirrors the campaign ID onto fleet_run_id; the child must
    # still receive exactly one identity selection, in the original form.
    assert (
        cli._main(
            [
                "run",
                "run.yml",
                "--detach",
                "--supervise-repair",
                "campaign-1",
                "--authorize-repair",
                "--failover-provider",
                "codex:review",
                "--failover-provider",
                "pi:fallback",
            ]
        )
        == 0
    )
    child = captured[0][captured[0].index("oh_goon") :]
    assert child[-4:] == [
        "--failover-provider",
        "codex:review",
        "--failover-provider",
        "pi:fallback",
    ]
    assert child[child.index("--supervise-repair") + 1] == "campaign-1"
    assert "--fleet-run-id" not in child
    assert "--authorize-repair" in child
    assert "--detach" not in child


def test_detach_run_fails_closed_without_systemd_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[list[str]] = []
    monkeypatch.setattr(cli_run_detach.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        cli_run_detach.subprocess,
        "run",
        lambda command, **kwargs: called.append(command),
    )
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 2
    assert called == []


def test_detach_run_forwards_only_explicit_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-leak")
    monkeypatch.setenv("OH_GOON_UNRELATED", "must-not-leak")
    monkeypatch.setenv("XDG_STATE_HOME", "/state")
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 0
    forwarded = [part for part in captured[0] if part.startswith("--setenv=")]
    assert all("must-not-leak" not in part for part in forwarded)
    assert "--setenv=XDG_STATE_HOME=/state" in forwarded


def test_detach_run_rejects_unit_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **kwargs: object) -> object:
        return type("Result", (), {"returncode": 1, "stderr": "Unit already exists"})()

    monkeypatch.setattr(cli_run_detach.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_run_detach.subprocess, "run", fake_run)
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 2


def test_detach_run_json_admission_is_one_json_value_without_success_claim(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_systemd_run(monkeypatch)
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report) == {
        "detached",
        "unit",
        "status_command",
        "logs_command",
        "fleet_run_id",
        "observe_command",
    }
    assert report["detached"] is True
    assert report["unit"].startswith("oh-goon-run-")
    assert report["status_command"] == f"systemctl --user status {report['unit']}"
    assert report["logs_command"] == f"journalctl --user -u {report['unit']} -f"


def test_detach_run_text_admission_reports_unit_and_logs_without_success_claim(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_systemd_run(monkeypatch)
    assert cli._main(["run", "run.yml", "--detach"]) == 0
    out = capsys.readouterr().out
    unit = next(
        line.split(": ", 1)[1].split(" ")[0]
        for line in out.splitlines()
        if line.startswith("service admitted: ")
    )
    assert f"service admitted: {unit}" in out
    assert f"status: systemctl --user status {unit}" in out
    assert f"logs: journalctl --user -u {unit} -f" in out
    assert "succeeded" not in out.lower()
    assert "passed" not in out.lower()


def test_detach_run_json_admission_returns_allocated_identity(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["detached"] is True
    assert report["unit"].startswith("oh-goon-run-")
    run_id = report["fleet_run_id"]
    assert run_id.startswith("fleet-")
    assert report["observe_command"] == f"oh-goon runs timeline {run_id} --follow"
    # The child is handed the exact allocated identity.
    child = captured[0][captured[0].index("oh_goon") :]
    assert child[:3] == ["oh_goon", "run", "run.yml"]
    assert "--fleet-run-id" in child
    assert child[child.index("--fleet-run-id") + 1] == run_id


def test_detach_run_preserves_caller_supplied_identity(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_systemd_run(monkeypatch)
    assert (
        cli._main(["run", "run.yml", "--detach", "--json", "--fleet-run-id", "fleet-caller"]) == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["fleet_run_id"] == "fleet-caller"


def test_detach_run_allocations_are_unique(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_systemd_run(monkeypatch)
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert cli._main(["run", "run.yml", "--detach", "--json"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert first["fleet_run_id"] != second["fleet_run_id"]
    assert first["unit"] != second["unit"]
    assert first["unit"].rsplit("-", 1)[0] == second["unit"].rsplit("-", 1)[0]
    assert cli._main(["run", "run.yml", "--detach", "--json", "--no-input"]) == 0
    changed = json.loads(capsys.readouterr().out)
    assert first["unit"].rsplit("-", 1)[0] != changed["unit"].rsplit("-", 1)[0]


def test_detach_run_text_admission_reports_identity(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _fake_systemd_run(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert cli._main(["run", "run.yml", "--detach"]) == 0
    out = capsys.readouterr().out
    run_id = next(
        line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("fleet_run_id: ")
    )
    assert run_id.startswith("fleet-")
    assert f"observe: oh-goon runs timeline {run_id} --follow" in out
    assert "succeeded" not in out.lower()


def test_run_parser_accepts_detach_defaulting_off() -> None:
    from oh_goon.cli_parser import build_parser

    parsed = build_parser().parse_args(["run", "run.yml", "--detach", "--json"])
    assert parsed.detach is True
    assert parsed.as_json is True
    assert build_parser().parse_args(["run", "run.yml"]).detach is False


def test_run_detach_dispatch_is_pre_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _fake_systemd_run(monkeypatch)
    # The configuration does not exist: detachment must not load it.
    assert cli._main(["run", "missing-run.yml", "--detach", "--json"]) == 0
    child = captured[0][captured[0].index("oh_goon") :]
    assert child[:3] == ["oh_goon", "run", "missing-run.yml"]
    assert "--detach" not in child


def test_run_detach_dispatch_fails_closed_without_systemd_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_run_detach.shutil, "which", lambda name: None)
    assert cli._main(["run", "run.yml", "--detach"]) == 2
