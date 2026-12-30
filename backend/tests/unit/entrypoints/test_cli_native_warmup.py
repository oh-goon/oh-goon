from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from oh_goon.cli import main


def _fake_executable(root: Path, name: str, output: str) -> Path:
    path = root / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\nprint({output!r})\n")
    path.chmod(0o755)
    return path


def _isolate_default_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the host's real providers catalog out of no-``--config`` warmup."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))


def test_warmup_reports_present_missing_and_bubblewrap_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    _fake_executable(tmp_path, "bwrap", "bubblewrap 0.11.2\n--overlay-src SRC")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)

    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == "oh-goon.native-agent-warmup/v1"
    assert report["execution_admitted"] is False
    assert report["qualification"] == "NOT_QUALIFIED"
    assert report["bubblewrap"]["overlay_supported"] is True
    assert report["harnesses"]["opencode"]["status"] == "present"
    assert report["harnesses"]["opencode"]["version"] == "2.4.3"
    assert report["harnesses"]["codex"]["status"] == "missing"
    assert report["harnesses"]["pi"]["status"] == "missing"


def test_warmup_lists_catalog_profiles_without_admitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    executable = _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "providers": {
                    "direct": {
                        "api": "openai-chat-completions",
                        "base_url": "https://models.example/v1",
                    }
                },
                "models": {"glimmer": {"provider": "direct", "model": "test-model-1"}},
                "native_agents": {"opencode": {"executable": str(executable)}},
                "native_profiles": {
                    "opencode-local": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "inference_profile": "glimmer",
                    }
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))

    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    entry = report["harnesses"]["opencode"]
    assert entry["status"] == "present"
    assert entry["executable"] == str(executable)
    assert entry["profiles"] == [
        {
            "name": "opencode-local",
            "backend": "bubblewrap",
            "inference_profile": "glimmer",
            "auth": {
                "kind": "inference",
                "owner": "managed_provider",
                "authentication": "unverified",
                "model": "glimmer",
                "credential": {"kind": "none", "reference": None, "present": True},
            },
        }
    ]
    assert report["bubblewrap"]["executable"] is None
    assert report["defaults"]["default_model"] is None
    assert report["hardware"]["cpu_count"] is not None


def test_warmup_next_step_recommends_setup_command_for_unconfigured_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    executable = _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)

    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["opencode"]["next_step"].startswith(
        "oh-goon agent setup opencode --config "
    )
    assert "--inference-profile" not in report["harnesses"]["opencode"]["next_step"]
    assert str(executable) in report["harnesses"]["opencode"]["next_step"]
    assert report["harnesses"]["codex"]["next_step"].startswith("Install codex")


def test_warmup_next_step_for_configured_harness_asks_to_qualify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "native_profiles": {
                    "opencode-local": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                    }
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))

    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "qualify" in report["harnesses"]["opencode"]["next_step"]


def test_warmup_reports_service_version_qualification_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "codex", "codex-cli 0.172.0")
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)

    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["codex"]["service_version_qualified"] is True
    # Managed/bubblewrap OpenCode runs do not enforce the 2.1.2 service
    # pin, but warmup still reports the pin honestly.
    assert report["harnesses"]["opencode"]["service_version_qualified"] is False
    assert report["harnesses"]["pi"]["service_version_qualified"] is None


def test_warmup_ready_without_overlay_for_bubblewrap_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    _fake_executable(tmp_path, "bwrap", "bubblewrap 0.11.2\n--overlay-src SRC")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "providers": {
                    "direct": {
                        "api": "openai-chat-completions",
                        "base_url": "https://models.example/v1",
                    }
                },
                "models": {"glimmer": {"provider": "direct", "model": "test-model-1"}},
                "native_profiles": {
                    "opencode-local": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "inference_profile": "glimmer",
                    }
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["opencode"]["ready"] is True
    assert report["harnesses"]["opencode"]["ready_profiles"] == ["opencode-local"]

    # Same catalog, but bwrap without --overlay-src: still ready; the
    # isolation owner binds a private copy in attempt scratch instead.
    (tmp_path / "bin" / "bwrap").write_text(f"#!{sys.executable}\nprint('bubblewrap 0.9.0')\n")
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["opencode"]["ready"] is True
    assert report["harnesses"]["opencode"]["ready_profiles"] == ["opencode-local"]
    assert report["bubblewrap"]["overlay_supported"] is False


