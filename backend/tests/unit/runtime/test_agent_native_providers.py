import hashlib
import json
import os
import shutil
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import (
    AgentProviderError,
    AgentProvidersConfig,
    CodexLoginConnection,
    CodexServiceConnection,
    NativeAgentDefinition,
    NativeAgentName,
    NativeAgentProfile,
    PiNativeConfigurationMismatch,
    PiSessionIntent,
)
from oh_goon.integrations.agent_native_execution import (
    codex_login_command,
    native_agent_command,
    verify_native_agent_executable,
)
from oh_goon.integrations.fleet_plan_native_steps import require_native_agent_compatibility
from oh_goon.runtime.agent_providers import (
    load_agent_providers,
    resolve_native_agent,
)
from tests.factories.pi_release import pi_release


def executable(path: Path) -> Path:
    path.write_bytes(b"#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize(
    "changed", ["runtime", "module", "manifest", "linked", "missing", "oversized", "foreign"]
)
def test_persistent_pi_rechecks_the_public_bundle_behind_an_unchanged_launcher(
    tmp_path: Path, changed: str
) -> None:
    package = tmp_path / "release"
    launcher = pi_release(package)
    runtime = launcher.with_name("cli-runtime.js")
    module = launcher.parent / "chunks/runtime.js"
    manifest = package / "package.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = AgentProvidersConfig.model_validate(
        {
            "providers": {
                "local": {"api": "openai-chat-completions", "base_url": "http://127.0.0.1:9/v1"}
            },
            "models": {"m": {"provider": "local", "model": "fixture"}},
            "native_agents": {"pi": {"executable": str(launcher), "runtime_roots": [str(package)]}},
            "native_profiles": {
                "rpc": {
                    "backend": "bubblewrap",
                    "allowed_agents": ["pi"],
                    "pi_rpc": True,
                    "inference_profile": "m",
                }
            },
        }
    )
    select = partial(
        resolve_native_agent,
        config,
        "pi",
        "rpc",
        workspace=workspace,
        environment={},
        session=PiSessionIntent(mode="new"),
    )
    initial = select()
    verify_native_agent_executable(initial)
    if changed == "linked":
        # A normal read through the symlink would see byte-identical code.
        original = module.rename(tmp_path / "unselected")
        module.symlink_to(original)
    elif changed == "missing":
        runtime.unlink()
    elif changed == "oversized":
        with module.open("r+b") as stream:
            stream.truncate(128 * 1024 * 1024)
    elif changed == "foreign":
        manifest.write_text(json.dumps({"name": "another-package", "version": "1.4.0"}))
    elif changed == "manifest":
        manifest.write_text(manifest.read_text().replace("1.4.0", "1.12.0"))
    else:
        (module if changed == "module" else runtime).write_text("export const value = 2;")
    with pytest.raises(PiNativeConfigurationMismatch):
        verify_native_agent_executable(initial)
    if changed in {"linked", "missing", "oversized", "foreign"}:
        with pytest.raises(PiNativeConfigurationMismatch):
            select()
    else:
        updated = select()
        assert initial.executable_sha256 == updated.executable_sha256
        assert initial.pi_runtime != updated.pi_runtime
        verify_native_agent_executable(updated)


@pytest.mark.parametrize(
    ("model", "effort"),
    [
        ("gpt-6-luna", "low"),
        ("gpt-6.1-sol", "ultra"),
        ("native-model", "unknown"),
        ("native-model", " native-effort "),
        ("native-model", "x" * 256),
    ],
    ids=["existing", "ultra", "client-owned", "unmodified", "bounded"],
)
@pytest.mark.parametrize("profile", (None, "signed-in"))
def test_codex_login_freezes_only_explicit_public_connection_facts(
    tmp_path: Path, model: str, effort: str, profile: str | None
) -> None:
    home = tmp_path / "native-home"
    home.mkdir()
    # A special file would hang an attempted credential read. Resolution must
    # only resolve the home; native Codex retains all authentication semantics.

    os.mkfifo(home / "auth.json")
    workspace = tmp_path / "repo"
    workspace.mkdir()
    executable(tmp_path / "codex")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "default_native_profile": "signed-in",
                "native_agents": {"codex": {"executable": "codex"}},
                "native_profiles": {
                    "signed-in": {
                        "backend": "local",
                        "codex_login": {
                            "home": "native-home",
                            "model": model,
                            "reasoning_effort": effort,
                        },
                    }
                },
            }
        )
    )
    config = load_agent_providers(catalog)
    catalog.unlink()
    selected = resolve_native_agent(config, "codex", profile, workspace=workspace, environment={})
    assert selected.connection is None
    assert selected.profile_name == "signed-in"
    assert selected.disclosure_recipients == ("codex",)
    assert selected.profile.codex_login is not None
    assert selected.profile.codex_login.home == str(home)
    assert selected.profile.codex_login.model == model
    assert selected.profile.codex_login.reasoning_effort == effort

    command = codex_login_command(
        selected,
        instructions=tmp_path / "prompt.txt",
        workspace=workspace,
        scratch=tmp_path / "scratch",
        read_roots=(),
    )
    settings: dict[str, object] = {}
    for index, argument in enumerate(command.argv):
        if argument == "-c":
            settings.update(tomllib.loads(command.argv[index + 1]))
    assert settings["model"] == model
    assert settings["model_reasoning_effort"] == effort


