"""Resolve and publish one provider catalog without connecting to provider services."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from oh_goon.core.models.agent_providers import (
    DEFAULT_NATIVE_AGENT,
    DEFAULT_NATIVE_AGENT_PROFILE,
    NATIVE_AGENT_PREFERENCE,
    NATIVE_MODEL,
    AgentConnection,
    AgentModel,
    AgentProvider,
    AgentProviderError,
    AgentProvidersConfig,
    NativeAgentDefinition,
    NativeAgentName,
    NativeAgentProfile,
    NativeCLIState,
    PiSessionIntent,
    ResolvedNativeAgent,
    require_pi_session_execution,
)
from oh_goon.integrations.agent_native_execution import (
    OPENCODE_PACKAGES,
    native_catalog_version_supported,
    native_cli_version,
    native_executable_sha256,
    require_codex_authentication_home_separation,
    validate_native_agent_arguments,
)
from oh_goon.integrations.agent_pi_runtime import pi_runtime_identity
from oh_goon.integrations.exact_file_write import (
    exact_file_write_lock,
    prepared_text_file,
    publish_text_file,
    replace_prepared_file,
    require_expected_exact_file_revision,
)

_MAX_CONFIG_BYTES = 262_144


@dataclass(frozen=True, slots=True)
class AgentProviderCatalog:
    """One bounded authored catalog and its exact publication revision."""

    config: AgentProvidersConfig
    revision: str | None


def agent_providers_path(
    environment: Mapping[str, str], explicit: Path | None = None, *, resolve: bool = True
) -> Path:
    if explicit is not None:
        path = explicit
    elif environment.get("OH_GOON_PROVIDERS_FILE"):
        path = Path(environment["OH_GOON_PROVIDERS_FILE"])
    else:
        if os.name == "nt" and environment.get("APPDATA"):
            base = Path(environment["APPDATA"])
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            config_home = environment.get("XDG_CONFIG_HOME")
            base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
        path = base / "oh-goon" / "providers.json"
    expanded = path.expanduser()
    return expanded.resolve() if resolve else expanded.absolute()


def _json_fields(items: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError("duplicate configuration field")
        result[name] = value
    return result


def _opencode_global_config_paths(environment: Mapping[str, str]) -> list[Path]:
    """Supported user-level OpenCode sources. Ambiguous selections are refused."""
    home = Path(environment["HOME"]) if environment.get("HOME") else Path.home()
    candidates = [home / ".opencode" / "opencode.json"]
    config_home = environment.get("XDG_CONFIG_HOME")
    base = Path(config_home).expanduser() if config_home else home / ".config"
    candidates.extend([base / "opencode" / "opencode.json", base / "opencode" / "opencode.jsonc"])
    return candidates


def _strip_jsonc_comments(text: str) -> str:
    """Remove JSONC comments and trailing commas outside strings."""
    out: list[str] = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == "/" and index + 1 < len(text) and text[index + 1] == "/":
            while index < len(text) and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < len(text) and text[index + 1] == "*":
            index += 2
            while index + 1 < len(text) and text[index : index + 2] != "*/":
                index += 1
            if index + 1 >= len(text):
                raise ValueError("Unterminated OpenCode configuration comment")
            index += 2
            continue
        if char in "}]":
            cursor = len(out) - 1
            while cursor >= 0 and out[cursor].isspace():
                cursor -= 1
            if cursor >= 0 and out[cursor] == ",":
                out[cursor] = " "
        out.append(char)
        index += 1
    return "".join(out)


class OpenCodeSelectionError(AgentProviderError):
    """The native selection cannot be represented by one approved managed route."""

    code = "OPENCODE_SELECTION_REQUIRED"


_OPENCODE_OVERRIDE_KEYS = ("OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR")


def opencode_config_observation(environment: Mapping[str, str]) -> dict[str, Any]:
    """Read-only discovery of user-level OpenCode configuration sources.

    Startup diagnostics report this before admission so a host with more
    than one global config (for example both ``~/.opencode/opencode.json``
    and ``$XDG_CONFIG_HOME/opencode/opencode.jsonc``) fails with the
    discovered paths instead of a bare ambiguity refusal. Configuration
    override environment variables take precedence and are reported
    separately; their contents are never read here.
    """
    override = any(environment.get(key) for key in _OPENCODE_OVERRIDE_KEYS)
    sources = (
        []
        if override
        else [str(p) for p in _opencode_global_config_paths(environment) if p.is_file()]
    )
    return {
        "sources": sources,
        "selected": sources[0] if len(sources) == 1 else None,
        "ambiguous": len(sources) > 1,
        "override": override,
    }


def _opencode_source(environment: Mapping[str, str]) -> Path | None:
    """Identify a single supported native config, never the login store."""
    observation = opencode_config_observation(environment)
    if observation["override"]:
        raise OpenCodeSelectionError(
            "Select an explicit profile for OpenCode configuration overrides"
        )
    if observation["ambiguous"]:
        raise OpenCodeSelectionError(
            "Multiple user-level OpenCode configurations found: "
            + ", ".join(observation["sources"])
            + ". Keep exactly one user-level OpenCode configuration "
            "(for example ~/.opencode/opencode.json); remove or move the others."
        )
    return Path(observation["selected"]) if observation["selected"] else None


def _read_model_settings(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_CONFIG_BYTES + 1)
        if len(raw) > _MAX_CONFIG_BYTES:
            raise ValueError("Configuration exceeds the size limit")
        text = raw.decode("utf-8")
        data = json.loads(
            _strip_jsonc_comments(text) if path.suffix == ".jsonc" else text,
            object_pairs_hook=_json_fields,
        )
        if not isinstance(data, dict):
            raise ValueError("invalid native configuration")
        return data
    except (OSError, ValueError, TypeError, RecursionError):
        raise NativeModelSelectionError("Cannot read the selected native settings") from None


class NativeModelSelectionError(AgentProviderError):
    code = "NATIVE_MODEL_SELECTION_REQUIRED"


def native_draft_selection(environment: Mapping[str, str]) -> tuple[NativeAgentName, str]:
    """Project only a saved profile choice. Drafts never discover credentials or admit work."""
    catalog = read_agent_provider_catalog(agent_providers_path(environment), missing_ok=True).config
    name = catalog.default_native_profile
    if name is None:
        return DEFAULT_NATIVE_AGENT, DEFAULT_NATIVE_AGENT_PROFILE
    profile = catalog.native_profiles[name]
    for agent in NATIVE_AGENT_PREFERENCE:
        if agent in profile.allowed_agents:
            return agent, name
    raise AgentProviderError("The configured native default allows no harness")


def _pi_agent_directory(environment: Mapping[str, str]) -> Path:
    return Path(
        environment.get("PI_CODING_AGENT_DIR")
        or Path(environment.get("HOME") or Path.home()) / ".pi/agent"
    )


def _native_cli_state(
    harness: NativeAgentName,
    environment: Mapping[str, str],
    workspace: Path | None,
    *,
    selected_model: str,
) -> tuple[NativeCLIState, dict[str, Any]]:
    """Bind the harness's supported global sources. Only the CLI opens its account."""
    home = Path(environment.get("HOME") or Path.home())
    if harness == "pi":
        directory = _pi_agent_directory(environment)
        settings = [directory / name for name in ("settings.json", "models.json")]
        account = directory / "auth.json"
    else:
        try:
            source = _opencode_source(environment)
        except OpenCodeSelectionError as exc:
            # Preserve the discovered paths/remedy; a bare "select one"
            # refusal forced operators to re-investigate the host layout.
            raise NativeModelSelectionError(str(exc)) from None
        settings = [source] if source is not None else []
        account = Path(environment.get("XDG_DATA_HOME") or home / ".local/share") / "opencode"
    files = []
    if harness == "opencode":
        if workspace is not None and account.is_relative_to(workspace):
            raise AgentProviderError("Native state must be outside the selected workspace")
        account = account / "auth.json"
    auth_identity = None
    for path in (*settings, account):
        if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
            raise AgentProviderError(
                "Native settings and account locations require direct absolute paths"
            )
        if workspace is not None and (
            path.is_relative_to(workspace) or workspace.is_relative_to(path)
        ):
            raise AgentProviderError("Native state must be outside the selected workspace")
        if not path.exists():
            continue
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise AgentProviderError("Native state requires regular, independent files")
        if path == account:
            auth_identity = (
                metadata.st_dev,
                metadata.st_ino,
                metadata.st_size,
                metadata.st_mtime_ns,
            )
        else:
            files.append(
                (
                    str(path),
                    metadata.st_dev,
                    metadata.st_ino,
                    metadata.st_size,
                    metadata.st_mtime_ns,
                )
            )
    default_source = next((Path(p) for p, *_ in files if Path(p).name != "models.json"), None)
    data = (
        _read_model_settings(default_source)
        if default_source and (harness == "opencode" or selected_model == "default")
        else {}
    )
    effective = data.get("model") if selected_model == "default" else selected_model
    credentials = _native_credential_references(
        harness,
        settings,
        home,
        workspace=workspace,
        data=data,
        provider_name=effective.partition("/")[0] if isinstance(effective, str) else "",
    )
    node_runtime = None
    if harness == "pi" and environment.get("PATH"):
        program = shutil.which("node", path=environment["PATH"])
        if program is not None:
            node = _existing_native_path(program, directory=False)
            if workspace is not None and node.is_relative_to(workspace):
                raise AgentProviderError("Pi's Node runtime cannot come from the target workspace")
            node_runtime = (str(node), native_executable_sha256(node))
    return NativeCLIState(
        configuration=tuple(files),
        credentials=credentials,
        account=str(account) if auth_identity else None,
        account_identity=auth_identity,
        node_runtime=node_runtime,
    ), data


