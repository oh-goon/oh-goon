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


# --- run --detach: single Runs reuse the shared systemd detachment owner ---


def _run_args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "configuration": Path("run.yml"),
        "as_json": True,
        "no_input": False,
        "yes": False,
        "fleet_run_id": None,
        "supervise_repair": None,
        "authorize_repair": False,
        "failover_provider": None,
        "_resource_handoff": None,
        "detach": True,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _fake_systemd_run(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    captured: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured.append(command)
        return type("Result", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_loop.subprocess, "run", fake_run)
    return captured


def test_run_unit_name_is_option_sensitive_and_unique() -> None:
    first = cli_loop._run_unit_name(_run_args())
    second = cli_loop._run_unit_name(_run_args())
    # Same configuration digest, distinct admission suffix.
    assert first.rsplit("-", 1)[0] == second.rsplit("-", 1)[0]
    assert first != second
    assert first.startswith("oh-goon-run-")
    assert cli_loop._run_unit_name(_run_args()).rsplit("-", 1)[0] != cli_loop._run_unit_name(
        _run_args(configuration=Path("other.yml"))
    ).rsplit("-", 1)[0]
    assert cli_loop._run_unit_name(_run_args()).rsplit("-", 1)[0] != cli_loop._run_unit_name(
        _run_args(fleet_run_id="fleet-1")
    ).rsplit("-", 1)[0]
    assert cli_loop._run_unit_name(_run_args()).rsplit("-", 1)[0] != cli_loop._run_unit_name(
        _run_args(no_input=True)
    ).rsplit("-", 1)[0]


def test_detach_run_admits_named_systemd_user_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    monkeypatch.setenv("OH_GOON_DB", "/state/runtime.sqlite")
    assert cli_loop._detach_run(_run_args(no_input=True), "/venv/bin/oh-goon") == 0
    assert len(captured) == 1
    command = captured[0]
    assert command[:2] == ["/usr/bin/systemd-run", "--user"]
    assert any(part.startswith("--unit=oh-goon-run-") for part in command)
    assert "--property=Restart=no" in command
    assert "--setenv=OH_GOON_DB=/state/runtime.sqlite" in command
    child = command[command.index("/venv/bin/oh-goon") :]
    assert child[:3] == ["/venv/bin/oh-goon", "run", "run.yml"]
    assert "--detach" not in child
    assert "--no-input" in child
    assert "--json" in child


def test_detach_run_forwards_run_options_without_detach(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    args = _run_args(
        yes=True,
        fleet_run_id="fleet-42",
        authorize_repair=True,
        failover_provider=[("codex", "review"), ("pi", "fallback")],
    )
    assert cli_loop._detach_run(args, "/venv/bin/oh-goon") == 0
    child = captured[0][captured[0].index("/venv/bin/oh-goon") :]
    assert "--yes" in child
    assert child[child.index("--fleet-run-id") + 1] == "fleet-42"
    assert "--authorize-repair" in child
    first = child.index("--failover-provider")
    assert child[first + 1] == "codex:review"
    second = child.index("--failover-provider", first + 1)
    assert child[second + 1] == "pi:fallback"
    assert "--detach" not in child


def test_detach_run_forwards_supervise_repair_in_its_original_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    # _main mirrors the campaign ID onto fleet_run_id; the child must
    # still receive exactly one identity selection, in the original form.
    args = _run_args(
        supervise_repair=["campaign-1"], fleet_run_id="campaign-1", authorize_repair=True
    )
    assert cli_loop._detach_run(args, "/venv/bin/oh-goon") == 0
    child = captured[0][captured[0].index("/venv/bin/oh-goon") :]
    assert child[child.index("--supervise-repair") + 1] == "campaign-1"
    assert "--fleet-run-id" not in child
    assert "--authorize-repair" in child
    assert "--detach" not in child


def test_detach_run_fails_closed_without_systemd_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[list[str]] = []
    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        cli_loop.subprocess,
        "run",
        lambda command, **kwargs: called.append(command),
    )
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 2
    assert called == []


def test_detach_run_forwards_only_explicit_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_systemd_run(monkeypatch)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-leak")
    monkeypatch.setenv("OH_GOON_UNRELATED", "must-not-leak")
    monkeypatch.setenv("XDG_STATE_HOME", "/state")
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 0
    forwarded = [part for part in captured[0] if part.startswith("--setenv=")]
    assert all("must-not-leak" not in part for part in forwarded)
    assert "--setenv=XDG_STATE_HOME=/state" in forwarded


def test_detach_run_rejects_unit_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **kwargs: object) -> object:
        return type("Result", (), {"returncode": 1, "stderr": "Unit already exists"})()

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(cli_loop.subprocess, "run", fake_run)
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 2


def test_detach_run_json_admission_is_one_json_value_without_success_claim(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_systemd_run(monkeypatch)
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report) == {"detached", "unit", "status_command", "logs_command"}
    assert report["detached"] is True
    assert report["unit"].startswith("oh-goon-run-")
    assert report["status_command"] == f"systemctl --user status {report['unit']}"
    assert report["logs_command"] == f"journalctl --user -u {report['unit']} -f"


