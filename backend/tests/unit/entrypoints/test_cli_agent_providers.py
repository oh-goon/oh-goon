from __future__ import annotations

import json
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Never

import pytest

from oh_goon.cli import main
from oh_goon.core import local_access_protocol
from oh_goon.core.models.agent_providers import (
    AgentMessage,
    AgentProviderError,
    AgentReply,
    AgentResponseTruncated,
    ResolvedAgentModel,
    ResolvedNativeAgent,
)

CONFIG = """version = 1
default_model = "review"
[providers.gateway]
api = "openai-responses"
base_url = "https://gateway.example/v1"
api_key_env = "MY_KEY"
headers_from_env = { "X-Token" = "MY_OTHER_KEY" }
[models.review]
provider = "gateway"
model = "selected-model"
"""


@pytest.fixture
def no_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    import oh_goon.cli as cli

    monkeypatch.setattr(
        cli,
        "_build_application_runtime",
        lambda **kwargs: pytest.fail("provider commands must not create Fleet/SQLite"),
    )


@pytest.mark.parametrize("command", ["list", "validate"])
def test_provider_discovery_is_offline_and_does_not_require_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    command: str,
) -> None:
    from oh_goon.integrations.agent_provider_client import AgentProviderClient

    monkeypatch.setattr(
        AgentProviderClient,
        "complete",
        lambda *args, **kwargs: pytest.fail("configuration must not connect"),
    )
    monkeypatch.delenv("MY_KEY", raising=False)
    monkeypatch.delenv("MY_OTHER_KEY", raising=False)
    path = tmp_path / "providers.toml"
    path.write_text(CONFIG)
    assert main(["agent", "providers", command, "--config", str(path), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "configured_not_connected"
    assert report["models"]["review"]["model"] == "selected-model"
    assert report["providers"]["gateway"]["api_key_env"] == "MY_KEY"


def test_path_does_not_read_or_create_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert main(["agent", "providers", "path", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["config"] == str(tmp_path / "oh-goon/providers.json")
    assert not (tmp_path / "oh-goon").exists()


@pytest.mark.parametrize("command", ["list", "validate"])
@pytest.mark.parametrize("as_json", [False, True])
def test_saved_native_default_is_visible_without_api_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    command: str,
    as_json: bool,
) -> None:
    from oh_goon.integrations.agent_provider_client import AgentProviderClient

    monkeypatch.setattr(
        AgentProviderClient,
        "complete",
        lambda *args, **kwargs: pytest.fail("native catalog inspection must stay offline"),
    )
    path = tmp_path / "providers.json"
    path.write_text(
        json.dumps(
            {
                "default_native_profile": "signed-in",
                "native_profiles": {
                    "signed-in": {
                        "allowed_agents": ["codex"],
                        "codex_login": {
                            "home": "/unprobed/native-home",
                            "model": "gpt-6.1-sol",
                            "reasoning_effort": "low",
                        },
                    }
                },
            }
        )
    )
    argv = ["agent", "providers", command, "--config", str(path)]
    assert main([*argv, *(["--json"] if as_json else [])]) == 0
    output = capsys.readouterr().out
    if as_json:
        report = json.loads(output)
        assert report["default_native_profile"] == "signed-in"
        assert report["status"] == "configured_not_connected"
        assert report["providers"] == report["models"] == {}
    else:
        assert "Default native profile: signed-in" in output
    assert "/unprobed/native-home" not in output


@pytest.mark.parametrize("source", ["argument", "file", "stdin"])
def test_explicit_request_uses_selected_profile_and_bounded_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    source: str,
) -> None:
    from oh_goon.integrations.agent_provider_client import AgentProviderClient

    path = tmp_path / "providers.toml"
    path.write_text(CONFIG)
    monkeypatch.setenv("MY_KEY", "PRIVATE_KEY")
    monkeypatch.setenv("MY_OTHER_KEY", "OTHER_PRIVATE_KEY")
    observed: list[tuple[ResolvedAgentModel, Sequence[AgentMessage]]] = []

    def complete(
        self: AgentProviderClient, selected: ResolvedAgentModel, messages: Sequence[AgentMessage]
    ) -> AgentReply:
        observed.append((selected, messages))
        return AgentReply(
            selected.profile, selected.provider_name, selected.model, "hello", "completed"
        )

    monkeypatch.setattr(AgentProviderClient, "complete", complete)
    if source == "argument":
        flags = ["--prompt", "explicit text"]
    elif source == "file":
        prompt = tmp_path / "prompt.txt"
        prompt.write_text("explicit text")
        flags = ["--prompt-file", str(prompt)]
    else:
        monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=BytesIO(b"explicit text")))
        flags = ["--prompt-file", "-"]
    assert main(["agent", "providers", "request", "--config", str(path), "--json", *flags]) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["text"] == "hello"
    assert observed[0][0].model == "selected-model"
    assert observed[0][1][0].content == "explicit text"
    assert "PRIVATE_KEY" not in output


