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


def test_warmup_reports_present_missing_and_bubblewrap_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    _fake_executable(tmp_path, "bwrap", "bubblewrap 0.11.2\n--overlay-src SRC")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))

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
                "models": {"glimmer": {"provider": "direct", "model": "muse-glimmer-1-5"}},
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

    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["opencode"]["next_step"].startswith(
        "oh-goon agent setup opencode --config "
    )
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
    _fake_executable(tmp_path, "codex", "codex-cli 0.164.0")
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("OH_GOON_DB", str(tmp_path / "never-created.sqlite"))

    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["codex"]["service_version_qualified"] is True
    # Managed/bubblewrap OpenCode runs do not enforce the 2.1.2 service
    # pin, but warmup still reports the pin honestly.
    assert report["harnesses"]["opencode"]["service_version_qualified"] is False
    assert report["harnesses"]["pi"]["service_version_qualified"] is None


def test_warmup_ready_requires_overlay_for_bubblewrap_profile(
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
                "models": {"glimmer": {"provider": "direct", "model": "muse-glimmer-1-5"}},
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

    # Same catalog, but bwrap without --overlay-src: not ready.
    (tmp_path / "bin" / "bwrap").write_text(f"#!{sys.executable}\nprint('bubblewrap 0.9.0')\n")
    assert main(["agent", "warmup", "--config", str(catalog), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["opencode"]["ready"] is False
    assert report["harnesses"]["opencode"]["ready_profiles"] == []


def test_warmup_not_ready_without_native_home_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "codex", "codex-cli 0.164.0")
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
    assert main(["agent", "warmup", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harnesses"]["codex"]["modes"] == ["managed", "codex-login", "codex-service"]
    assert report["harnesses"]["opencode"]["modes"] == ["managed"]
    assert report["harnesses"]["codex"]["blockers"] == ["codex executable not found"]
    assert report["harnesses"]["codex"]["ready"] is False


def test_warmup_blockers_name_overlay_and_auth_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "opencode", "opencode 2.4.3")
    _fake_executable(tmp_path, "codex", "codex-cli 0.164.0")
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
    assert report["harnesses"]["opencode"]["blockers"] == [
        "profile opencode-local requires bubblewrap --overlay-src"
    ]
    assert report["harnesses"]["codex"]["blockers"] == ["profile codex-signed auth.json missing"]


def test_warmup_reports_default_model_credential_and_native_home_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_executable(tmp_path, "codex", "codex-cli 0.164.0")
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
    assert codex["version"] == "0.164.0"
    assert codex["profiles"][0]["auth"] == {
        "kind": "native-home",
        "home": str(home),
        "home_exists": True,
        "auth_file_present": True,
    }
    assert "CANARY-NEVER-READ" not in json.dumps(report)