_FILE_REFERENCE = re.compile(r"\{file:([^{}]+)\}")


def _native_credential_references(
    harness: NativeAgentName,
    settings: list[Path],
    home: Path,
    *,
    workspace: Path | None,
    data: dict[str, Any],
    provider_name: str,
) -> tuple[tuple[str, str, int, int, int, int], ...]:
    """Bind only native OpenCode provider key files inside its configuration roots."""
    if harness != "opencode" or not settings:
        return ()
    source = settings[0]
    providers = data.get("providers")
    if not isinstance(providers, dict):
        return ()
    provider = providers.get(provider_name)
    options = provider.get("settings") if isinstance(provider, dict) else None
    key = options.get("apiKey") if isinstance(options, dict) else None
    if not isinstance(key, str) or "{file:" not in key:
        return ()
    match = _FILE_REFERENCE.fullmatch(key)
    if not match:
        raise AgentProviderError("Unsupported native credential reference")
    reference = match[1]
    base = source.parent
    guest = Path("/config/opencode")
    for allowed in (".config/opencode", ".opencode"):
        if reference.startswith(f"~/{allowed}/"):
            base = home / allowed
            guest = Path("/home/fleet") / allowed
            reference = reference[len(allowed) + 3 :]
            break
    relative = Path(reference)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or reference.startswith("~")
        or "\x00" in reference
    ):
        raise AgentProviderError("Unsafe native credential reference")
    path = base / relative
    target = guest / relative
    try:
        metadata = path.lstat()
        if (
            not path.is_absolute()
            or path.resolve(strict=True) != path
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_size > 65536
            or path in settings
            or workspace is not None
            and path.is_relative_to(workspace)
        ):
            raise AgentProviderError("Unsafe native credential file")
    except (OSError, RuntimeError):
        raise AgentProviderError("Native credential file unavailable") from None
    return (
        (
            str(path),
            str(target),
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
        ),
    )