@pytest.mark.parametrize("invalid", ["agent", "arguments", "configuration", "workspace"])
def test_codex_login_rejects_conflicting_native_authority(tmp_path: Path, invalid: str) -> None:
    home = tmp_path / "native-home"
    home.mkdir()
    workspace = tmp_path / "repo"
    workspace.mkdir()
    agent = "pi" if invalid == "agent" else "codex"
    program = executable(tmp_path / agent)
    definition: dict[str, object] = {"executable": str(program)}
    if invalid == "arguments":
        definition["arguments"] = ["--model", "different-model"]
    if invalid == "configuration":
        definition["configuration_directory"] = str(home)
    config = AgentProvidersConfig.model_validate(
        {
            "native_agents": {agent: definition},
            "native_profiles": {
                "signed-in": {
                    "codex_login": {
                        "home": str(workspace if invalid == "workspace" else home),
                        "model": "gpt-6-luna",
                        "reasoning_effort": "low",
                    }
                }
            },
        }
    )
    with pytest.raises(AgentProviderError, match="Codex"):
        resolve_native_agent(config, agent, "signed-in", workspace=workspace, environment={})


def test_os_lookup_is_explicit_and_frozen_executable_is_verified(tmp_path: Path) -> None:
    program = executable(tmp_path / "pi")
    selected = resolve_native_agent(
        AgentProvidersConfig(),
        "pi",
        "local",
        workspace=tmp_path,
        environment={"PATH": str(tmp_path)},
    )
    assert selected.definition.executable == str(program)
    assert selected.executable_sha256 == hashlib.sha256(program.read_bytes()).hexdigest()
    assert selected.connection is None and selected.profile.backend == "local"
    verify_native_agent_executable(selected)
    program.write_bytes(b"#!/bin/sh\nexit 1\n")
    with pytest.raises(AgentProviderError, match="resolved identity"):
        verify_native_agent_executable(selected)


def test_catalog_paths_are_resolved_once_without_reading_native_settings(tmp_path: Path) -> None:
    executable(tmp_path / "native")
    configuration = tmp_path / "public-settings"
    configuration.mkdir()
    (configuration / "settings.json").write_text("NOT OH-GOON JSON")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "native_agents": {
                    "pi": {
                        "executable": "native",
                        "configuration_directory": "public-settings",
                        "runtime_roots": ["public-settings"],
                    }
                },
                "native_profiles": {"work": {"allowed_agents": ["pi"], "workspace_roots": ["."]}},
            }
        )
    )
    config = load_agent_providers(catalog)
    catalog.unlink()
    selected = resolve_native_agent(config, "pi", "work", workspace=tmp_path, environment={})
    assert selected.definition.configuration_directory == str(configuration)
    assert selected.definition.runtime_roots == (str(configuration),)
    assert selected.profile.workspace_roots == (str(tmp_path),)


def test_native_inference_selects_public_snapshot_without_reading_credentials(
    tmp_path: Path,
) -> None:
    program = executable(tmp_path / "pi")
    config = AgentProvidersConfig.model_validate(
        {
            "providers": {
                "host": {
                    "api": "openai-chat-completions",
                    "base_url": "https://example.com/v1",
                    "api_key_env": "NO_SUCH_SECRET",
                }
            },
            "models": {"approved": {"provider": "host", "model": "exact-native-model"}},
            "native_agents": {"pi": {"executable": str(program)}},
            "native_profiles": {"managed": {"inference_profile": "approved"}},
        }
    )
    selected = resolve_native_agent(config, "pi", "managed", workspace=tmp_path, environment={})
    assert selected.connection is not None
    assert selected.connection.selection.model == "exact-native-model"
    config.providers["host"].headers["X-Changed"] = "later"
    assert selected.connection.provider.headers == {}