@pytest.mark.parametrize("failure", [None, AgentProviderError, AgentResponseTruncated])
def test_explicit_request_json_serializes_reported_zero_and_unknown_usage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    failure: type[AgentProviderError] | None,
) -> None:
    from oh_goon.core.models.model_usage import ModelUsageObservation, ModelUsageReport
    from oh_goon.integrations.agent_provider_client import AgentProviderClient

    path = tmp_path / "providers.toml"
    path.write_text(CONFIG)
    monkeypatch.setenv("MY_KEY", "PRIVATE_KEY")
    monkeypatch.setenv("MY_OTHER_KEY", "OTHER_PRIVATE_KEY")
    usage = ModelUsageReport(
        observations=(
            ModelUsageObservation(
                observation_id="reported-usage",
                source="openai-responses",
                scope="request",
                scope_identity="original-request",
                output_tokens=0,
                completeness="reported",
            ),
        )
    )

    def complete(*_args: Any) -> AgentReply:
        if failure is not None:
            raise failure("PRIVATE_PROVIDER_ERROR_TEXT", usage=usage)
        return AgentReply("review", "gateway", "selected-model", "hello", "completed", usage=usage)

    monkeypatch.setattr(AgentProviderClient, "complete", complete)
    assert main(
        ["agent", "providers", "request", "--config", str(path), "--json", "--prompt", "Task"]
    ) == (0 if failure is None else 2)
    output = capsys.readouterr().out
    report = json.loads(output)
    if failure is None:
        assert report["text"] == "hello" and report["status"] == "model_reply"
    else:
        assert report["status"] == "rejected" and report["code"] == failure.code
    observation = report["usage"]["observations"][0]
    assert observation["output_tokens"] == 0
    assert observation["input_tokens"] is observation["cost"] is None
    assert "PRIVATE_KEY" not in output
    assert "PRIVATE_PROVIDER_ERROR_TEXT" not in output


def test_missing_selected_key_fails_before_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
) -> None:
    from oh_goon.integrations.agent_provider_client import AgentProviderClient

    path = tmp_path / "providers.toml"
    path.write_text(CONFIG)
    monkeypatch.delenv("MY_KEY", raising=False)
    monkeypatch.setenv("MY_OTHER_KEY", "other-key")
    monkeypatch.setattr(
        AgentProviderClient,
        "complete",
        lambda *args, **kwargs: pytest.fail("missing credentials must fail before network"),
    )
    assert main(["agent", "providers", "request", "--config", str(path), "--prompt", "hello"]) == 2
    assert "AGENT_PROVIDER_ERROR" in capsys.readouterr().err


def test_request_refusal_and_configuration_errors_are_safe_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
) -> None:
    from oh_goon.integrations.agent_provider_client import AgentProviderClient

    path = tmp_path / "providers.toml"
    path.write_text(CONFIG)
    monkeypatch.setenv("MY_KEY", "PRIVATE_KEY")
    monkeypatch.setenv("MY_OTHER_KEY", "OTHER_PRIVATE_KEY")

    def refuse(*args: Any) -> Never:
        raise AgentProviderError("Selected provider request timed out")

    monkeypatch.setattr(AgentProviderClient, "complete", refuse)
    assert (
        main(
            ["agent", "providers", "request", "--config", str(path), "--prompt", "hello", "--json"]
        )
        == 2
    )
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert output.err == ""
    assert report["status"] == "rejected" and report["code"] == "AGENT_PROVIDER_ERROR"
    path.write_text(CONFIG.replace('api_key_env = "MY_KEY"', 'api_key = "PRIVATE_KEY"'))
    assert main(["agent", "providers", "validate", "--config", str(path), "--json"]) == 2
    output = capsys.readouterr()
    assert "PRIVATE_KEY" not in output.out + output.err
    assert json.loads(output.out)["status"] == "rejected"