def bind_native_profile(
    profile: NativeAgentProfile,
    environment: Mapping[str, str],
    *,
    workspace: Path | None = None,
) -> tuple[NativeAgentProfile, NativeCLIState]:
    """Observe supported global sources once and pin the effective model for this admission."""
    harness = profile.allowed_agents[0]
    if harness not in {"opencode", "pi"} or profile.native_model is None:
        raise NativeModelSelectionError("Native catalog selection requires OpenCode or Pi")
    state, data = _native_cli_state(
        harness, environment, workspace, selected_model=profile.native_model
    )
    if profile.native_model != "default":
        return profile, state
    source = next((Path(p) for p, *_ in state.configuration if Path(p).name != "models.json"), None)
    if source is None:
        raise NativeModelSelectionError("Set the native default or supply --model")
    model = data.get("model")
    if harness == "pi":
        provider, name = data.get("defaultProvider"), data.get("defaultModel")
        if not isinstance(provider, str) or not isinstance(name, str):
            raise NativeModelSelectionError("Select a model in Pi or pass an explicit --model")
        model = f"{provider}/{name}"
    if not isinstance(model, str) or not NATIVE_MODEL.fullmatch(model):
        raise NativeModelSelectionError("Select an exact native provider/model for disclosure")
    return profile.model_copy(update={"native_model": model}), state


def require_native_review_catalog(selected: ResolvedNativeAgent, models: tuple[str, ...]) -> None:
    """An explicit approval cannot turn a custom route or disabled alias into a free model."""
    if not selected.cli_state or not selected.cli_state.configuration:
        return
    (source,) = selected.cli_state.configuration
    data = _read_model_settings(Path(source[0]))
    providers = data.get("providers", {})
    entry = providers.get("opencode", {}) if isinstance(providers, dict) else None
    if not isinstance(entry, dict) or set(entry) - {"models", "name"}:
        raise AgentProviderError(
            "Native review alternatives require the built-in OpenCode provider"
        )
    configured = entry.get("models", {})
    if not isinstance(configured, dict):
        raise AgentProviderError("Invalid OpenCode model settings")
    for item in (selected.profile.native_model, *models):
        assert item is not None
        options = configured.get(item.partition("/")[2], {})
        if (
            not isinstance(options, dict)
            or set(options) - {"disabled", "name"}
            or options.get("disabled", False) is not False
        ):
            raise AgentProviderError(
                "Review failover cannot select a disabled model or custom provider mapping"
            )