@pytest.mark.parametrize("pi_rpc", [False, True])
def test_native_resolution_freezes_the_explicit_pi_rpc_profile(
    tmp_path: Path, pi_rpc: bool
) -> None:
    program = executable(tmp_path / "pi")
    config = AgentProvidersConfig.model_validate_json(
        json.dumps(
            {
                "providers": {
                    "broker": {
                        "api": "openai-chat-completions",
                        "base_url": "http://127.0.0.1:12345/v1",
                    }
                },
                "models": {"approved": {"provider": "broker", "model": "native-model"}},
                "native_agents": {"pi": {"executable": str(program)}},
                "native_profiles": {
                    "managed": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["pi"],
                        "inference_profile": "approved",
                        "pi_rpc": pi_rpc,
                    }
                },
            }
        )
    )
    selected = resolve_native_agent(config, "pi", "managed", workspace=tmp_path, environment={})
    require_native_agent_compatibility(selected)
    config.native_profiles["managed"] = NativeAgentProfile()
    assert selected.profile.pi_rpc is pi_rpc
    assert selected.profile.model_dump(mode="json").get("pi_rpc", False) is pi_rpc
    assert selected.profile.backend == "bubblewrap"
    assert selected.connection is not None and selected.connection.selection.model == "native-model"


@pytest.mark.parametrize("unsupported", ["interactive", "opencode", "codex"])
def test_pi_rpc_receiver_refuses_interactive_or_foreign_agent_before_native_work(
    tmp_path: Path, unsupported: str
) -> None:
    program = executable(tmp_path / "pi")
    config = AgentProvidersConfig.model_validate(
        {
            "providers": {
                "broker": {
                    "api": "openai-chat-completions",
                    "base_url": "http://127.0.0.1:12345/v1",
                }
            },
            "models": {"approved": {"provider": "broker", "model": "native-model"}},
            "native_agents": {"pi": {"executable": str(program)}},
            "native_profiles": {
                "rpc": {
                    "backend": "bubblewrap",
                    "allowed_agents": ["pi"],
                    "inference_profile": "approved",
                    "pi_rpc": True,
                }
            },
        }
    )
    selected = resolve_native_agent(config, "pi", "rpc", workspace=tmp_path, environment={})
    require_native_agent_compatibility(selected)
    if unsupported == "interactive":
        selected = replace(selected, interactive=True)
    else:
        selected = replace(selected, agent="opencode" if unsupported == "opencode" else "codex")
    with pytest.raises(FleetPlanInvalid, match="Pi RPC"):
        require_native_agent_compatibility(selected, terminal_available=True)