@pytest.mark.parametrize("provider", ["ollama", "litellm"])
def test_setup_creates_an_offline_schema_backed_catalog_and_keeps_existing_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    provider: str,
) -> None:
    from oh_goon.integrations.agent_provider_client import AgentProviderClient
    from oh_goon.runtime.agent_providers import load_agent_providers

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(
        AgentProviderClient, "complete", lambda *args: pytest.fail("setup must not connect")
    )
    command = ["agent", "providers", "setup", "--provider", provider, "--model", "team/model:tag"]
    assert main([*command, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "configured_not_connected"
    path = tmp_path / "oh-goon/providers.json"
    raw = path.read_bytes()
    payload = json.loads(raw)
    schema = path.parent / payload["$schema"]
    assert "providers" in json.loads(schema.read_bytes())["properties"]
    config = load_agent_providers(path)
    assert config.resolve(None, environment={}).model == "team/model:tag"
    assert main(command) == 2
    assert "AGENT_PROVIDER_ERROR" in capsys.readouterr().err
    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "invalid_option",
    [
        ("--base-url", "https://user:PRIVATE_SECRET@example.com/v1"),
        ("--api-key-env", local_access_protocol.LOCAL_ACCESS_ENV),
    ],
)
def test_invalid_setup_cannot_create_files_or_print_accidental_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    invalid_option: tuple[str, str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv(local_access_protocol.LOCAL_ACCESS_ENV, "PRIVATE_SECRET")
    assert (
        main(
            [
                "agent",
                "providers",
                "setup",
                "--provider",
                "litellm",
                "--model",
                "model",
                *invalid_option,
            ]
        )
        == 2
    )
    assert "PRIVATE_SECRET" not in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def _fake_opencode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install a version-reporting fake opencode on PATH for warmup probes."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    executable = bin_dir / "opencode"
    executable.write_text('#!/bin/sh\necho "opencode 9.9.9"\n')
    executable.chmod(0o755)
    import os

    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    return executable


def test_setup_derives_inference_from_opencode_global_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Native-first: managed OpenCode setup reuses the harness's own
    global configuration instead of requiring a hand-authored catalog."""
    import oh_goon.cli_agent_providers as providers_cli

    home = tmp_path / "home"
    (home / ".opencode").mkdir(parents=True)
    (home / ".opencode" / "opencode.json").write_text(
        json.dumps(
            {
                "model": "test-provider/test-model-1",
                "providers": {
                    "test-provider": {
                        "settings": {
                            "baseURL": "https://inference.example/v1",
                        },
                        "models": {"test-model-1": {}},
                    }
                },
            }
        )
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", False)
    )
    monkeypatch.setattr(providers_cli, "_warmup_hashmarks_report", lambda: {"status": "loaded"})
    executable = _fake_opencode(tmp_path, monkeypatch)
    config_path = tmp_path / "providers.json"
    assert (
        main(
            [
                "agent",
                "setup",
                "opencode",
                "--config",
                str(config_path),
                "--profile",
                "opencode-managed",
                "--executable",
                str(executable),
                "--workspace-root",
                str(tmp_path),
                "--mode",
                "managed",
                "--no-input",
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["inference_source"] == "opencode_configuration"
    catalog = json.loads(config_path.read_text())
    assert catalog["providers"]["test-provider"]["base_url"] == "https://inference.example/v1"
    assert "api_key_env" not in catalog["providers"]["test-provider"]
    assert catalog["models"]["test-provider-test-model-1"]["model"] == "test-model-1"
    assert catalog["native_profiles"]["opencode-managed"]["inference_profile"] == (
        "test-provider-test-model-1"
    )


def test_discover_opencode_default_parses_jsonc_without_corrupting_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oh_goon.core.models.agent_providers import AgentProvidersConfig
    from oh_goon.runtime.agent_providers import derive_opencode_inference

    config_dir = tmp_path / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    (config_dir / "opencode.jsonc").write_text(
        "{\n"
        "  // default model\n"
        '  "model": "test-provider/test-model-1", // trailing\n'
        '  "providers": {\n'
        '    "test-provider": {\n'
        '      "settings": { "baseURL": "https://inference.example/v1" },\n'
        '      "models": { "test-model-1": {} }\n'
        "    }\n"
        "  }\n"
        "}\n"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    catalog, selected = derive_opencode_inference(AgentProvidersConfig(), environment={})
    assert catalog.providers["test-provider"].base_url == "https://inference.example/v1"
    assert catalog.models[selected].model == "test-model-1"


def test_warmup_prefers_opencode_then_pi_then_codex() -> None:
    import oh_goon.cli_agent_providers as providers_cli

    def entry(ready_profiles: list[str]) -> dict:
        return {
            "status": "present",
            "ready": bool(ready_profiles),
            "ready_profiles": ready_profiles,
            "profiles": [],
            "blockers": [],
            "next_step": "setup",
            "service_version_qualified": False,
        }

    harnesses = {
        "codex": entry(["codex-managed"]),
        "pi": entry(["pi-managed"]),
        "opencode": entry(["opencode-managed"]),
    }
    decision = providers_cli._warmup_decision(harnesses, {"default_native_profile": None})
    assert decision["harness"] == "opencode"
    harnesses["opencode"] = entry([])
    decision = providers_cli._warmup_decision(harnesses, {"default_native_profile": None})
    assert decision["harness"] == "pi"
    harnesses["pi"] = entry([])
    decision = providers_cli._warmup_decision(harnesses, {"default_native_profile": None})
    assert decision["harness"] == "codex"
    # No usable harness: actionable install guidance, not a guess.
    for name in harnesses:
        harnesses[name] = {**entry([]), "status": "missing"}
    decision = providers_cli._warmup_decision(harnesses, {"default_native_profile": None})
    assert decision["action"] == "install"
    assert decision["harness"] is None


def test_warmup_qualification_never_outranks_preference() -> None:
    """NS06: qualification is eligibility/tiebreaker only. A qualified
    Codex must not outrank a usable, unqualified OpenCode."""
    import oh_goon.cli_agent_providers as providers_cli

    def entry(ready_profiles: list[str], qualified: bool) -> dict:
        return {
            "status": "present",
            "ready": bool(ready_profiles),
            "ready_profiles": ready_profiles,
            "profiles": [],
            "blockers": [],
            "next_step": "setup",
            "service_version_qualified": qualified,
        }

    decision = providers_cli._warmup_decision(
        {
            "codex": entry(["codex-managed"], qualified=True),
            "opencode": entry(["opencode-managed"], qualified=False),
        },
        {"default_native_profile": None},
    )
    assert decision["harness"] == "opencode"


def test_setup_refreshes_derived_model_when_harness_default_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NS03: changing only the harness default model refreshes the
    derived entry at the next preparation; endpoint and credentials
    stay pinned and no manual catalog edit is needed."""
    import oh_goon.cli_agent_providers as providers_cli

    home = tmp_path / "home"
    (home / ".opencode").mkdir(parents=True)
    config_file = home / ".opencode" / "opencode.json"

    def harness_config(model: str) -> None:
        config_file.write_text(
            json.dumps(
                {
                    "model": f"test-provider/{model}",
                    "providers": {
                        "test-provider": {
                            "settings": {"baseURL": "https://inference.example/v1"},
                            "models": {"test-model-1": {}, "test-model-2": {}},
                        }
                    },
                }
            )
        )

    harness_config("test-model-1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", False)
    )
    monkeypatch.setattr(providers_cli, "_warmup_hashmarks_report", lambda: {"status": "loaded"})
    executable = _fake_opencode(tmp_path, monkeypatch)
    config_path = tmp_path / "providers.json"

    def setup(profile: str, *, with_executable: bool) -> int:
        argv = [
            "agent",
            "setup",
            "opencode",
            "--config",
            str(config_path),
            "--profile",
            profile,
        ]
        if with_executable:
            argv += ["--executable", str(executable)]
        argv += [
            "--workspace-root",
            str(tmp_path),
            "--mode",
            "managed",
            "--no-input",
            "--json",
        ]
        return main(argv)

    assert setup("opencode-first", with_executable=True) == 0
    harness_config("test-model-2")
    assert setup("opencode-second", with_executable=False) == 0
    catalog = json.loads(config_path.read_text())
    assert catalog["native_profiles"]["opencode-second"]["inference_profile"] == (
        "test-provider-test-model-2"
    )
    # Pinned default from first derivation is not displaced.
    assert catalog["default_model"] == "test-provider-test-model-1"


def test_setup_refuses_endpoint_drift_and_inline_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NS03/credential boundary: a changed harness endpoint refuses
    (network trust boundary), and an inline key is never copied — both
    fail before any catalog write."""
    import oh_goon.cli_agent_providers as providers_cli

    home = tmp_path / "home"
    (home / ".opencode").mkdir(parents=True)
    config_file = home / ".opencode" / "opencode.json"

    def harness_config(base_url: str, *, inline_key: bool = False) -> None:
        settings: dict[str, object] = {"baseURL": base_url}
        if inline_key:
            settings["apiKey"] = "secret-value"
        config_file.write_text(
            json.dumps(
                {
                    "model": "test-provider/test-model-1",
                    "providers": {
                        "test-provider": {
                            "settings": settings,
                            "models": {"test-model-1": {}},
                        }
                    },
                }
            )
        )

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", False)
    )
    monkeypatch.setattr(providers_cli, "_warmup_hashmarks_report", lambda: {"status": "loaded"})
    executable = _fake_opencode(tmp_path, monkeypatch)
    config_path = tmp_path / "providers.json"

    def setup(profile: str, *, with_executable: bool) -> int:
        argv = [
            "agent",
            "setup",
            "opencode",
            "--config",
            str(config_path),
            "--profile",
            profile,
        ]
        if with_executable:
            argv += ["--executable", str(executable)]
        argv += [
            "--workspace-root",
            str(tmp_path),
            "--mode",
            "managed",
            "--no-input",
            "--json",
        ]
        return main(argv)

    # Inline key: refused, and no catalog is written.
    harness_config("https://inference.example/v1", inline_key=True)
    assert setup("opencode-first", with_executable=True) != 0
    assert not config_path.exists()
    # Keyless: derives cleanly.
    harness_config("https://inference.example/v1")
    assert setup("opencode-first", with_executable=True) == 0
    # Endpoint drift: refused before writing a second profile.
    harness_config("https://other.example/v1")
    assert setup("opencode-second", with_executable=False) != 0
    catalog = json.loads(config_path.read_text())
    assert "opencode-second" not in catalog["native_profiles"]


def test_setup_explicit_inference_profile_ignores_native_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NS05: an explicit --inference-profile is a pin. Native drift in
    the harness's own configuration must not block or alter it."""
    import oh_goon.cli_agent_providers as providers_cli

    home = tmp_path / "home"
    (home / ".opencode").mkdir(parents=True)
    (home / ".opencode" / "opencode.json").write_text(
        json.dumps(
            {
                "model": "gateway/other-model",
                "providers": {
                    "gateway": {
                        "settings": {"baseURL": "https://drifted.example/v1"},
                        "models": {"other-model": {}},
                    }
                },
            }
        )
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", False)
    )
    monkeypatch.setattr(providers_cli, "_warmup_hashmarks_report", lambda: {"status": "loaded"})
    executable = _fake_opencode(tmp_path, monkeypatch)
    config_path = tmp_path / "providers.json"
    config_path.write_text(
        json.dumps(
            {
                "version": 1,
                "default_model": "pinned",
                "providers": {
                    "gateway": {
                        "api": "openai-chat-completions",
                        "base_url": "https://gateway.example/v1",
                    }
                },
                "models": {"pinned": {"provider": "gateway", "model": "pinned-model"}},
                "native_agents": {"opencode": {"executable": str(executable)}},
            }
        )
    )
    assert (
        main(
            [
                "agent",
                "setup",
                "opencode",
                "--config",
                str(config_path),
                "--profile",
                "opencode-pinned",
                "--workspace-root",
                str(tmp_path),
                "--mode",
                "managed",
                "--inference-profile",
                "pinned",
                "--no-input",
                "--json",
            ]
        )
        == 0
    )
    catalog = json.loads(config_path.read_text())
    assert catalog["providers"]["gateway"]["base_url"] == "https://gateway.example/v1"
    assert catalog["native_profiles"]["opencode-pinned"]["inference_profile"] == "pinned"
    assert "gateway-other-model" not in catalog["models"]


def test_derive_refuses_derived_name_collision_with_other_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A generated ``provider-model`` name already bound to a different
    provider/model must refuse, never bind to the unrelated entry."""
    from oh_goon.core.models.agent_providers import AgentProvidersConfig
    from oh_goon.runtime.agent_providers import derive_opencode_inference

    home = tmp_path / "home"
    (home / ".opencode").mkdir(parents=True)
    (home / ".opencode" / "opencode.json").write_text(
        json.dumps(
            {
                "model": "gateway/new-model",
                "providers": {
                    "gateway": {
                        "settings": {"baseURL": "https://gateway.example/v1"},
                        "models": {"new-model": {}},
                    }
                },
            }
        )
    )
    monkeypatch.setenv("HOME", str(home))
    config = AgentProvidersConfig.model_validate(
        {
            "version": 1,
            "providers": {
                "gateway": {
                    "api": "openai-chat-completions",
                    "base_url": "https://gateway.example/v1",
                },
                "other": {
                    "api": "openai-chat-completions",
                    "base_url": "https://other.example/v1",
                },
            },
            "models": {"gateway-new-model": {"provider": "other", "model": "unrelated"}},
        }
    )
    with pytest.raises(AgentProviderError, match="already exists for a different"):
        derive_opencode_inference(config, environment={})


def test_warmup_bubblewrap_backend_ready_without_overlay_src(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bubblewrap 0.9.0 hosts stay ready: isolation falls back to a
    private copy in attempt-owned scratch, so overlay support is a
    reported capability, not a readiness gate."""
    import oh_goon.cli_agent_providers as providers_cli

    _fake_opencode(tmp_path, monkeypatch)
    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", False)
    )
    monkeypatch.setattr(providers_cli, "_warmup_hashmarks_report", lambda: {"status": "loaded"})
    monkeypatch.setenv("MY_KEY", "present")
    path = tmp_path / "providers.json"
    path.write_text(
        json.dumps(
            {
                "default_model": "review",
                "providers": {
                    "gateway": {
                        "api": "openai-chat-completions",
                        "base_url": "https://gateway.example/v1",
                        "api_key_env": "MY_KEY",
                    }
                },
                "models": {"review": {"provider": "gateway", "model": "selected-model"}},
                "native_profiles": {
                    "opencode-managed": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "workspace_roots": [str(tmp_path)],
                        "inference_profile": "review",
                    }
                },
            }
        )
    )
    report = providers_cli.collect_native_agent_warmup(path)
    entry = report["harnesses"]["opencode"]
    assert entry["ready"] is True
    assert entry["ready_profiles"] == ["opencode-managed"]
    assert entry["blockers"] == []
    assert report["hardware"]["sandbox_ready"] is True
    assert report["bubblewrap"]["overlay_supported"] is False
    assert report["decision"]["action"] == "run"