def derive_opencode_inference(
    config: AgentProvidersConfig, *, environment: Mapping[str, str], api_key_env: str | None = None
) -> tuple[AgentProvidersConfig, str]:
    """Bind one unambiguous user-level OpenCode selection at setup only.

    The native session store and inline values are never imported. A managed
    profile can transport a named credential reference to the original broker.
    """
    source = _opencode_source(environment)
    if source is None:
        raise OpenCodeSelectionError("One unambiguous OpenCode source is required")
    try:
        data = _read_model_settings(source)
    except NativeModelSelectionError:
        raise OpenCodeSelectionError("Cannot read the native OpenCode configuration") from None
    try:
        provider_name, alias = data["model"].split("/", 1)
        entry = data["providers"][provider_name]
        settings = entry["settings"]
        model = entry["models"][alias].get("modelID", alias)
        package = entry.get("package", OPENCODE_PACKAGES["openai-chat-completions"])
        api = next(key for key, value in OPENCODE_PACKAGES.items() if value == package)
        names = entry.get("env", [])
        if api_key_env is None:
            if "apiKey" in settings or not isinstance(names, list) or len(names) > 1:
                raise OpenCodeSelectionError("Explicit credential selection required")
            if names:
                api_key_env = names[0]
                if not isinstance(api_key_env, str):
                    raise OpenCodeSelectionError("Invalid credential reference")
        if settings.get("headers") or entry.get("headers"):
            raise OpenCodeSelectionError("Custom headers require explicit managed configuration")
        provider = AgentProvider(api=api, base_url=settings["baseURL"], api_key_env=api_key_env)
        provider.require_exportable_credentials()
        selection = AgentModel(provider=provider_name, model=model)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        StopIteration,
    ):
        raise OpenCodeSelectionError("Cannot derive the OpenCode connection") from None
    existing = config.providers.get(provider_name)
    if existing is not None:
        if (
            existing.api != provider.api
            or existing.base_url != provider.base_url
            or existing.api_key_env != provider.api_key_env
            or existing.api_key_file is not None
            or existing.headers
            or existing.headers_from_env
        ):
            raise OpenCodeSelectionError(
                "OpenCode endpoint, protocol or credential reference changed"
            )
        for name, saved in config.models.items():
            if saved.provider == provider_name and saved.model == model:
                return config, name
    name = re.sub(r"[^a-zA-Z0-9_-]", "-", f"{provider_name}-{alias}")[:64]
    if name in config.models:
        raise OpenCodeSelectionError("The derived name already exists for a different selection")
    return AgentProvidersConfig.model_validate(
        {
            **config.model_dump(mode="python", by_alias=True, exclude_unset=True),
            "providers": {**config.providers, provider_name: provider},
            "models": {**config.models, name: selection},
            "default_model": config.default_model or name,
        }
    ), name


def _catalog_authoring_metadata(path: Path) -> os.stat_result | None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
        or metadata.st_size > _MAX_CONFIG_BYTES
    ):
        raise AgentProviderError(
            "Catalog authoring requires one bounded regular file without aliases"
        )
    return metadata


def require_agent_provider_authoring_paths(paths: tuple[Path, ...]) -> None:
    """Admit only the exact selected regular catalog/schema authoring paths."""
    for path in dict.fromkeys(paths):
        _catalog_authoring_metadata(path)