def test_reloaded_catalog_changes_only_fresh_native_selection(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    roots = [tmp_path / name for name in ("first-runtime", "second-runtime")]
    for root in roots:
        root.mkdir()
    programs = [executable(root / "pi") for root in roots]
    programs[1].write_bytes(b"#!/bin/sh\nexit 1\n")
    catalog = tmp_path / "providers.json"

    def write_catalog(name: str, index: int, api: str, thinking: str, temperature: float) -> None:
        catalog.write_text(
            json.dumps(
                {
                    "default_native_profile": name,
                    "default_model": name,
                    "providers": {
                        name: {
                            "api": api,
                            "base_url": f"http://127.0.0.1:{11001 + index}/v1",
                            "headers": {"X-Selection": name},
                        }
                    },
                    "models": {
                        name: {
                            "provider": name,
                            "model": name + "-model",
                            "parameters": {"temperature": temperature},
                        }
                    },
                    "native_agents": {
                        "pi": {
                            "executable": str(programs[index]),
                            "runtime_roots": [str(roots[index])],
                            "arguments": ["--thinking", thinking],
                        }
                    },
                    "native_profiles": {
                        name: {
                            "backend": "bubblewrap",
                            "inference_profile": name,
                            "workspace_roots": [str(workspace)],
                            "timeout_seconds": 30 + index,
                        }
                    },
                }
            )
        )

    write_catalog("first", 0, "openai-chat-completions", "low", 0.1)
    config = load_agent_providers(catalog)
    first = resolve_native_agent(config, "pi", None, workspace=workspace, environment={})
    assert first.connection is not None
    original = first.connection.resolve({})
    config.providers["first"].headers["X-Selection"] = "changed-after-selection"
    config.models["first"].parameters["temperature"] = 0.9

    # The new catalog deliberately contains none of the prior provider/profile.
    write_catalog("second", 1, "openai-responses", "high", 0.2)
    fresh = load_agent_providers(catalog)
    second = resolve_native_agent(fresh, "pi", None, workspace=workspace, environment={})
    catalog.write_text("no longer valid configuration")
    assert second.connection is not None
    assert first.connection.resolve({}) == original
    assert first.profile_name == "first" and second.profile_name == "second"
    assert first.definition.runtime_roots == (str(roots[0]),)
    assert second.definition.runtime_roots == (str(roots[1]),)
    assert first.profile.timeout_seconds == 30 and second.profile.timeout_seconds == 31
    assert first.connection.provider.headers == {"X-Selection": "first"}
    assert second.connection.provider.headers == {"X-Selection": "second"}
    for selected, index, api, thinking, temperature in (
        (first, 0, "openai-chat-completions", "low", 0.1),
        (second, 1, "openai-responses", "high", 0.2),
    ):
        verify_native_agent_executable(selected)
        prompt = tmp_path / f"prompt-{index}.json"
        prompt.write_text("{}")
        command = native_agent_command(
            selected, prompt_file=prompt, workspace=workspace, interactive=False
        )
        assert command.argv[0] == str(programs[index])
        assert command.argv[command.argv.index("--thinking") + 1] == thinking
        assert selected.connection is not None
        model = selected.connection.resolve({})
        assert model.provider.api == api
        assert model.provider.base_url == f"http://127.0.0.1:{11001 + index}/v1"
        assert model.model == selected.profile_name + "-model"
        assert json.loads(model.parameters_json) == {"temperature": temperature}


def test_native_alias_retarget_does_not_replace_or_rescue_a_frozen_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_program = executable(tmp_path / "first-pi")
    second_program = executable(tmp_path / "second-pi")
    second_program.write_bytes(b"#!/bin/sh\nexit 1\n")
    alias = tmp_path / "selected-pi"
    alias.symlink_to(first_program)
    catalog = tmp_path / "providers.json"
    catalog.write_text(json.dumps({"native_agents": {"pi": {"executable": str(alias)}}}))
    first = resolve_native_agent(
        load_agent_providers(catalog), "pi", "local", workspace=tmp_path, environment={}
    )
    verify_native_agent_executable(first)

    alias.unlink()
    alias.symlink_to(second_program)
    second = resolve_native_agent(
        load_agent_providers(catalog), "pi", "local", workspace=tmp_path, environment={}
    )
    assert first.definition.executable == str(first_program)
    assert second.definition.executable == str(second_program)
    assert first.executable_sha256 != second.executable_sha256
    verify_native_agent_executable(first)
    verify_native_agent_executable(second)

    # Neither the new catalog target nor an available PATH can rescue old work.
    (tmp_path / "pi").symlink_to(second_program)
    monkeypatch.setenv("PATH", str(tmp_path))
    first_program.unlink()
    with pytest.raises(AgentProviderError, match="resolved identity"):
        verify_native_agent_executable(first)
    verify_native_agent_executable(second)


def test_profile_rejects_escape_through_workspace_symlink(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    approved.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = approved / "alias"
    alias.symlink_to(outside, target_is_directory=True)
    config = AgentProvidersConfig(
        native_profiles={"local": NativeAgentProfile(workspace_roots=(str(approved),))}
    )
    with pytest.raises(AgentProviderError, match="outside"):
        resolve_native_agent(config, "pi", "local", workspace=alias, environment={})


@pytest.mark.parametrize(
    "agent,profile", [("unknown", "local"), ("pi", "missing"), ("pi", "local")]
)
def test_unknown_or_absent_native_selection_has_no_fallback(
    tmp_path: Path, agent: str, profile: str
) -> None:
    with pytest.raises(AgentProviderError):
        resolve_native_agent(
            AgentProvidersConfig(), agent, profile, workspace=tmp_path, environment={}
        )


def test_disallowed_native_agent_rejects_before_executable_discovery(tmp_path: Path) -> None:
    config = AgentProvidersConfig(
        native_profiles={"local": NativeAgentProfile(allowed_agents=("codex",))}
    )
    with pytest.raises(AgentProviderError, match="not allowed"):
        resolve_native_agent(config, "pi", "local", workspace=tmp_path, environment={})


def test_offline_default_selects_existing_bubblewrap_backend(tmp_path: Path) -> None:
    program = executable(tmp_path / "pi")
    config = AgentProvidersConfig(
        native_agents={"pi": NativeAgentDefinition(executable=str(program))}
    )
    selected = resolve_native_agent(
        config, "pi", "isolated-offline", workspace=tmp_path, environment={}
    )
    assert selected.profile.backend == "bubblewrap"
    assert selected.connection is None


def test_managed_default_uses_explicit_default_model_once(tmp_path: Path) -> None:
    program = executable(tmp_path / "pi")
    config = AgentProvidersConfig.model_validate(
        {
            "default_model": "approved",
            "providers": {
                "host": {"api": "openai-chat-completions", "base_url": "http://127.0.0.1:12345/v1"}
            },
            "models": {"approved": {"provider": "host", "model": "native-model"}},
            "native_agents": {"pi": {"executable": str(program)}},
        }
    )
    selected = resolve_native_agent(
        config, "pi", "isolated-managed", workspace=tmp_path, environment={}
    )
    assert selected.profile.backend == "bubblewrap"
    assert selected.profile.inference_profile == "approved"
    assert selected.connection is not None and selected.connection.selection.model == "native-model"
    config.models["approved"].parameters["later"] = True
    assert selected.connection.selection.parameters == {}


def test_managed_default_without_model_does_not_discover_or_choose_one(tmp_path: Path) -> None:
    program = executable(tmp_path / "pi")
    config = AgentProvidersConfig(
        native_agents={"pi": NativeAgentDefinition(executable=str(program))}
    )
    selected = resolve_native_agent(
        config, "pi", "isolated-managed", workspace=tmp_path, environment={}
    )
    assert selected.profile.backend == "bubblewrap" and selected.connection is None


def test_explicit_named_profile_is_not_replaced_by_managed_builtin(tmp_path: Path) -> None:
    program = executable(tmp_path / "pi")
    profile = NativeAgentProfile(backend="local", allowed_agents=("pi",), timeout_seconds=123)
    config = AgentProvidersConfig(
        default_native_profile="catalog",
        native_agents={"pi": NativeAgentDefinition(executable=str(program))},
        native_profiles={
            "isolated-managed": profile,
            "catalog": NativeAgentProfile(backend="bubblewrap"),
        },
    )
    selected = resolve_native_agent(
        config, "pi", "isolated-managed", workspace=tmp_path, environment={}
    )
    assert selected.profile == profile
    assert selected.profile_name == "isolated-managed"
    default = resolve_native_agent(config, "pi", None, workspace=tmp_path, environment={})
    assert default.profile_name == "catalog" and default.profile.backend == "bubblewrap"


def test_nonexecutable_native_file_is_not_admitted(tmp_path: Path) -> None:
    program = tmp_path / "pi"
    program.write_text("not executable")
    config = AgentProvidersConfig(
        native_agents={"pi": NativeAgentDefinition(executable=str(program))}
    )
    with pytest.raises(AgentProviderError, match="unavailable"):
        resolve_native_agent(config, "pi", "local", workspace=tmp_path, environment={})


@pytest.mark.parametrize("arguments", [("--api-key", "PRIVATE-KEY"), ("--api-key=PRIVATE-KEY",)])
def test_pi_literal_credentials_reject_before_executable_discovery(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    config = AgentProvidersConfig(native_agents={"pi": NativeAgentDefinition(arguments=arguments)})
    with pytest.raises(AgentProviderError, match="credentials") as captured:
        resolve_native_agent(config, "pi", "local", workspace=tmp_path, environment={})
    assert "PRIVATE-KEY" not in str(captured.value)


@pytest.mark.parametrize(
    "arguments",
    [("--",), ("--session", "PRIVATE-history"), ("--thinking",), ("@PRIVATE-task",)],
)
def test_pi_owned_arguments_reject_before_unavailable_native_resources(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    config = AgentProvidersConfig(
        native_agents={
            "pi": NativeAgentDefinition(
                executable=str(tmp_path / "unavailable-pi"),
                configuration_directory=str(tmp_path / "unavailable-config"),
                arguments=arguments,
            )
        }
    )
    with pytest.raises(AgentProviderError, match="Native Pi") as refused:
        resolve_native_agent(config, "pi", "local", workspace=tmp_path, environment={})
    assert "PRIVATE" not in str(refused.value)


def test_forged_protected_login_rejects_before_native_home_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import oh_goon.runtime.agent_providers as provider_owner

    workspace = tmp_path / "repo"
    workspace.mkdir()
    login = CodexLoginConnection(
        home="/never-inspect-native-state", model="native", reasoning_effort="ultra"
    )
    profile = NativeAgentProfile.model_construct(
        backend="bubblewrap", sandbox_owner="execution_backend", codex_login=login
    )
    config = AgentProvidersConfig().model_copy(update={"native_profiles": {"protected": profile}})
    monkeypatch.setattr(
        provider_owner,
        "_existing_native_path",
        lambda *args, **kwargs: pytest.fail("native state inspected before rejection"),
    )
    with pytest.raises(AgentProviderError, match="qualified service connection"):
        resolve_native_agent(config, "codex", "protected", workspace=workspace, environment={})


@pytest.mark.parametrize("agent", ["codex", "opencode"])
def test_native_configuration_directory_rejects_before_file_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: NativeAgentName
) -> None:
    import oh_goon.runtime.agent_providers as provider_owner

    workspace = tmp_path / "repo"
    workspace.mkdir()
    config = AgentProvidersConfig(
        native_agents={agent: NativeAgentDefinition(configuration_directory="/private/native")}
    )
    monkeypatch.setattr(
        provider_owner,
        "_existing_native_path",
        lambda *args, **kwargs: pytest.fail("native configuration inspected before rejection"),
    )
    with pytest.raises(AgentProviderError, match="configuration remain service-owned"):
        resolve_native_agent(config, agent, "local", workspace=workspace, environment={})


@pytest.mark.parametrize("agent", ["codex", "opencode"])
def test_catalog_rejects_native_configuration_before_resolving_any_native_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str
) -> None:
    import oh_goon.runtime.agent_providers as provider_owner

    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps({"native_agents": {agent: {"configuration_directory": "private-native-state"}}})
    )
    monkeypatch.setattr(
        provider_owner,
        "_configuration_path",
        lambda *args, **kwargs: pytest.fail("native state path resolved before rejection"),
    )
    with pytest.raises(AgentProviderError, match="configuration remain service-owned"):
        load_agent_providers(catalog)


@pytest.mark.parametrize("agent", ["opencode", "pi"])
def test_unqualified_harness_backend_delegation_rejects_before_work(
    tmp_path: Path, agent: str
) -> None:
    program = executable(tmp_path / agent)
    config = AgentProvidersConfig.model_validate(
        {
            "native_agents": {agent: {"executable": str(program)}},
            "native_profiles": {
                "protected": {"backend": "bubblewrap", "sandbox_owner": "execution_backend"}
            },
        }
    )
    with pytest.raises(AgentProviderError, match="not qualified"):
        resolve_native_agent(config, agent, "protected", workspace=tmp_path, environment={})


@pytest.mark.parametrize(
    "arguments",
    [
        ("--sandbox", "read-only"),
        ("-sworkspace-write",),
        ("--dangerously-bypass-approvals-and-sandbox",),
        ("--approve-for-me",),
    ],
)
def test_backend_delegation_rejects_competing_native_policy_arguments(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    program = executable(tmp_path / "codex")
    config = AgentProvidersConfig.model_validate_json(
        json.dumps(
            {
                "native_agents": {
                    "codex": {"executable": str(program), "arguments": list(arguments)}
                },
                "native_profiles": {
                    "protected": {"backend": "bubblewrap", "sandbox_owner": "execution_backend"}
                },
            }
        )
    )
    with pytest.raises(AgentProviderError, match="owns the native sandbox selection"):
        resolve_native_agent(config, "codex", "protected", workspace=tmp_path, environment={})


def test_codex_service_resolution_freezes_public_facts_without_native_state_or_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = executable(tmp_path / "codex")
    workspace = tmp_path / "repo"
    workspace.mkdir()
    native_home = tmp_path / "native-owned"
    native_home.mkdir()
    os.mkfifo(native_home / "auth.json")
    os.mkfifo(native_home / "config.toml")
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "native_agents": {"codex": {"executable": "codex", "runtime_roots": ["codex"]}},
                "native_profiles": {
                    "service": {
                        "codex_service": {
                            "home": "native-owned",
                            "model": "native-model",
                            "reasoning_effort": " native-effort ",
                        }
                    }
                },
            }
        )
    )
    config = load_agent_providers(catalog)
    catalog.unlink()
    monkeypatch.setattr(Path, "home", lambda: pytest.fail("native home was discovered"))
    monkeypatch.setattr(
        shutil,
        "which",
        lambda *args, **kwargs: pytest.fail("explicit executable was rediscovered"),
    )

    class UnreadEnvironment(Mapping[str, str]):
        def __getitem__(self, key: str) -> str:
            pytest.fail("native service selection read ambient environment")

        def __iter__(self) -> Iterator[str]:
            pytest.fail("native service selection enumerated ambient environment")

        def __len__(self) -> int:
            pytest.fail("native service selection inspected ambient environment")

    selected = resolve_native_agent(
        config, "codex", "service", workspace=workspace, environment=UnreadEnvironment()
    )
    assert selected.definition.executable == str(program)
    assert selected.definition.runtime_roots == (str(program),)
    assert selected.executable_sha256 == hashlib.sha256(program.read_bytes()).hexdigest()
    assert selected.profile.codex_service is not None
    assert selected.profile.codex_service.home == str(native_home)
    assert selected.profile.codex_service.model == "native-model"
    assert selected.profile.codex_service.reasoning_effort == " native-effort "
    assert selected.connection is None and selected.profile.codex_login is None
    assert selected.disclosure_recipients == ("codex",)
    config.native_profiles["service"] = NativeAgentProfile()
    assert selected.profile.codex_service is not None