def test_warmup_next_step_derives_opencode_inference_without_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native-first: with no catalog, OpenCode setup is self-sufficient
    (it derives inference from the harness config), so warmup must not
    demand a providers-setup prerequisite first."""
    import oh_goon.cli_agent_providers as providers_cli

    _fake_opencode(tmp_path, monkeypatch)
    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", True)
    )
    monkeypatch.setattr(providers_cli, "_warmup_hashmarks_report", lambda: {"status": "loaded"})
    report = providers_cli.collect_native_agent_warmup(tmp_path / "providers.json")
    next_step = report["harnesses"]["opencode"]["next_step"]
    assert next_step.startswith("oh-goon agent setup opencode --config ")
    assert "--inference-profile" not in next_step


def test_setup_without_inference_profile_names_providers_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fresh managed setup without a catalog must point at the existing
    providers owner instead of a bare refusal."""
    # Isolate HOME: no harness global configuration may be derived.
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    executable = _fake_opencode(tmp_path, monkeypatch)
    path = tmp_path / "providers.json"
    assert (
        main(
            [
                "agent",
                "setup",
                "opencode",
                "--config",
                str(path),
                "--profile",
                "opencode-managed",
                "--executable",
                str(executable),
                "--workspace-root",
                str(tmp_path),
                "--mode",
                "managed",
                "--no-input",
                "--json",
            ]
        )
        == 2
    )
    report = json.loads(capsys.readouterr().out)
    assert "agent providers setup" in report["safe_next_action"]
    assert not path.exists()