def test_warmup_not_ready_without_native_home_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "codex", "codex-cli 0.172.0")
    home = tmp_path / "native-home"
    home.mkdir()
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "native_profiles": {
                    "signed-in": {
                        "backend": "local",
                        "allowed_agents": ["codex"],
                        "codex_login": {
                            "home": str(home),
                            "model": "chosen-native-model",
                            "reasoning_effort": "low",
                        },
                    }
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["codex"]["ready"] is False
    (home / "auth.json").write_text("CANARY")
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["codex"]["ready"] is True


def test_warmup_blockers_name_missing_executable_and_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["codex"]["modes"] == ["managed", "codex-login", "codex-service"]
    for harness in ("opencode", "pi"):
        assert report["harnesses"][harness]["modes"] == ["native", "managed"]
    assert report["harnesses"]["codex"]["blockers"] == ["codex executable not found"]
    assert report["harnesses"]["codex"]["ready"] is False


def test_warmup_blockers_name_auth_gaps_without_overlay_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    _fake_executable(tmp_path, "codex", "codex-cli 0.172.0")
    _fake_executable(tmp_path, "bwrap", "bubblewrap 0.9.0")
    home = tmp_path / "native-home"
    home.mkdir()
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "native_profiles": {
                    "opencode-local": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                    },
                    "codex-signed": {
                        "backend": "local",
                        "allowed_agents": ["codex"],
                        "codex_login": {
                            "home": str(home),
                            "model": "chosen-native-model",
                            "reasoning_effort": "low",
                        },
                    },
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    # Missing --overlay-src is a reported capability, not a blocker.
    assert report["harnesses"]["opencode"]["blockers"] == []
    assert report["harnesses"]["codex"]["blockers"] == ["profile codex-signed auth.json missing"]


def test_warmup_reports_loaded_hashmarks_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from oh_goon.integrations.hashmarks import loaded_hashmarks_version

    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["hashmarks"]["status"] == "loaded"
    assert report["hashmarks"]["version"] == loaded_hashmarks_version()
    assert report["hashmarks"]["producer_identity"].startswith("sha256:")
    assert report["hashmarks"]["daemon"]["status"] in {"running", "unavailable"}
    assert "codemap" in report["hashmarks"]
    if report["hashmarks"]["daemon"]["status"] == "running":
        assert report["hashmarks"]["missing_capabilities"] == []
    else:
        assert "find" in report["hashmarks"]["missing_capabilities"]
        assert "daemon start" in report["hashmarks"]["next_step"]


def test_warmup_hashmarks_daemon_down_lists_missing_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["hashmarks"]["status"] == "loaded"
    assert report["hashmarks"]["daemon"] == {"status": "unavailable"}
    assert report["hashmarks"]["codemap"] == "local-fallback"
    assert report["hashmarks"]["missing_capabilities"] == [
        "find",
        "refs",
        "affected",
        "tests",
        "verification-relevance",
        "map",
    ]


def test_warmup_hashmarks_daemon_nonzero_is_not_running_not_parse_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = tmp_path / "bin" / "hashmarks"
    fake.parent.mkdir(parents=True)
    fake.write_text(f"#!{sys.executable}\nimport sys; sys.exit(1)\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["hashmarks"]["daemon"] == {
        "status": "unavailable",
        "error": "daemon not running",
    }
    assert report["hashmarks"]["codemap"] == "local-fallback"


def test_warmup_decision_prefers_version_qualified_harness() -> None:
    from oh_goon.cli_agent_providers import _warmup_decision

    harnesses = {
        "codex": {
            "status": "present",
            "profiles": [],
            "ready": False,
            "service_version_qualified": False,
            "next_step": "oh-goon agent setup codex",
            "blockers": ["no profile configured"],
        },
        "opencode": {
            "status": "present",
            "profiles": [],
            "ready": False,
            "service_version_qualified": True,
            "next_step": "oh-goon agent setup opencode",
            "blockers": ["no profile configured"],
        },
    }
    decision = _warmup_decision(harnesses, {"default_native_profile": None})
    assert decision["action"] == "setup"
    assert decision["harness"] == "opencode"


def test_doctor_native_includes_warmup_without_admitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    assert main(["doctor", "--native", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == "tools+native"
    assert report["native_agents"]["harnesses"]["opencode"]["status"] == "present"
    assert report["native_agents"]["hashmarks"]["status"] == "loaded"
    assert report["native_agents"]["execution_admitted"] is False


def test_warmup_decision_prefers_ready_profile_and_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    _fake_executable(tmp_path, "bwrap", "bubblewrap 0.11.2\n--overlay-src SRC")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "default_native_profile": "opencode-local",
                "providers": {
                    "direct": {
                        "api": "openai-chat-completions",
                        "base_url": "https://models.example/v1",
                    }
                },
                "models": {"glimmer": {"provider": "direct", "model": "test-model-1"}},
                "native_profiles": {
                    "opencode-local": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "inference_profile": "glimmer",
                    }
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["decision"] == {
        "action": "run",
        "harness": "opencode",
        "profile": "opencode-local",
        "command": "oh-goon run <run.yml> (native profile opencode-local)",
        "blockers": [],
    }


def test_warmup_decision_setup_and_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    _isolate_default_catalog(tmp_path, monkeypatch)
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["decision"]["action"] == "setup"
    assert report["decision"]["harness"] == "opencode"
    assert "--mode native" in report["decision"]["command"]
    assert "oh-goon agent setup opencode" in report["decision"]["command"]

    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["decision"]["action"] == "install"
    assert report["decision"]["harness"] is None


def test_doctor_all_reports_read_only_state_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state_root = tmp_path / "state-root"
    state_root.mkdir()
    state_root.chmod(0o555)
    try:
        monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
        monkeypatch.setenv("OH_GOON_DB", str(state_root / "runtime.sqlite"))
        assert main(["doctor", "--all", "--json"]) == 2
        report = json.loads(capsys.readouterr().out)
        assert report["state"]["writable"] is False
        assert report["status"] == "setup_required"
    finally:
        state_root.chmod(0o755)


def test_repair_budget_rejects_step_deadline_above_campaign_deadline() -> None:
    from pydantic import ValidationError

    from oh_goon.core.models.agent_repair import AgentRepairBudget

    with pytest.raises(ValidationError, match="must not exceed"):
        AgentRepairBudget(max_attempts=1, timeout_seconds=60.0, step_timeout_seconds=3600.0)
    AgentRepairBudget(max_attempts=1, timeout_seconds=3600.0, step_timeout_seconds=3600.0)


def test_repair_budget_reserves_must_fit_inside_campaign_deadline() -> None:
    from pydantic import ValidationError

    from oh_goon.core.models.agent_repair import AgentRepairBudget

    with pytest.raises(ValidationError, match="reserves"):
        AgentRepairBudget(
            max_attempts=1,
            timeout_seconds=3600.0,
            step_timeout_seconds=1800.0,
            verification_reserve_seconds=1800.0,
            settlement_reserve_seconds=60.0,
        )
    AgentRepairBudget(
        max_attempts=1,
        timeout_seconds=3600.0,
        step_timeout_seconds=1800.0,
        verification_reserve_seconds=1500.0,
        settlement_reserve_seconds=300.0,
    )


def test_doctor_all_is_one_generic_startup_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))
    monkeypatch.setenv("OH_GOON_LEAGUE_FILE", str(tmp_path / "never-created-league.yml"))
    main(["doctor", "--all", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == "oh-goon.startup-report/v1"
    assert report["execution_admitted"] is False
    assert {
        section for section in ("tools", "state", "providers", "native_agents", "decision")
    } <= set(report)
    assert report["native_agents"]["hashmarks"]["status"] == "loaded"
    assert report["decision"]["action"] in {"run", "fix", "setup", "install"}


def test_warmup_reports_default_model_credential_and_native_home_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "codex", "codex-cli 0.172.0")
    home = tmp_path / "native-home"
    home.mkdir()
    (home / "auth.json").write_text("CANARY-NEVER-READ")
    key_file = tmp_path / "key.txt"
    key_file.write_text("CANARY-NEVER-READ")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "default_model": "gateway",
                "default_native_profile": "signed-in",
                "providers": {
                    "company": {
                        "api": "openai-responses",
                        "base_url": "https://gateway.example/v1",
                        "api_key_file": str(key_file),
                    }
                },
                "models": {"gateway": {"provider": "company", "model": "native-model-default"}},
                "native_profiles": {
                    "signed-in": {
                        "backend": "local",
                        "allowed_agents": ["codex"],
                        "codex_login": {
                            "home": str(home),
                            "model": "native-model-default",
                            "reasoning_effort": "low",
                        },
                    }
                },
            }
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))

    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["defaults"] == {
        "default_model": "gateway",
        "default_native_profile": "signed-in",
        "model": {
            "name": "gateway",
            "provider": "company",
            "model_id": "native-model-default",
            "base_url": "https://gateway.example/v1",
            "credential": {"kind": "file", "reference": str(key_file), "present": True},
        },
    }
    codex = report["harnesses"]["codex"]
    assert codex["version"] == "0.172.0"
    assert codex["profiles"][0]["auth"] == {
        "kind": "native-home",
        "home": str(home),
        "home_exists": True,
        "auth_file_present": True,
    }
    assert "CANARY-NEVER-READ" not in json.dumps(report)