@pytest.mark.parametrize("invalid", ["agent", "arguments", "backend", "broker", "login"])
def test_codex_service_conflicts_reject_before_native_path_or_executable_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    import oh_goon.runtime.agent_providers as provider_owner

    workspace = tmp_path / "repo"
    workspace.mkdir()
    service = CodexServiceConnection(
        home="/never-inspect-native-state", model="native", reasoning_effort="ultra"
    )
    profile = NativeAgentProfile(codex_service=service)
    if invalid == "backend":
        profile = profile.model_copy(update={"backend": "bubblewrap"})
    elif invalid == "broker":
        profile = profile.model_copy(update={"inference_profile": "managed"})
    elif invalid == "login":
        profile = profile.model_copy(
            update={
                "codex_login": CodexLoginConnection(
                    home="/never-inspect-native-state", model="native", reasoning_effort="ultra"
                )
            }
        )
    agent = "pi" if invalid == "agent" else "codex"
    definition = NativeAgentDefinition(
        arguments=("--model", "other") if invalid == "arguments" else ()
    )
    config = AgentProvidersConfig().model_copy(
        update={"native_agents": {agent: definition}, "native_profiles": {"service": profile}}
    )
    monkeypatch.setattr(
        provider_owner,
        "_existing_native_path",
        lambda *args, **kwargs: pytest.fail("native path inspected before rejection"),
    )
    monkeypatch.setattr(
        shutil,
        "which",
        lambda *args, **kwargs: pytest.fail("native executable discovered before rejection"),
    )
    with pytest.raises(AgentProviderError, match="Codex service"):
        resolve_native_agent(config, agent, "service", workspace=workspace, environment={})