def _stub_setup_preflights(monkeypatch: pytest.MonkeyPatch) -> None:
    import oh_goon.cli_agent_providers as providers_cli
    from oh_goon.integrations.hashmarks import runtime_contract

    monkeypatch.setattr(
        providers_cli, "_bubblewrap_overlay_supported", lambda: ("/usr/bin/bwrap", True)
    )
    monkeypatch.setattr(
        runtime_contract,
        "require_loaded_hashmarks_runtime",
        lambda *args, **kwargs: "test-hashmarks-identity",
    )


def _write_opencode_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path, Path]:
    """Catalog with one managed opencode profile plus an unrelated profile."""
    executable = _fake_opencode(tmp_path, monkeypatch)
    first = tmp_path / "first-workspace"
    first.mkdir()
    second = tmp_path / "second-workspace"
    second.mkdir()
    other = tmp_path / "other-workspace"
    other.mkdir()
    path = tmp_path / "providers.json"
    path.write_text(
        json.dumps(
            {
                "default_model": "review",
                "default_native_profile": "other-profile",
                "providers": {
                    "gateway": {
                        "api": "openai-chat-completions",
                        "base_url": "https://gateway.example/v1",
                        "api_key_env": "MY_KEY",
                    }
                },
                "models": {"review": {"provider": "gateway", "model": "selected-model"}},
                "native_agents": {"opencode": {"executable": str(executable)}},
                "native_profiles": {
                    "opencode-managed": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "workspace_roots": [str(first)],
                        "inference_profile": "review",
                    },
                    "other-profile": {
                        "backend": "local",
                        "allowed_agents": ["codex"],
                        "workspace_roots": [str(other)],
                        "timeout_seconds": 42.0,
                    },
                },
            }
        )
    )
    return path, first, second, other