@pytest.mark.parametrize("defect", ["missing-default", "unsupported-version", "no-isolation", None])
def test_native_warmup_respects_selected_profile_even_when_a_different_route_is_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    defect: str | None,
) -> None:
    _isolate_default_catalog(tmp_path, monkeypatch)
    for key in ("OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    _fake_executable(
        tmp_path,
        "opencode",
        "opencode v2.9.9" if defect == "unsupported-version" else "opencode v2.6.7",
    )
    if defect != "no-isolation":
        _fake_executable(tmp_path, "bwrap", "bubblewrap 0.11.2")
    if defect != "missing-default":
        config = tmp_path / "xdg-config/opencode/opencode.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"model": "opencode/native-free"}))
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "default_native_profile": "chosen",
                "providers": {
                    "direct": {
                        "api": "openai-chat-completions",
                        "base_url": "https://models.example/v1",
                    }
                },
                "models": {"existing": {"provider": "direct", "model": "test-model-1"}},
                "native_profiles": {
                    "other": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "inference_profile": "existing",
                    },
                    "chosen": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "native_model": "default",
                    },
                },
            }
        )
    )
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    decision = report["decision"]
    assert decision["profile"] == "chosen"
    assert decision["action"] == ("fix" if defect else "run")
    assert bool(decision["blockers"]) == bool(defect)
    profiles = {p["name"]: p for p in report["harnesses"]["opencode"]["profiles"]}
    auth = profiles["chosen"]["auth"]
    assert auth["owner"] == "opencode" and auth["selection"] == "harness_default"
    assert auth["model"] == (None if defect == "missing-default" else "opencode/native-free")
    assert auth["availability"] == auth["authentication"] == "unverified"