@pytest.mark.parametrize(
    "overlap",
    [
        "workspace-equal",
        "workspace-parent",
        "workspace-child",
        "executable",
        "runtime-equal",
        "runtime-parent",
        "runtime-child",
        "runtime-alias",
    ],
)
def test_codex_service_native_directory_overlap_rejects_before_any_executable_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overlap: str
) -> None:
    import oh_goon.runtime.agent_providers as provider_owner

    workspace = tmp_path / "repo"
    workspace.mkdir()
    native_home = tmp_path / "native-owned"
    native_home.mkdir()
    os.mkfifo(native_home / "auth.json")
    os.mkfifo(native_home / "config.toml")
    program = executable(tmp_path / "codex")
    roots: tuple[str, ...] = ()
    if overlap == "workspace-equal":
        native_home = workspace
    elif overlap == "workspace-parent":
        native_home = tmp_path
    elif overlap == "workspace-child":
        native_home = workspace / "native-owned"
        native_home.mkdir()
    elif overlap == "executable":
        program = executable(native_home / "codex")
    elif overlap == "runtime-equal":
        roots = (str(native_home),)
    elif overlap == "runtime-parent":
        roots = (str(tmp_path),)
    elif overlap == "runtime-child":
        child = native_home / "runtime"
        child.mkdir()
        roots = (str(child),)
    else:
        alias = tmp_path / "runtime-alias"
        alias.symlink_to(native_home, target_is_directory=True)
        roots = (str(alias),)
    config = AgentProvidersConfig(
        native_agents={
            "codex": NativeAgentDefinition(executable=str(program), runtime_roots=roots)
        },
        native_profiles={
            "service": NativeAgentProfile(
                codex_service=CodexServiceConnection(
                    home=str(native_home), model="native", reasoning_effort="ultra"
                )
            )
        },
    )
    monkeypatch.setattr(
        provider_owner,
        "native_executable_sha256",
        lambda *args: pytest.fail("file bytes were read before native state separation"),
    )
    with pytest.raises(AgentProviderError, match="authentication home"):
        resolve_native_agent(config, "codex", "service", workspace=workspace, environment={})