def _extend_argv(path: Path, profile: str, *roots: Path) -> list[str]:
    argv = ["agent", "setup", "opencode", "--config", str(path), "--profile", profile, "--json"]
    for root in roots:
        argv.extend(["--add-workspace-root", str(root)])
    return argv


@pytest.mark.process
def test_add_workspace_root_extends_existing_profile_reusing_inference_and_harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
) -> None:
    from oh_goon.integrations.fleet_plan_process_isolation import require_native_workspace_scope
    from oh_goon.runtime.agent_providers import load_agent_providers, resolve_native_agent

    _stub_setup_preflights(monkeypatch)
    path, first, second, other = _write_opencode_catalog(tmp_path, monkeypatch)
    # No --mode, --executable, --inference-profile or --workspace-root: the
    # existing profile and harness definition are reused.
    assert main(_extend_argv(path, "opencode-managed", second)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "configured_not_qualified"
    assert report["profile"] == "opencode-managed"
    assert report["default_native_profile"] == "other-profile"
    assert report["workspace_roots"] == [str(first), str(second)]
    assert report["added_workspace_roots"] == [str(second)]
    assert report["inference_source"] == "managed_catalog"

    config = load_agent_providers(path)
    profile = config.native_profiles["opencode-managed"]
    assert profile.workspace_roots == (str(first), str(second))
    assert profile.inference_profile == "review"
    assert profile.allowed_agents == ("opencode",)
    assert profile.backend == "bubblewrap"
    assert config.native_agents["opencode"].executable == str(path.parent / "bin" / "opencode")
    preserved = config.native_profiles["other-profile"]
    assert preserved.workspace_roots == (str(other),) and preserved.timeout_seconds == 42.0
    assert config.default_native_profile == "other-profile"
    assert config.default_model == "review"

    # The new root is admitted by the existing scope owner; a workspace
    # outside every root still is not.
    selected = resolve_native_agent(
        config, "opencode", "opencode-managed", workspace=second, environment={}
    )
    require_native_workspace_scope(second, selected)
    with pytest.raises(AgentProviderError):
        resolve_native_agent(
            config, "opencode", "opencode-managed", workspace=other, environment={}
        )


@pytest.mark.process
def test_add_workspace_root_is_idempotent_and_preserves_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
) -> None:
    from oh_goon.runtime.agent_providers import load_agent_providers

    _stub_setup_preflights(monkeypatch)
    path, first, second, _other = _write_opencode_catalog(tmp_path, monkeypatch)
    assert main(_extend_argv(path, "opencode-managed", second)) == 0
    capsys.readouterr()
    after_first = path.read_bytes()
    assert main(_extend_argv(path, "opencode-managed", second)) == 0
    capsys.readouterr()
    assert path.read_bytes() == after_first
    # Re-adding an already-present root is also a byte-stable no-op.
    assert main(_extend_argv(path, "opencode-managed", first)) == 0
    capsys.readouterr()
    assert path.read_bytes() == after_first
    config = load_agent_providers(path)
    assert config.native_profiles["opencode-managed"].workspace_roots == (str(first), str(second))
    assert config.default_native_profile == "other-profile"