def test_detach_run_text_admission_reports_unit_and_logs_without_success_claim(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_systemd_run(monkeypatch)
    assert cli_loop._detach_run(_run_args(as_json=False), "/venv/bin/oh-goon") == 0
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


# --- R03: detached admission returns a durable discovery handle ---


def _write_configuration(
    root: Path,
    *,
    source: str = "source: {kind: catalog-plan, name: python/quality}",
    target: str = "target: {repository: repository}",
    relative: Path = Path("run.yml"),
) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"version: 2\n{source}\n{target}\n", encoding="utf-8")
    return path


def _expected_repository_id(path: Path) -> str:
    from oh_goon.core.product_identity import repository_id

    return repository_id(path)


def test_detach_run_json_admission_includes_discovery_handle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _fake_systemd_run(monkeypatch)
    monkeypatch.chdir(tmp_path)
    _write_configuration(tmp_path)
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 0
    report = json.loads(capsys.readouterr().out)
    expected_repository = _expected_repository_id(tmp_path / "repository")
    assert report["repository_id"] == expected_repository
    assert report["configuration"] == "run.yml"
    # The recorded Plan identity is a fleet-plan digest written by
    # admission, so discovery scopes by repository only.
    assert "plan_id" not in report
    assert report["discovery_command"] == (
        "oh-goon runs list "
        f"--repository-id {expected_repository} --limit 1 --json"
    )
    assert report["detached"] is True
    assert report["unit"].startswith("oh-goon-run-")


def test_detach_run_text_admission_includes_discovery_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _fake_systemd_run(monkeypatch)
    monkeypatch.chdir(tmp_path)
    _write_configuration(tmp_path)
    assert cli_loop._detach_run(_run_args(as_json=False), "/venv/bin/oh-goon") == 0
    out = capsys.readouterr().out
    expected_repository = _expected_repository_id(tmp_path / "repository")
    assert (
        f"discovery: oh-goon runs list "
        f"--repository-id {expected_repository} --limit 1 --json"
    ) in out
    assert f"repository_id: {expected_repository}" in out
    assert "succeeded" not in out.lower()


def test_discovery_handle_resolves_relative_target_from_configuration_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_configuration(
        tmp_path,
        target="target: {repository: ../repository}",
        relative=Path("work/run.yml"),
    )
    handle = cli_loop._discovery_handle(_run_args(configuration=Path("work/run.yml")))
    assert handle is not None
    assert handle["repository_id"] == _expected_repository_id(tmp_path / "repository")
    assert handle["configuration"] == "work/run.yml"


def test_discovery_handle_scopes_by_repository_for_file_plans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_configuration(
        tmp_path,
        source="source: {kind: file-plan, path: plan.yml}",
        target=f"target: {{repository: {tmp_path / 'repository'}}}",
    )
    handle = cli_loop._discovery_handle(_run_args())
    assert handle is not None
    assert handle["repository_id"] == _expected_repository_id(tmp_path / "repository")
    assert handle["discovery_command"].startswith("oh-goon runs list ")


def test_discovery_handle_omitted_for_multi_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_configuration(
        tmp_path,
        target="target: {repositories: [repository-a, repository-b]}",
    )
    assert cli_loop._discovery_handle(_run_args()) is None
    # A single-repository selection yields a handle regardless of
    # source kind; discovery scopes by repository only.
    _write_configuration(tmp_path, source="source: {kind: repository-goon}")
    assert cli_loop._discovery_handle(_run_args()) is not None


def test_run_unit_names_are_unique_per_admission() -> None:
    assert cli_loop._run_unit_name(_run_args()) != cli_loop._run_unit_name(_run_args())


def test_detach_run_admission_without_discoverable_configuration_omits_handle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _fake_systemd_run(monkeypatch)
    monkeypatch.chdir(tmp_path)
    # Missing configuration: detachment still admits; the child reports.
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report) == {"detached", "unit", "status_command", "logs_command"}
    # Invalid configuration: same best-effort omission, no admission failure.
    (tmp_path / "run.yml").write_text("not: [valid\n", encoding="utf-8")
    assert cli_loop._detach_run(_run_args(), "/venv/bin/oh-goon") == 0
    report = json.loads(capsys.readouterr().out)
    assert "discovery_command" not in report


def test_run_parser_accepts_detach_defaulting_off() -> None:
    from oh_goon.cli_parser import build_parser

    parsed = build_parser().parse_args(["run", "run.yml", "--detach", "--json"])
    assert parsed.detach is True
    assert parsed.as_json is True
    assert build_parser().parse_args(["run", "run.yml"]).detach is False


def test_run_detach_dispatch_is_pre_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    from oh_goon import cli

    captured = _fake_systemd_run(monkeypatch)
    monkeypatch.setattr(cli_loop, "_oh_goon_executable", lambda: "/venv/bin/oh-goon")
    # The configuration does not exist: detachment must not load it.
    assert cli._main(["run", "missing-run.yml", "--detach", "--json"]) == 0
    child = captured[0][captured[0].index("/venv/bin/oh-goon") :]
    assert child[:3] == ["/venv/bin/oh-goon", "run", "missing-run.yml"]
    assert "--detach" not in child


def test_run_detach_dispatch_fails_closed_without_systemd_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oh_goon import cli

    monkeypatch.setattr(cli_loop.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli_loop, "_oh_goon_executable", lambda: "/venv/bin/oh-goon")
    assert cli._main(["run", "run.yml", "--detach"]) == 2