@pytest.mark.parametrize(
    "override",
    [
        {"settings": {"baseURL": "https://other.invalid"}},
        {"models": {"second-free": {"modelID": "billed"}}},
        {"models": {"second-free": {"disabled": True}}},
        {"models": {"first-free": {"headers": {"X-Routing": "changed"}}}},
        {"models": {"first-free": {"disabled": False}, "second-free": {"disabled": False}}},
    ],
)
def test_approved_native_review_keeps_the_builtin_provider_and_actual_model_ids(
    tmp_path: Path, override: dict[str, dict[str, object]]
) -> None:
    import json

    from oh_goon.runtime.agent_providers import require_native_review_catalog

    workspace = tmp_path / "work"
    workspace.mkdir()
    config = tmp_path / ".config/opencode/opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"providers": {"opencode": override}}))
    program = tmp_path / "opencode"
    program.write_text("#!/bin/sh\\nexit 1\\n")
    program.chmod(0o755)
    catalog = tmp_path / "providers.json"
    catalog.write_text(
        json.dumps(
            {
                "native_agents": {"opencode": {"executable": str(program)}},
                "native_profiles": {
                    "test": {
                        "backend": "bubblewrap",
                        "allowed_agents": ["opencode"],
                        "native_model": "opencode/first-free",
                    }
                },
            }
        )
    )
    native = resolve_native_agent(
        load_agent_providers(catalog),
        "opencode",
        "test",
        workspace=workspace,
        environment={"HOME": str(tmp_path)},
    )
    if len(override.get("models", {})) == 2:
        require_native_review_catalog(native, ("opencode/second-free",))
    else:
        with pytest.raises(AgentProviderError):
            require_native_review_catalog(native, ("opencode/second-free",))