@pytest.mark.parametrize("harness", ["opencode", "pi"])
def test_add_workspace_root_refuses_unknown_profile_and_foreign_harness_before_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    harness: str,
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("refused root extension reached a native probe")

    monkeypatch.setattr("oh_goon.runtime.agent_providers.observe_native_version", forbidden)
    path, _first, second, _other = _write_opencode_catalog(tmp_path, monkeypatch)
    before = path.read_bytes()
    profile = "missing-profile" if harness == "opencode" else "opencode-managed"
    argv = _extend_argv(path, profile, second)
    if harness != "opencode":
        argv[2] = harness
    assert main(argv) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "rejected"
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "defect",
    [
        "missing-root",
        "with-workspace-root",
        "with-executable",
        "with-mode",
        "missing-profile",
        "with-key",
    ],
)
def test_add_workspace_root_refuses_missing_root_and_creation_options_before_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    defect: str,
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("refused root extension reached a native probe")

    monkeypatch.setattr("oh_goon.runtime.agent_providers.observe_native_version", forbidden)
    path, first, second, _other = _write_opencode_catalog(tmp_path, monkeypatch)
    before = path.read_bytes()
    argv = _extend_argv(path, "opencode-managed", second)
    if defect == "missing-root":
        argv[argv.index(str(second))] = str(tmp_path / "missing-workspace")
    elif defect == "with-workspace-root":
        argv.extend(["--workspace-root", str(first)])
    elif defect == "with-executable":
        argv.extend(["--executable", str(tmp_path / "bin" / "opencode")])
    elif defect == "with-key":
        argv.extend(["--api-key-env", "NEW_KEY"])
    elif defect == "with-mode":
        argv.extend(["--mode", "managed"])
    elif defect == "missing-profile":
        del argv[argv.index("--profile") : argv.index("--profile") + 2]
    assert main(argv) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "rejected"
    assert path.read_bytes() == before


def test_opencode_uses_actual_xdg_environment(tmp_path, monkeypatch):
    import os

    from oh_goon.core.models.agent_providers import AgentProvidersConfig
    from oh_goon.runtime.agent_providers import derive_opencode_inference

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    directory = tmp_path / "xdg/opencode"
    directory.mkdir(parents=True)
    (directory / "opencode.json").write_text(
        json.dumps(
            {
                "model": "sample/test",
                "providers": {
                    "sample": {
                        "settings": {"baseURL": "https://example.test"},
                        "models": {"test": {}},
                    }
                },
            }
        )
    )
    config, model = derive_opencode_inference(AgentProvidersConfig(), environment=os.environ)
    assert config.models[model].provider == "sample"