def read_agent_provider_catalog(
    path: Path, *, missing_ok: bool = False, for_authoring: bool = False
) -> AgentProviderCatalog:
    """Read authored values once, retaining relative paths for catalog updates."""
    try:
        if for_authoring:
            metadata = _catalog_authoring_metadata(path)
            if metadata is None:
                if missing_ok:
                    return AgentProviderCatalog(AgentProvidersConfig(), None)
                raise AgentProviderError("Selected catalog is unavailable for authoring")
            if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
                raise AgentProviderError(
                    "Safe catalog authoring requires native no-follow file operations"
                )
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                opened = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != 1
                    or (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino)
                ):
                    raise AgentProviderError("Selected catalog changed before its authoring read")
                with os.fdopen(descriptor, "rb", closefd=False) as stream:
                    data = stream.read(_MAX_CONFIG_BYTES + 1)
            finally:
                os.close(descriptor)
        else:
            if missing_ok and not path.exists():
                return AgentProviderCatalog(AgentProvidersConfig(), None)
            if not path.is_file():
                raise AgentProviderError(f"Cannot read provider configuration at {path}")
            with path.open("rb") as stream:
                data = stream.read(_MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise AgentProviderError(f"Cannot read provider configuration at {path}") from exc
    if len(data) > _MAX_CONFIG_BYTES:
        raise AgentProviderError("Provider configuration exceeds 262144 bytes")
    try:
        text = data.decode("utf-8")
        payload = (
            json.loads(text, object_pairs_hook=_json_fields)
            if path.suffix.lower() == ".json"
            else tomllib.loads(text)
        )
        config = AgentProvidersConfig.model_validate(payload)
    except ValidationError as exc:
        # Pydantic's normal display includes raw inputs, potentially including an
        # accidentally pasted credential. Report only the contract message.
        message = exc.errors(include_input=False, include_context=False, include_url=False)[0][
            "msg"
        ]
        raise AgentProviderError(f"Invalid provider configuration: {message}") from None
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise AgentProviderError(
            "Provider configuration must be valid UTF-8 JSON or TOML with unique keys"
        ) from exc
    if any(
        name in {"codex", "opencode"} and definition.configuration_directory is not None
        for name, definition in config.native_agents.items()
    ):
        raise AgentProviderError(
            "Native authentication and configuration remain service-owned; "
            "Codex/OpenCode configuration directories cannot be exposed to agent tools"
        )
    return AgentProviderCatalog(config, hashlib.sha256(data).hexdigest())


def load_agent_providers(path: Path) -> AgentProvidersConfig:
    return resolved_provider_catalog(path).config


def resolve_agent_provider_catalog(
    config: AgentProvidersConfig, path: Path
) -> AgentProvidersConfig:
    """Resolve the captured catalog's paths without another source read."""
    providers = {
        name: provider.model_copy(
            update={
                field: _configuration_path(path, value)
                for field, value in (
                    ("ca_file", provider.ca_file),
                    ("api_key_file", provider.api_key_file),
                )
                if value is not None
            }
        )
        for name, provider in config.providers.items()
    }
    native_agents = {
        name: definition.model_copy(
            update={
                "executable": _configuration_path(path, definition.executable),
                "runtime_roots": tuple(
                    str((path.parent / Path(root).expanduser()).resolve())
                    for root in definition.runtime_roots
                ),
                "configuration_directory": _configuration_path(
                    path, definition.configuration_directory
                ),
            }
        )
        for name, definition in config.native_agents.items()
    }
    native_profiles = {
        name: profile.model_copy(
            update={
                "codex_login": profile.codex_login.model_copy(
                    update={"home": _configuration_path(path, profile.codex_login.home)}
                )
                if profile.codex_login is not None
                else None,
                "codex_service": profile.codex_service.model_copy(
                    update={"home": _configuration_path(path, profile.codex_service.home)}
                )
                if profile.codex_service is not None
                else None,
                "workspace_roots": tuple(
                    _configuration_path(path, root) for root in profile.workspace_roots
                ),
            }
        )
        for name, profile in config.native_profiles.items()
    }
    return config.model_copy(
        update={
            "providers": providers,
            "native_agents": native_agents,
            "native_profiles": native_profiles,
        }
    )


def _configuration_path(catalog: Path, value: str | None) -> str | None:
    return None if value is None else str((catalog.parent / Path(value).expanduser()).resolve())


def _require_native_policy(
    name: NativeAgentName,
    definition: NativeAgentDefinition,
    profile: NativeAgentProfile,
    session: PiSessionIntent | None,
) -> None:
    """Reject incompatible roles, argument overrides and private mounts before tool lookup."""
    if profile.pi_rpc and name != "pi":
        raise AgentProviderError("Pi RPC requires Pi execution")
    require_pi_session_execution(session, agent=name, profile=profile, definition=definition)
    if name in {"codex", "opencode"} and definition.configuration_directory is not None:
        raise AgentProviderError(
            "Native authentication and configuration remain service-owned; "
            "Codex/OpenCode configuration directories cannot be exposed to agent tools"
        )
    service = profile.codex_service
    if service is not None and (
        name != "codex"
        or definition.arguments
        or definition.configuration_directory is not None
        or profile.codex_login is not None
        or profile.inference_profile is not None
        or profile.backend != "local"
        or profile.sandbox_owner != "harness"
    ):
        raise AgentProviderError(
            "Codex service requires Codex with its native tool sandbox and no login-home, "
            "broker inference or native argument/config overrides"
        )
    login = profile.codex_login
    if login is not None:
        if (
            name != "codex"
            or definition.arguments
            or definition.configuration_directory is not None
        ):
            raise AgentProviderError(
                "Codex login requires Codex with its typed connection and no native argument/config overrides"
            )
        if profile.backend != "local" or profile.sandbox_owner != "harness":
            raise AgentProviderError(
                "Protected native sign-in requires a qualified service connection; "
                "authentication and configuration files cannot be mounted into agent tools"
            )
    validate_native_agent_arguments(name, definition.arguments, sandbox_owner=profile.sandbox_owner)


def resolved_provider_catalog(path: Path, *, missing_ok: bool = False) -> AgentProviderCatalog:
    """Resolve relative references and record provenance from one bounded observation."""
    path = path.expanduser().resolve()
    observed = read_agent_provider_catalog(path, missing_ok=missing_ok)
    return AgentProviderCatalog(
        resolve_agent_provider_catalog(observed.config, path), observed.revision
    )


def resolve_native_agent(
    config: AgentProvidersConfig,
    agent: str | None,
    profile_name: str | None,
    *,
    workspace: Path,
    environment: Mapping[str, str],
    session: PiSessionIntent | None = None,
    native_model: str | None = None,
    providers_catalog_sha256: str | None = None,
) -> ResolvedNativeAgent:
    """Resolve one native program through OS lookup and explicit caller policy.

    The caller loads its catalog once, or explicitly selects an empty native
    catalog. Only a native default selection reads the harness model setting.
    Resolution never imports an account, queries model inventory or installs a tool.
    A workspace path is checked against policy, not promoted to workspace authority.
    """
    if agent is not None and agent not in NATIVE_AGENT_PREFERENCE:
        raise AgentProviderError("Select a supported native agent: opencode, pi or codex")
    if profile_name is None:
        profile_name = config.default_native_profile or DEFAULT_NATIVE_AGENT_PROFILE
    profile = config.native_profiles.get(profile_name)
    if profile is None:
        if profile_name == "local":
            profile = NativeAgentProfile(backend="local")
        elif profile_name == "isolated-offline":
            profile = NativeAgentProfile(backend="bubblewrap")
        elif profile_name == DEFAULT_NATIVE_AGENT_PROFILE:
            profile = NativeAgentProfile(
                backend="bubblewrap", inference_profile=config.default_model
            )
        else:
            raise AgentProviderError("Select a configured native execution profile")
    if native_model is not None:
        if profile.native_model is None or not NATIVE_MODEL.fullmatch(native_model):
            raise NativeModelSelectionError(
                "A model override requires a native profile and an exact provider/model"
            )
        profile = profile.model_copy(update={"native_model": native_model})
    # Resolve before admission. A missing executable can affect discovery,
    # but a failed invocation never changes the selected harness.
    if agent is None and session is not None:
        agent = "pi"
    choices = (agent,) if agent is not None else NATIVE_AGENT_PREFERENCE
    if not any(choice in profile.allowed_agents for choice in choices):
        raise AgentProviderError("Selected native agent is not allowed by the execution profile")
    try:
        selected_workspace = workspace.resolve(strict=True)
        if not selected_workspace.is_dir():
            raise OSError("not a directory")
        workspace_roots = tuple(
            _existing_native_path(root, directory=True) for root in profile.workspace_roots
        )
    except OSError:
        raise AgentProviderError(
            "Selected native workspace or policy root is unavailable"
        ) from None
    if workspace_roots and not any(
        selected_workspace.is_relative_to(root) for root in workspace_roots
    ):
        raise AgentProviderError(
            "Selected native workspace is outside the profile's workspace roots"
        )
    for name in choices:
        if name not in profile.allowed_agents:
            continue
        definition = config.native_agents.get(name, NativeAgentDefinition())
        _require_native_policy(name, definition, profile, session)
        executable = definition.executable or shutil.which(name, path=environment.get("PATH", ""))
        if executable is not None:
            break
    else:
        raise AgentProviderError("Selected native agent is not installed on the supplied PATH")
    cli_state = None
    if profile.native_model is not None:
        profile, cli_state = bind_native_profile(profile, environment, workspace=selected_workspace)
    service = profile.codex_service
    service_home = None
    if service is not None:
        try:
            service_home = _existing_native_path(service.home, directory=True)
        except OSError:
            raise AgentProviderError(
                "Selected Codex service state directory is unavailable"
            ) from None
        require_codex_authentication_home_separation(service_home, (selected_workspace,))
        profile = profile.model_copy(
            update={"codex_service": service.model_copy(update={"home": str(service_home)})}
        )
    login = profile.codex_login
    if login is not None:
        try:
            native_home = _existing_native_path(login.home, directory=True)
        except OSError:
            raise AgentProviderError("Selected Codex authentication home is unavailable") from None
        if selected_workspace.is_relative_to(native_home) or native_home.is_relative_to(
            selected_workspace
        ):
            raise AgentProviderError(
                "Codex authentication home must be outside the captured workspace"
            )
        profile = profile.model_copy(
            update={"codex_login": login.model_copy(update={"home": str(native_home)})}
        )
    try:
        selected_executable = _existing_native_path(executable, directory=False)
        runtime_roots = tuple(_existing_native_path(root) for root in definition.runtime_roots)
        configuration = (
            _existing_native_path(definition.configuration_directory, directory=True)
            if definition.configuration_directory is not None
            else None
        )
        if service_home is not None:
            require_codex_authentication_home_separation(
                service_home, (selected_executable, *runtime_roots)
            )
        digest = native_executable_sha256(selected_executable)
    except OSError:
        raise AgentProviderError(
            "Selected native executable or public resource is unavailable"
        ) from None
    frozen_definition = definition.model_copy(
        deep=True,
        update={
            "executable": str(selected_executable),
            "runtime_roots": tuple(str(root) for root in runtime_roots),
            "configuration_directory": str(configuration) if configuration is not None else None,
        },
    )
    frozen_profile = profile.model_copy(
        deep=True, update={"workspace_roots": tuple(str(root) for root in workspace_roots)}
    )
    connection = (
        AgentConnection.select(config, profile.inference_profile)
        if profile.inference_profile is not None
        else None
    )
    return ResolvedNativeAgent(
        agent=name,
        profile_name=profile_name,
        definition=frozen_definition,
        profile=frozen_profile,
        executable_sha256=digest,
        pi_runtime=pi_runtime_identity(selected_executable, frozen_definition.runtime_roots, digest)
        if session is not None and session.persistent
        else None,
        cli_state=cli_state,
        connection=connection,
        session=session,
        providers_catalog_sha256=providers_catalog_sha256,
    )


def _existing_native_path(value: str, *, directory: bool | None = None) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise OSError("native paths must already be resolved")
    path = path.resolve(strict=True)
    mode = path.stat().st_mode
    if directory is True and not stat.S_ISDIR(mode):
        raise OSError("not a directory")
    if directory is False and not stat.S_ISREG(mode):
        raise OSError("not a regular executable")
    if directory is None and not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
        raise OSError("not a native file or directory")
    return path


def observe_native_version(executable: Path, harness: NativeAgentName) -> str:
    from oh_goon.engine.command import (
        CommandCancelledError,
        CommandOutputLimitExceeded,
        CommandSupervisionTerminated,
        CommandTimeoutExpired,
        run_command,
    )

    try:
        result = run_command(
            str(executable),
            "--version",
            timeout=10,
            env=dict(os.environ),
            require_process_group_quiescence=True,
            parent_death_signal=True,
            max_capture_bytes_per_stream=4096,
        )
    except (
        CommandCancelledError,
        CommandOutputLimitExceeded,
        CommandSupervisionTerminated,
        CommandTimeoutExpired,
        OSError,
    ):
        raise AgentProviderError("Native executable version observation did not complete") from None
    version = native_cli_version(harness, result.stdout)
    if (
        result.returncode != 0
        or not result.supervisor.final_process_group_quiescent
        or result.stdout_truncated
        or version is None
    ):
        raise AgentProviderError("Native executable did not report a bounded version observation")
    return version


def require_setup_catalog_separation(home: str | None, requested: Path, resolved: Path) -> None:
    paths = (
        requested,
        requested.with_suffix(".schema.json"),
        resolved,
        resolved.with_suffix(".schema.json"),
    )
    if home is not None:
        require_codex_authentication_home_separation(Path(home), paths)
    require_agent_provider_authoring_paths(paths)


def publish_native_profile(
    config: AgentProvidersConfig,
    *,
    expected_revision: str | None,
    requested_path: Path,
    path: Path,
    harness: NativeAgentName,
    profile_name: str,
    roots: tuple[str, ...],
    profile: NativeAgentProfile | None,
    definition: NativeAgentDefinition | None,
    make_default: bool,
) -> tuple[ResolvedNativeAgent, str, tuple[str, ...]]:
    """One validation, executable observation and compare-and-swap for setup and extension."""
    from oh_goon.integrations.agent_native_execution import native_agent_qualified_service_version
    from oh_goon.integrations.fleet_plan_native_steps import require_native_agent_compatibility
    from oh_goon.integrations.fleet_plan_process_isolation import require_native_workspace_scope
    from oh_goon.integrations.hashmarks import require_hashmarks_environment

    existing = config.native_profiles.get(profile_name)
    added: tuple[str, ...] = ()
    extending = profile is None
    if not roots:
        raise AgentProviderError("Native setup requires at least one approved workspace")
    if profile is None:
        if existing is None or make_default or definition is not None:
            raise AgentProviderError("Workspace extension requires the original native profile")
        # Resolve relative catalog paths at their authoring origin.
        original = {_configuration_path(path, root) for root in existing.workspace_roots}
        added = tuple(dict.fromkeys(root for root in roots if root not in original))
        profile = existing.model_copy(
            update={"workspace_roots": (*existing.workspace_roots, *added)}
        )
        profile = NativeAgentProfile.model_validate(profile.model_dump())
    elif existing is not None:
        raise AgentProviderError("Native profile already exists; select a new --profile name")
    definitions = config.native_agents
    if definition is not None:
        if harness in definitions:
            raise AgentProviderError("Reuse the existing native executable definition")
        definitions = {**definitions, harness: definition}
    candidate = AgentProvidersConfig.model_validate(
        {
            **config.model_dump(mode="python", by_alias=True, exclude_unset=True),
            "native_agents": definitions,
            "native_profiles": {**config.native_profiles, profile_name: profile},
            "default_native_profile": profile_name
            if make_default
            else config.default_native_profile,
        }
    )
    resolved = resolve_agent_provider_catalog(candidate, path)
    selected = resolve_native_agent(
        resolved, harness, profile_name, workspace=Path(roots[0]), environment=os.environ
    )
    require_native_workspace_scope(Path(roots[0]), selected)
    require_native_agent_compatibility(selected)
    assert selected.definition.executable is not None
    program = Path(selected.definition.executable)
    connection = selected.profile.codex_service or selected.profile.codex_login
    home = connection.home if connection is not None else None
    require_hashmarks_environment()
    require_setup_catalog_separation(home, requested_path, path)
    version = observe_native_version(program, harness)
    if native_executable_sha256(program) != selected.executable_sha256:
        raise AgentProviderError("Selected native executable changed during setup")
    if selected.profile.backend == "bubblewrap" and shutil.which("bwrap") is None:
        raise AgentProviderError("Isolated native setup requires a bubblewrap executable")
    if selected.profile.native_model is not None and not native_catalog_version_supported(
        harness, version
    ):
        raise AgentProviderError("Unsupported native catalog CLI version")
    if (
        selected.profile.codex_service is not None
        and version != native_agent_qualified_service_version("codex")
    ):
        raise AgentProviderError("Codex service setup requires the qualified native build")
    if not extending and harness not in config.native_agents:
        candidate = candidate.model_copy(
            update={"native_agents": {**config.native_agents, harness: selected.definition}}
        )
    require_setup_catalog_separation(home, requested_path, path)
    save_agent_provider_catalog(path, candidate, expected_revision=expected_revision)
    return selected, version, added


def create_agent_providers(path: Path, config: AgentProvidersConfig) -> Path:
    """Create one editable JSON catalog and its model-derived editor schema."""
    path = path.expanduser().resolve()
    if path.suffix.lower() != ".json":
        raise AgentProviderError("Provider setup requires a .json configuration path")
    if path.exists():
        raise AgentProviderError(f"Provider configuration already exists; edit {path}")
    return save_agent_provider_catalog(path, config, expected_revision=None)


def save_agent_provider_catalog(
    path: Path, config: AgentProvidersConfig, *, expected_revision: str | None
) -> Path:
    """Publish a catalog update only against its captured authored revision."""
    if path.suffix.lower() != ".json":
        raise AgentProviderError("Guided native setup requires a .json configuration path")
    payload = config.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_unset=True)
    AgentProvidersConfig.model_validate(payload)
    schema_path = path.with_suffix(".schema.json")
    if expected_revision is None:
        payload["$schema"] = schema_path.name
    content = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if len(content.encode("utf-8")) > _MAX_CONFIG_BYTES:
        raise AgentProviderError("Provider configuration exceeds 262144 bytes")
    path.parent.mkdir(parents=True, exist_ok=True)
    with exact_file_write_lock(path):
        require_agent_provider_authoring_paths((path, schema_path))
        require_expected_exact_file_revision(
            path,
            expected_revision,
            invalid_error=lambda: AgentProviderError(
                "Provider configuration is not a regular file"
            ),
            changed_error=lambda _current, _expected: AgentProviderError(
                "Provider configuration changed during setup; inspect it and run setup again"
            ),
            removed_error=lambda: AgentProviderError(
                "Provider configuration was removed during setup; run setup again"
            ),
        )
        if expected_revision is None:
            publish_text_file(
                schema_path, json.dumps(AgentProvidersConfig.model_json_schema(), indent=2) + "\n"
            )
        with prepared_text_file(path, content) as prepared:
            replace_prepared_file(prepared, path)
    return path