def test_native_pi_binds_the_selected_node_and_rejects_replacement(tmp_path: Path) -> None:
    tools = tmp_path / "toolchain"
    repo = tmp_path / "repo"
    tools.mkdir()
    repo.mkdir()
    executable(tools / "pi")
    node = executable(tools / "node")
    catalog = AgentProvidersConfig(
        native_profiles={
            "selected": NativeAgentProfile(
                backend="bubblewrap", allowed_agents=("pi",), native_model="fixture/model"
            )
        }
    )
    env = {"PATH": str(tools), "HOME": str(tmp_path / "operator")}
    selected = resolve_native_agent(catalog, "pi", "selected", workspace=repo, environment=env)
    assert selected.cli_state is not None
    assert selected.cli_state.node_runtime == (
        str(node),
        hashlib.sha256(node.read_bytes()).hexdigest(),
    )
    verify_native_agent_executable(selected)
    node.write_bytes(b"#!/bin/sh\nexit 12\n")
    with pytest.raises(AgentProviderError, match="resolved identity"):
        verify_native_agent_executable(selected)
    executable(repo / "node")
    with pytest.raises(AgentProviderError, match="workspace"):
        resolve_native_agent(
            catalog,
            "pi",
            "selected",
            workspace=repo,
            environment={**env, "PATH": os.pathsep.join((str(repo), str(tools)))},
        )