def test_explicit_provider_request_preserves_observed_401_without_secret_text(
    tmp_path, monkeypatch, capsys
):
    from oh_goon.integrations.agent_provider_client import (
        AgentProviderClient,
        AgentProviderRequestError,
    )
    from oh_goon.integrations.agent_provider_failures import upstream_failure

    path = tmp_path / "providers.toml"
    path.write_text(CONFIG)
    monkeypatch.setenv("MY_KEY", "PRIVATE_KEY")
    monkeypatch.setenv("MY_OTHER_KEY", "OTHER_PRIVATE_KEY")

    def refused(*_args):
        raise AgentProviderRequestError(
            "PRIVATE_PROVIDER_ERROR_TEXT",
            upstream_failure(401, b"", api="openai-responses"),
            tool_effects="not_applicable",
        )

    monkeypatch.setattr(AgentProviderClient, "complete", refused)
    assert (
        main(["agent", "providers", "request", "--config", str(path), "--json", "--prompt", "Task"])
        == 2
    )
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["provider_failure"]["http_status"] == 401
    assert report["provider_failure"]["kind"] == "authentication"
    assert not report["retryable"]
    assert "PRIVATE" not in output


def test_profile_extension_preserves_catalog_relative_roots(tmp_path, monkeypatch, capsys):
    _stub_setup_preflights(monkeypatch)
    catalog, first, second, unrelated = _write_opencode_catalog(tmp_path, monkeypatch)
    saved = json.loads(catalog.read_text())
    saved["native_profiles"]["opencode-managed"]["workspace_roots"] = [first.name]
    catalog.write_text(json.dumps(saved))
    monkeypatch.chdir(unrelated)
    assert main(_extend_argv(catalog, "opencode-managed", second)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["workspace_roots"] == [str(first), str(second)]
    assert report["added_workspace_roots"] == [str(second)]
    assert json.loads(catalog.read_text())["native_profiles"]["opencode-managed"][
        "workspace_roots"
    ] == [first.name, str(second)]


@pytest.mark.parametrize("harness", ["opencode", "pi"])
def test_setup_uses_the_harness_default_without_republishing_or_freezing_an_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_runtime: None,
    harness: str,
) -> None:
    from oh_goon.runtime.agent_providers import load_agent_providers, resolve_native_agent

    _stub_setup_preflights(monkeypatch)
    executable = tmp_path / harness
    version = "opencode v2.6.7" if harness == "opencode" else "1.4.0"
    executable.write_text(f"#!/bin/sh\necho '{version}'\n")
    executable.chmod(0o755)
    home = tmp_path / "home"
    for key in (
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_DIR",
        "PI_CODING_AGENT_DIR",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    settings = home / (
        ".opencode/opencode.json" if harness == "opencode" else ".pi/agent/settings.json"
    )
    settings.parent.mkdir(parents=True)

    def select(model: str) -> None:
        selection = (
            {"model": "opencode/" + model}
            if harness == "opencode"
            else {"defaultProvider": "opencode", "defaultModel": model}
        )
        settings.write_text(json.dumps({**selection, "unrelated": "private-canary"}))

    select("first-free")
    root = tmp_path / "workspace"
    root.mkdir()
    catalog = tmp_path / "providers.json"
    assert (
        main(
            [
                "agent",
                "setup",
                harness,
                "--executable",
                str(executable),
                "--workspace-root",
                str(root),
                "--config",
                str(catalog),
                "--make-default",
                "--json",
                "--no-input",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "native" and result["inference_source"] == "native"
    assert result["model"] == "opencode/first-free"
    assert result["model_selection"] == "harness_default"
    assert result["model_availability"] == "unverified"
    assert not result["execution_admitted"]
    assert "private-canary" not in catalog.read_text() and "first-free" not in catalog.read_text()
    frozen = load_agent_providers(catalog)
    assert not frozen.models and not frozen.providers

    def resolve() -> ResolvedNativeAgent:
        return resolve_native_agent(
            frozen, None, None, workspace=root, environment={"HOME": str(home)}
        )

    first = resolve()
    assert first.agent == harness and first.connection is None
    assert first.disclosure_recipients == ("opencode",)
    select("second-free")
    assert resolve().profile.native_model == "opencode/second-free"
    assert first.profile.native_model == "opencode/first-free"
    select("standard-model")
    assert resolve().profile.native_model == "opencode/standard-model"
    explicitly_selected = resolve_native_agent(
        frozen,
        None,
        None,
        workspace=root,
        environment={"HOME": str(home)},
        native_model="another-provider/team/standard-v2",
    )
    assert explicitly_selected.disclosure_recipients == ("another-provider",)
    assert explicitly_selected.profile.native_model == "another-provider/team/standard-v2"
    assert resolve().profile.native_model == "opencode/standard-model"
    select("*")
    with pytest.raises(AgentProviderError):
        resolve()
    assert main(["agent", "providers", "list", "--config", str(catalog), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["native_profiles"][first.profile_name] == {
        "mode": "native",
        "allowed_agents": [harness],
        "native_model": "default",
        "model_selection": "harness_default",
    }