def test_warmup_flags_multiple_opencode_config_sources_for_native_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Two global OpenCode configs refuse native binding; startup must name them."""
    _isolate_default_catalog(tmp_path, monkeypatch)
    for key in ("OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    _fake_executable(tmp_path, "opencode", "opencode v2.6.7")
    _fake_executable(tmp_path, "bwrap", "bubblewrap 0.11.2")
    home_config = tmp_path / "home/.opencode/opencode.json"
    home_config.parent.mkdir(parents=True)
    home_config.write_text(json.dumps({"model": "fixture/model-0"}))
    xdg_config = tmp_path / "xdg-config/opencode/opencode.jsonc"
    xdg_config.parent.mkdir(parents=True)
    xdg_config.write_text("{}")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "native_profiles": {
                    "opencode-native": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "native_model": "fixture/model-0",
                    }
                }
            }
        )
    )

    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    entry = report["harnesses"]["opencode"]
    assert entry["config_sources"]["sources"] == [str(home_config), str(xdg_config)]
    assert entry["config_sources"]["ambiguous"] is True
    assert entry["config_sources"]["selected"] is None
    assert any(
        "multiple user-level OpenCode configurations" in blocker
        and str(home_config) in blocker
        and str(xdg_config) in blocker
        for blocker in entry["blockers"]
    )
