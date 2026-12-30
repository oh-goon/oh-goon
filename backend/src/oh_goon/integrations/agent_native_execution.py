"""Native CLI translation and bounded event claims for the original Step owner.

No process is launched here. The existing command runner owns the process tree,
terminal, cancellation and physical results. Native settings and agent loops
remain with the selected executable; a decoded event never admits a role result.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from oh_goon.core.agent_harness_contract import AgentHarnessObservation
from oh_goon.core.errors import PiSessionRefusalCode
from oh_goon.core.models.agent_providers import (
    NATIVE_MODEL,
    AgentProviderError,
    PiNativeConfigurationMismatch,
    ProviderApi,
    ResolvedNativeAgent,
    require_pi_session_execution,
)
from oh_goon.core.models.pi_session_storage import (
    PI_SESSION_NEW_FILE,
    PI_SESSION_OBSERVATION_RECORD,
    PI_SESSION_REFUSAL_RECORD,
    PI_SESSION_SANDBOX_DIRECTORY,
    PiSessionDirectoryPin,
    PiSessionSaveObservation,
)
from oh_goon.integrations.agent_pi_runtime import pi_runtime_identity

OPENCODE_PACKAGES: dict[ProviderApi, str] = {
    "openai-chat-completions": "@opencode/ai/providers/openai-compatible",
    "openai-responses": "@opencode/ai/providers/openai-compatible/responses",
    "anthropic-messages": "@opencode/ai/providers/anthropic-compatible",
}

_MAX_EVENT_STREAM_BYTES = 1024 * 1024
_MAX_EVENT_RECORD_BYTES = 256 * 1024
_MAX_OBSERVATIONS = 128
_MAX_FINAL_TEXT_BYTES = 65536

# Offline service preparation must not import the RPC stack or load metadata.
# Setup, warmup and the executing service consume this same exact build.
CODEX_SERVICE_QUALIFIED_VERSION = "0.172.0"

_NATIVE_MODEL_OPTIONS = frozenset({"--model", "-m", "--provider", "--models", "--config", "-c"})

# Arity protects the adapter-owned suffix, rather than interpreting native
# values. Pi still validates those values and resolves models/extensions. Keep
# these framing facts qualified against the selected installed parser.
_PI_VALUE_OPTIONS = frozenset(
    {
        "--provider",
        "--model",
        "--models",
        "--system-prompt",
        "--append-system-prompt",
        "--name",
        "-n",
        "--tools",
        "-t",
        "--exclude-tools",
        "-xt",
        "--thinking",
        "--extension",
        "-e",
        "--skill",
        "--prompt-template",
        "--theme",
        "--use-theme",
        "--tui-mode",
    }
)
_PI_FLAG_OPTIONS = frozenset(
    {
        "--no-tools",
        "-nt",
        "--no-builtin-tools",
        "-nbt",
        "--no-extensions",
        "-ne",
        "--no-mcp",
        "--no-skills",
        "-ns",
        "--no-prompt-templates",
        "-np",
        "--no-themes",
        "--no-context-files",
        "-nc",
        "--verbose",
        "--approve",
        "-a",
        "--no-approve",
        "-na",
        "--offline",
    }
)
_PI_OWNED_OPTIONS = frozenset(
    {
        "--session",
        "--session-id",
        "--session-dir",
        "--continue",
        "-c",
        "--resume",
        "-r",
        "--fork",
        "--no-session",
        "--mode",
        "--print",
        "-p",
        "--export",
        "--help",
        "-h",
        "--version",
        "-v",
        "--list-models",
    }
)


@dataclass(frozen=True, slots=True)
class NativeAgentCommand:
    """Resolved native invocation; its owner opens input_file at launch time.

    Interactive stdin belongs to the native terminal. Managed inference supplies
    mandatory producer/Skill context independently at every model request.
    """

    argv: tuple[str, ...]
    input_file: Path | None
    environment: tuple[tuple[str, str], ...] = ()
    input_protocol: Literal["text", "pi_rpc"] = "text"


@dataclass(frozen=True, slots=True)
class NativeAgentEvents:
    """Native reports only; settled is not accepted work or verification."""

    observations: tuple[AgentHarnessObservation, ...]
    final_text: str
    settled: bool
    failed: bool
    event_count: int
    omitted_observations: int = 0


def prepare_native_service_setup(
    agent: str, *, executable: Path, socket_path: Path | None = None
) -> dict[str, object]:
    """Author operator setup without touching programs, native stores or endpoints."""
    if agent not in {"codex", "opencode"}:
        raise AgentProviderError("Native service setup supports Codex or OpenCode")
    if agent == "codex" and socket_path is None:
        raise AgentProviderError("Codex service setup requires an explicit advertised socket path")
    if agent == "opencode" and socket_path is not None:
        raise AgentProviderError("OpenCode service setup does not accept a Unix socket path")
    paths = (executable, *((socket_path,) if socket_path is not None else ()))
    for path in paths:
        if not isinstance(path, Path):
            raise AgentProviderError("Native service setup requires explicit absolute paths")
        value = str(path)
        if (
            not value.strip()
            or len(value) > 4096
            or not value.isprintable()
            or not path.is_absolute()
            or not path.name
            or ".." in path.parts
            or path.anchor == "//"
        ):
            raise AgentProviderError(
                "Native service paths must be absolute, normalized and printable within 4096 characters"
            )
    if socket_path is not None and (
        executable == socket_path
        or executable in socket_path.parents
        or socket_path in executable.parents
    ):
        raise AgentProviderError("Native executable and socket paths must be disjoint")
    shared: dict[str, object] = {
        "status": "configured_not_connected",
        "agent": agent,
        "started": False,
        "execution_admitted": False,
        "native_store_access": "not_requested",
        "unverified": [
            "service_identity",
            "native_authentication",
            "effective_configuration",
            "phase_policy",
            "private_store_exclusion",
            "tool_quiescence",
        ],
    }
    program = str(executable)
    if agent == "codex":
        assert socket_path is not None
        advertised = str(socket_path)
        endpoint = "unix://" + advertised
        return {
            **shared,
            "recipe_interface_version": CODEX_SERVICE_QUALIFIED_VERSION,
            "transport": "codex-app-server-jsonl-proxy",
            "endpoint": endpoint,
            "launch_argv": [program, "app-server", "--listen", endpoint],
            "connect_argv": [program, "app-server", "proxy", "--sock", advertised],
            "readiness": {
                "methods": ["initialize", "initialized"],
                "retained_fields": ["userAgent", "platformFamily", "platformOs"],
            },
        }
    return {
        **shared,
        "recipe_interface_version": "2.1.2",
        "transport": "opencode-v2-http",
        "endpoint": None,
        "launch_argv": [program, "serve", "--stdio", "--hostname", "127.0.0.1", "--port", "0"],
        "connect_argv": None,
        "authentication": {"username": "opencode", "password_env": "OPENCODE_PASSWORD"},
        "stdin_lease": True,
        "endpoint_discovery": {
            "source": "first_stdout_json",
            "field": "url",
            "max_bytes": 65536,
        },
        "readiness": {"method": "GET", "path": "/api/info", "retained_fields": ["version", "pid"]},
    }


def native_executable_sha256(path: Path) -> str:
    """Observe public executable bytes once with bounded, race-checked transfer."""
    if not os.access(path, os.X_OK):
        raise OSError("native program is not executable")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise OSError("native program is not a regular file")
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    current = path.stat()

    def identity(state: os.stat_result) -> tuple[int, int, int, int, int]:
        return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns

    if identity(before) != identity(after) or identity(after) != identity(current):
        raise OSError("native executable changed during resolution")
    return digest.hexdigest()


def native_agent_qualified_service_version(harness: str) -> str | None:
    """The service qualification pin for a harness, or None when unpinned.

    Protocol owners hold the pins; reporting and setup owners consume
    this predicate instead of importing service modules directly.
    """
    if harness == "codex":
        return CODEX_SERVICE_QUALIFIED_VERSION
    if harness == "opencode":
        from oh_goon.integrations.agent_opencode_service import (
            OPENCODE_SERVICE_SUPPORTED_VERSION,
        )

        return OPENCODE_SERVICE_SUPPORTED_VERSION
    return None


def native_agent_service_version_qualified(harness: str, version: str | None) -> bool | None:
    """Whether an observed version matches the harness service pin.

    Returns None for harnesses without a pin. Presence only; never
    qualification of an execution mode.
    """
    pinned = native_agent_qualified_service_version(harness)
    if pinned is None:
        return None
    return version == pinned


def verify_native_agent_executable(selected: ResolvedNativeAgent) -> None:
    """Verify transported executable facts without another lookup or resolution."""
    try:
        if selected.definition.executable is None:
            raise OSError("native executable was not resolved")
        digest = native_executable_sha256(Path(selected.definition.executable))
        if digest != selected.executable_sha256:
            raise OSError("native executable changed")
        if selected.uses_persistent_pi_session and selected.pi_runtime != pi_runtime_identity(
            Path(selected.definition.executable), selected.definition.runtime_roots, digest
        ):
            raise PiNativeConfigurationMismatch("Selected Pi release bundle changed")
        if selected.cli_state is not None and selected.cli_state.node_runtime is not None:
            node, expected = selected.cli_state.node_runtime
            if selected.agent != "pi" or native_executable_sha256(Path(node)) != expected:
                raise OSError("Pi's selected Node runtime changed")
    except OSError:
        raise AgentProviderError(
            "Selected native executable no longer matches its resolved identity"
        ) from None


def native_cli_version(harness: str, output: str) -> str | None:
    """Parse the same bounded version response at setup and inside isolation."""
    prefix = {"codex": r"(?:codex-cli )?", "pi": r"(?:pi )?", "opencode": r"(?:opencode )?"}
    version = re.fullmatch(
        prefix[harness] + r"v?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?)", output.strip()
    )
    return version.group(1) if version is not None else None


def native_catalog_version_supported(harness: str, version: str | None) -> bool:
    """CLI invocation compatibility is independent of model and service qualification."""
    return version in {"opencode": ("2.1.2", "2.6.7"), "pi": ("1.4.0", "1.12.0")}.get(harness, ())


def native_catalog_command(
    selected: ResolvedNativeAgent, *, write: bool = False
) -> NativeAgentCommand:
    """One native catalog selection. The CLI owns its model, wire protocol and quota."""
    model = selected.profile.native_model
    executable = selected.definition.executable
    if (
        selected.agent not in {"opencode", "pi"}
        or model is None
        or not NATIVE_MODEL.fullmatch(model)
        or not executable
        or not Path(executable).is_absolute()
        or selected.profile.backend != "bubblewrap"
        or selected.profile.sandbox_owner != "harness"
        or selected.profile.allowed_agents != (selected.agent,)
        or selected.interactive
        or (
            selected.session is not None and (selected.agent != "pi" or selected.session.persistent)
        )
        or selected.connection is not None
        or selected.profile.inference_profile is not None
        or selected.definition.arguments
        or selected.definition.configuration_directory is not None
        or (
            selected.definition.runtime_roots
            and (
                selected.agent != "pi"
                or len(selected.definition.runtime_roots) != 1
                or Path(executable)
                != Path(selected.definition.runtime_roots[0]) / "dist/bundle/cli.js"
            )
        )
    ):
        raise AgentProviderError(
            "Native catalog execution requires one headless native selection without broker or argument overrides"
        )
    if selected.agent == "pi":
        return NativeAgentCommand(
            argv=(
                executable,
                "--mode",
                "json",
                "--print",
                "--no-session",
                "--offline",
                "--no-approve",
                "--no-mcp",
                *(("--tools", "write") if write else ("--no-tools",)),
                "--no-extensions",
                "--no-skills",
                "--no-prompt-templates",
                "--no-themes",
                "--no-context-files",
                "--model",
                model,
            ),
            input_file=None,
            environment=(("PI_CODING_AGENT_DIR", "/config/pi"),),
        )
    deny = [{"action": "*", "resource": "*", "effect": "deny"}]
    agent = "implementer" if write else "reviewer"
    permissions = list(deny)
    if write:
        # Only the admitted source directories are mounted in the Location.
        # External paths (including all native state) remain denied.
        permissions.extend(
            [
                {"action": "read", "resource": "*", "effect": "allow"},
                {"action": "edit", "resource": "*", "effect": "allow"},
                {"action": "external_directory", "resource": "*", "effect": "deny"},
                {"action": "read", "resource": "/*", "effect": "deny"},
                {"action": "edit", "resource": "/*", "effect": "deny"},
            ]
        )
    config = {
        "permissions": deny,
        "agents": {
            agent: {
                "description": "Work only within the supplied scope and honor the requested output contract.",
                "mode": "primary",
                "permissions": permissions,
            }
        },
    }
    return NativeAgentCommand(
        argv=(
            executable,
            "run",
            "--standalone",
            "--format",
            "json",
            "--agent",
            agent,
            "--model",
            model,
        ),
        input_file=None,
        environment=(("OPENCODE_CONFIG_CONTENT", json.dumps(config, separators=(",", ":"))),),
    )


def native_agent_command(
    selected: ResolvedNativeAgent,
    *,
    prompt_file: Path | None,
    workspace: Path,
    write: bool = False,
    interactive: bool,
    rpc: bool = False,
    pi_session_directory: PiSessionDirectoryPin | None = None,
) -> NativeAgentCommand:
    """Translate a frozen selection without parsing native model configuration.

    OpenCode V2 must own a private server. Codex must not use its host daemon.
    Pi's additive system file preserves its native base prompt. Headless input
    stays file-backed rather than expanding private repository data in argv.
    """
    require_pi_session_execution(
        selected.session,
        agent=selected.agent,
        interactive=interactive or selected.interactive,
        profile=selected.profile,
        definition=selected.definition,
    )
    if type(rpc) is not bool or rpc and (selected.agent != "pi" or interactive):
        raise AgentProviderError("RPC input is supported only for noninteractive Pi")
    if selected.agent not in ("opencode", "pi", "codex"):
        raise AgentProviderError("Unsupported native command protocol")
    arguments = selected.definition.arguments
    validate_native_agent_arguments(
        selected.agent, arguments, sandbox_owner=selected.profile.sandbox_owner
    )
    if (
        selected.agent in {"codex", "opencode"}
        and selected.definition.configuration_directory is not None
    ):
        raise AgentProviderError(
            "Native authentication and configuration remain service-owned; "
            "Codex/OpenCode configuration directories cannot be exposed to agent tools"
        )
    executable = selected.definition.executable
    if executable is None or not Path(executable).is_absolute():
        raise AgentProviderError("Native command requires an already resolved executable")
    if not workspace.is_absolute():
        raise AgentProviderError("Native command requires an absolute workspace")
    persistent_pi = selected.uses_persistent_pi_session
    if persistent_pi:
        if (
            type(pi_session_directory) is not PiSessionDirectoryPin
            or pi_session_directory.workspace != workspace
            or not rpc
            or not selected.profile.pi_rpc
        ):
            raise AgentProviderError(
                "Persistent Pi RPC requires its original private writer directory"
            )
    elif pi_session_directory is not None:
        raise AgentProviderError(
            "Only a selected persistent Pi writer may receive a session directory"
        )
    if (
        selected.profile.sandbox_owner == "execution_backend"
        and selected.profile.backend != "bubblewrap"
    ):
        raise AgentProviderError("Execution backend sandbox ownership requires Bubblewrap")
    if selected.agent == "codex" and interactive and selected.connection is None:
        raise AgentProviderError("Interactive Codex requires managed producer context delivery")
    configuration = selected.definition.configuration_directory
    environment: dict[str, str] = {}
    if selected.profile.native_model is not None:
        if interactive or rpc:
            raise AgentProviderError("Native catalog phases require headless structured output")
        return native_catalog_command(selected, write=write)
    if prompt_file is None or not prompt_file.is_absolute() or not prompt_file.is_file():
        raise AgentProviderError("Native command requires its prepared prompt file")
    if selected.agent == "opencode":
        if interactive:
            # Native configuration owns how this additional instruction source
            # composes with the user's own settings and prompt machinery.
            environment["OPENCODE_CONFIG_CONTENT"] = json.dumps(
                {"instructions": [str(prompt_file)]}, separators=(",", ":")
            )
            argv = (executable, "--standalone", *arguments, str(workspace))
        else:
            argv = (executable, "run", "--standalone", "--format", "json", *arguments)
    elif selected.agent == "pi":
        if configuration is not None:
            environment["PI_CODING_AGENT_DIR"] = configuration
        options: tuple[str, ...]
        if persistent_pi:
            options = (
                "--mode",
                "rpc",
                "--session-dir",
                str(PI_SESSION_SANDBOX_DIRECTORY),
                "--session",
                str(PI_SESSION_NEW_FILE),
                "--no-approve",
                "--no-extensions",
                "--no-mcp",
                "--no-skills",
                "--no-prompt-templates",
                "--no-themes",
                "--no-context-files",
            )
            if selected.continues_pi_session:
                if selected.connection is None:
                    raise AgentProviderError(
                        "Pi continuation requires its current broker selection"
                    )
                options += (
                    "--provider",
                    "oh-goon",
                    "--model",
                    selected.connection.selection.model,
                    "--tools",
                    "read,grep,find,ls",
                )
        elif interactive:
            options = ("--append-system-prompt", str(prompt_file))
        else:
            options = ("--mode", "rpc" if rpc else "json", "--no-session")
        argv = (
            executable,
            *arguments,
            *options,
        )
    else:
        argv = (
            executable,
            "--no-daemon",
            *arguments,
            *(
                ("--sandbox", "danger-full-access")
                if selected.profile.sandbox_owner == "execution_backend"
                else ()
            ),
            *(("exec", "--json", "--ephemeral") if not interactive else ()),
            "--cd",
            str(workspace),
            *(("-",) if not interactive else ()),
        )
    return NativeAgentCommand(
        argv=argv,
        input_file=None if interactive else prompt_file,
        environment=tuple(environment.items()),
        input_protocol="pi_rpc" if rpc else "text",
    )


def validate_native_agent_arguments(
    agent: str,
    arguments: tuple[str, ...],
    *,
    sandbox_owner: Literal["harness", "execution_backend"] = "harness",
) -> bool:
    """Validate native argv ownership and report explicit model options."""
    if sandbox_owner == "execution_backend":
        if agent != "codex":
            raise AgentProviderError(
                "Execution backend sandbox ownership is not qualified for this native agent"
            )
        if any(
            argument.partition("=")[0]
            in {
                "--sandbox",
                "--dangerously-bypass-approvals-and-sandbox",
                "--yolo",
                "--approve-for-me",
                "--not-so-yolo",
            }
            or (argument.startswith("-s") and not argument.startswith("--"))
            for argument in arguments
        ):
            raise AgentProviderError("Execution backend owns the native sandbox selection")
    if agent == "pi":
        return _validate_pi_argument_framing(arguments)
    reserved = {
        "opencode": {"--server", "--attach", "--standalone", "--no-standalone", "--dir"},
        "codex": {"--remote", "--remote-auth-token-env", "--no-daemon", "--cd", "-C", "--worktree"},
    }[agent]
    if any(
        argument.partition("=")[0] in reserved or (agent == "codex" and argument.startswith("-C"))
        for argument in arguments
    ):
        raise AgentProviderError(
            "Native arguments cannot replace the owned terminal/server/workspace transport"
        )

    return any(
        argument.partition("=")[0] in _NATIVE_MODEL_OPTIONS
        or (agent == "codex" and argument.startswith(("-m", "-c")))
        for argument in arguments
    )


def _validate_pi_argument_framing(arguments: tuple[str, ...]) -> bool:
    """Keep extra argv from changing native transport, task or session authority.

    Only option boundaries are inspected. Values remain opaque; in particular,
    a value spelling an owned flag is not itself another option. Unknown long
    flags retain Pi's extension-flag framing, including inline equals values.
    """
    explicit_model = False
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        option, separator, _ = argument.partition("=")
        explicit_model = explicit_model or option in _NATIVE_MODEL_OPTIONS
        if option == "--api-key":
            raise AgentProviderError("Native credentials must not be supplied in command arguments")
        if argument == "--" or option in _PI_OWNED_OPTIONS:
            raise AgentProviderError(
                "Native Pi arguments cannot replace the owned terminal/task/session transport"
            )
        if argument in _PI_VALUE_OPTIONS:
            if index + 1 == len(arguments) or (
                argument in {"--use-theme", "--tui-mode"} and arguments[index + 1].startswith("-")
            ):
                raise AgentProviderError(
                    "Native Pi argument requires its own value before the owned terminal transport"
                )
            index += 2
        elif argument in _PI_FLAG_OPTIONS:
            index += 1
        elif argument.startswith("--") and len(option) > 2:
            # Pi routes unknown long options to extension flags. Only a following
            # non-option/non-file token can be their separate value; never take
            # any byte from the adapter-owned suffix to complete caller intent.
            index += 1
            if (
                not separator
                and index < len(arguments)
                and not arguments[index].startswith(("-", "@"))
            ):
                index += 1
        else:
            raise AgentProviderError(
                "Native Pi arguments cannot add positional task/file inputs or unknown short options"
            )

    return explicit_model


def require_codex_authentication_home_separation(home: Path, tool_roots: tuple[Path, ...]) -> None:
    """Reject overlapping authentication/tool trees, including filesystem aliases."""
    try:
        resolved_home = home.resolve()
        resolved_roots = tuple(root.resolve() for root in tool_roots)
    except (OSError, RuntimeError):
        raise AgentProviderError(
            "Codex authentication home separation cannot be established"
        ) from None
    if any(
        root.is_relative_to(resolved_home) or resolved_home.is_relative_to(root)
        for root in resolved_roots
    ):
        raise AgentProviderError("Native tool roots must not expose the Codex authentication home")


def codex_login_command(
    selected: ResolvedNativeAgent,
    *,
    instructions: Path,
    workspace: Path,
    scratch: Path,
    evidence_state: Path | None = None,
    read_roots: tuple[Path, ...],
) -> NativeAgentCommand:
    """Native sign-in and sandbox authority, without exporting authentication.

    Configure frozen native session instructions. Selected installed conformance
    observes follow-up and compaction delivery, not model reasoning quality.
    The harness-owned local profile keeps the original authentication home
    outside native tool permissions.
    Git and verification in the existing local profile remain trusted local.
    Protected native sign-in requires a separately qualified service adapter;
    authentication and configuration files are never delegated to agent tools.
    """
    login = selected.profile.codex_login
    if (
        selected.agent != "codex"
        or login is None
        or selected.interactive
        or selected.definition.arguments
        or selected.definition.configuration_directory is not None
        or selected.definition.executable is None
    ):
        raise AgentProviderError("Codex login requires its explicit headless native selection")
    if selected.profile.backend != "local" or selected.profile.sandbox_owner != "harness":
        raise AgentProviderError(
            "Protected native sign-in requires a qualified service connection; "
            "authentication and configuration files cannot be mounted into agent tools"
        )
    home = Path(login.home)
    writable = (workspace, scratch, *((evidence_state,) if evidence_state is not None else ()))
    require_codex_authentication_home_separation(home, (*read_roots, *writable))
    temporary_directory = str(scratch)
    filesystem = {":minimal": "read", **{str(root): "read" for root in read_roots}}
    filesystem.update({str(root): "write" for root in writable})
    rules = ", ".join(
        f"{json.dumps(path, ensure_ascii=False)} = {json.dumps(access, ensure_ascii=False)}"
        for path, access in filesystem.items()
    )
    permission_settings = (
        'default_permissions="oh_goon"',
        f"permissions.oh_goon={{filesystem={{{rules}}},network={{enabled=false}}}}",
    )
    settings = (
        f"model={json.dumps(login.model, ensure_ascii=False)}",
        'model_provider="openai"',
        f"model_reasoning_effort={json.dumps(login.reasoning_effort, ensure_ascii=False)}",
        f"model_instructions_file={json.dumps(str(instructions), ensure_ascii=False)}",
        'approval_policy="never"',
        *permission_settings,
        f'projects={{{json.dumps(str(workspace), ensure_ascii=False)}={{trust_level="untrusted"}}}}',
        'web_search="disabled"',
        'shell_environment_policy.inherit="none"',
        f'shell_environment_policy.set={{PATH="/usr/local/bin:/usr/bin:/bin",TMPDIR={json.dumps(temporary_directory, ensure_ascii=False)}}}',
        "features.hooks=false",
        "features.plugin_hooks=false",
        "features.plugins=false",
        "features.apps=false",
        "agents.enabled=false",
        "features.multi_agent=false",
        "features.multi_agent_v2=false",
        "features.skill_mcp_dependency_install=false",
        "features.incremental_tools=false",
    )
    return NativeAgentCommand(
        argv=(
            selected.definition.executable,
            "--no-daemon",
            "exec",
            "--json",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--strict-config",
            *(value for setting in settings for value in ("-c", setting)),
            "--cd",
            str(workspace),
            "-",
        ),
        input_file=instructions,
        environment=(
            ("CODEX_HOME", login.home),
            ("TMPDIR", temporary_directory),
        ),
    )


def parse_native_agent_events(
    agent: str,
    output: str,
    *,
    returncode: int | None = None,
) -> NativeAgentEvents:
    """Decode a bounded batch; live sessions use NativeAgentEventParser directly."""
    parser = NativeAgentEventParser(agent)
    try:
        within_budget = (
            type(output) is str
            and len(output) <= _MAX_EVENT_STREAM_BYTES
            and len(output.encode("utf-8")) <= _MAX_EVENT_STREAM_BYTES
        )
    except UnicodeError:
        within_budget = False
    if not within_budget:
        raise AgentProviderError("Native event stream exceeds its byte budget")
    parser.feed(output)
    return parser.finish(returncode=returncode)


class NativeAgentEventParser:
    """Incremental native JSONL claims with bounded retained data.

    Native conversation length is governed by the original Step deadline. This
    decoder retains one bounded line, the current role payload and bounded
    observations, rather than the whole conversation. The command runner alone
    owns physical exit, cancellation and process lifetime.
    """

    def __init__(self, agent: str, *, pi_session_persistent: bool = False) -> None:
        if agent not in ("opencode", "pi", "codex"):
            raise AgentProviderError("Unsupported native event protocol")
        if pi_session_persistent and agent != "pi":
            raise AgentProviderError("Pi session observations require the native Pi relay")
        self._agent = agent
        self._pi_session_persistent = pi_session_persistent
        self.pi_session_observation: PiSessionSaveObservation | None = None
        self.pi_session_refusal: PiSessionRefusalCode | None = None
        self._pending = ""
        self._pending_bytes = 0
        self._observations: list[AgentHarnessObservation] = []
        self.reported_tool_activity = False
        self.reported_free_limit = False
        self.retry_after_ms: int | None = None
        self._omitted = 0
        self._final_text = ""
        self._final_text_bytes = 0
        self._opencode_has_text = False
        self._opencode_completed_text = False
        self._opencode_unfinished_part = False
        self._settled = False
        self._failed = False
        self._assistant_failed = False
        self._event_count = 0
        self._last_kind = "event"
        self._retry_streak = 0
        self._progress_count = 0
        self.peak_retry_streak = 0
        self._finished = False
        self._error: str | None = None

    @property
    def progress_count(self) -> int:
        """Completed protocol-specific turns and tool calls.

        Streamed `text` deltas and `step_start` do not count: both
        appear inside failing attempts. The Step owner uses changes
        in this count as the liveness signal for stall detection.
        """
        return self._progress_count

    @property
    def retry_streak(self) -> int:
        """Provider `retry` events since the last completed turn.

        A harness retrying the same request makes no forward progress;
        the Step owner uses this to stop a retry loop instead of waiting
        for the process deadline. `step_start` and streamed `text`
        deltas do not count as progress: OpenCode emits them inside
        every retry attempt, including failing ones.
        """
        return self._retry_streak

    def feed(self, text: str) -> None:
        """Consume decoded text; only LF frames records, including across chunks."""
        self._require_open()
        try:
            if type(text) is not str:
                raise AgentProviderError("Native event input must be decoded UTF-8 text")
            offset = 0
            while offset < len(text):
                newline = text.find("\n", offset)
                end = len(text) if newline == -1 else newline
                # Check character length before slicing/encoding an unframed
                # chunk: every UTF-8 character consumes at least one byte.
                if end - offset > _MAX_EVENT_RECORD_BYTES - self._pending_bytes:
                    raise AgentProviderError("Native event records exceed their byte bound")
                part = text[offset:end]
                try:
                    byte_count = len(part.encode("utf-8"))
                except UnicodeError:
                    raise AgentProviderError("Native event input is not valid UTF-8") from None
                if self._pending_bytes + byte_count > _MAX_EVENT_RECORD_BYTES:
                    raise AgentProviderError("Native event records exceed their byte bound")
                self._pending += part
                self._pending_bytes += byte_count
                if newline == -1:
                    return
                line = self._pending
                self._pending = ""
                self._pending_bytes = 0
                self._consume_line(line)
                offset = newline + 1
        except AgentProviderError as error:
            self._latch_error(error)
            raise

    def activity(self) -> tuple[int, str]:
        """Bounded live activity snapshot: cumulative event count and last kind."""
        return (self._event_count, self._last_kind)

    def finish(self, returncode: int | None = None) -> NativeAgentEvents:
        """Finish at the runner's physical EOF, preserving its actual exit status."""
        self._require_open()
        try:
            if self._pending:
                line = self._pending
                self._pending = ""
                self._pending_bytes = 0
                self._consume_line(line)
        except AgentProviderError as error:
            self._latch_error(error)
            raise
        self._finished = True
        failed = (
            self._failed or self._assistant_failed or (returncode is not None and returncode != 0)
        )
        settled = self._settled
        if self._agent == "opencode":
            # OpenCode 2.1.2 waits for session.wait(), reconciles completed
            # text, then aborts its stream. Its final step_finish can be absent.
            # Both native completion shapes require the runner's zero exit;
            # completed text alone never establishes accepted work.
            settled = (
                returncode == 0
                and not failed
                and not self._opencode_unfinished_part
                and (settled or (self._opencode_completed_text and bool(self._final_text.strip())))
            )
        return NativeAgentEvents(
            observations=tuple(self._observations),
            final_text=self._final_text,
            settled=settled,
            failed=failed,
            event_count=self._event_count,
            omitted_observations=self._omitted,
        )

    def _require_open(self) -> None:
        if self._error is not None:
            raise AgentProviderError(self._error)
        if self._finished:
            raise AgentProviderError("Native event parser has already finished")

    def _latch_error(self, error: AgentProviderError) -> None:
        # Retain only a bounded diagnostic, never an exception traceback that
        # could keep a caller's complete transport chunk alive.
        self._error = str(error)
        self._pending = ""
        self._pending_bytes = 0

    def _observe(
        self, kind: Literal["agent", "tool", "context"], name: str, identifier: object = None
    ) -> None:
        # Retain this conservative signal even if the bounded event list is full
        # or the original process is cancelled before a terminal protocol frame.
        if kind == "tool":
            self.reported_tool_activity = True
        if len(self._observations) >= _MAX_OBSERVATIONS:
            self._omitted += 1
            return
        native_id = (
            identifier
            if isinstance(identifier, str) and identifier.strip() and len(identifier) <= 160
            else None
        )
        if native_id is not None:
            try:
                native_id.encode("utf-8")
            except UnicodeError:
                raise AgentProviderError("Native event identity is not valid UTF-8") from None
        self._observations.append(
            AgentHarnessObservation(
                kind=kind, summary=f"{self._agent}: {name}", native_event_id=native_id
            )
        )

    def _set_final_text(self, text: str, *, append: bool = False) -> None:
        try:
            byte_count = len(text.encode("utf-8"))
        except UnicodeError:
            raise AgentProviderError("Native final text is not valid UTF-8") from None
        separator = "\n" if append and self._opencode_has_text else ""
        size = byte_count + (self._final_text_bytes + len(separator) if append else 0)
        if size > _MAX_FINAL_TEXT_BYTES:
            raise AgentProviderError("Native final text exceeds its role-record budget")
        self._final_text = self._final_text + separator + text if append else text
        self._final_text_bytes = size

    def _progress(self) -> None:
        self._retry_streak = 0
        self._progress_count += 1

    def _consume_line(self, line: str) -> None:
        if not line.strip():
            return
        record = decode_native_agent_record(line.removesuffix("\r"))
        event_type = record.get("type")
        if (
            self.pi_session_observation is not None
            or self.pi_session_refusal is not None
            or event_type in (PI_SESSION_OBSERVATION_RECORD, PI_SESSION_REFUSAL_RECORD)
            and not self._pi_session_persistent
        ):
            raise AgentProviderError("Unexpected native relay control record")
        if event_type == PI_SESSION_OBSERVATION_RECORD:
            try:
                self.pi_session_observation = PiSessionSaveObservation.model_validate(
                    record.get("data")
                )
            except ValueError:
                raise AgentProviderError("Invalid native Pi relay observation") from None
            return
        if event_type == PI_SESSION_REFUSAL_RECORD:
            if set(record) != {"type", "code"}:
                raise AgentProviderError("Invalid native Pi relay refusal")
            try:
                self.pi_session_refusal = PiSessionRefusalCode(record["code"])
            except ValueError:
                raise AgentProviderError("Invalid native Pi relay refusal") from None
            return
        initial_error = self._event_count == 0 or (
            self._event_count == 1 and self._last_kind == "step_start"
        )
        self.reported_free_limit = False
        self.retry_after_ms = None
        self._event_count += 1
        self._last_kind = str(event_type)
        retry = (self._agent == "opencode" and event_type == "retry") or (
            self._agent == "pi" and event_type == "auto_retry_start"
        )
        if retry:
            self._retry_streak += 1
            self.peak_retry_streak = max(self.peak_retry_streak, self._retry_streak)
        if self._agent == "opencode":
            part = record.get("part")
            if event_type == "step_start":
                self._set_final_text("")
                self._opencode_has_text = False
                self._opencode_completed_text = False
                self._opencode_unfinished_part = False
                self._settled = False
                self._observe("agent", "step_start")
            elif event_type == "text" and isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    self._set_final_text(text, append=True)
                    self._opencode_has_text = True
                    time = part.get("time")
                    end = time.get("end") if isinstance(time, dict) else None
                    completed = (type(end) is int and end >= 0) or (
                        type(end) is float and math.isfinite(end) and end >= 0
                    )
                    self._opencode_completed_text = completed
                    self._opencode_unfinished_part |= not completed
            elif event_type == "step_finish":
                self._progress()
                self._settled = True
                self._observe("agent", "step_finish")
            elif event_type == "tool_use":
                # Text before a tool call is commentary, not the role
                # payload: the typed phase acceptor requires final_text to
                # be exactly one JSON object. Keep only text emitted after
                # the last tool call, as the Pi branch already does.
                self._set_final_text("")
                self._opencode_has_text = False
                self._opencode_completed_text = False
                self._observe(
                    "tool", "tool_use", part.get("id") if isinstance(part, dict) else None
                )
                state = part.get("state") if isinstance(part, dict) else None
                # Native JSON CLI emits terminal tools only. An observed
                # pending/streaming tool cannot support a completion claim.
                if isinstance(state, dict) and state.get("status") == "completed":
                    self._progress()
                self._opencode_unfinished_part |= not isinstance(state, dict) or state.get(
                    "status"
                ) not in ("completed", "error")
            elif event_type == "error":
                self._failed = True
                error = record.get("error")
                quota = (
                    isinstance(error, dict)
                    and error.get("type") == "provider.free-limit"
                    and type(error.get("status")) is int
                    and error.get("status") == 429
                )
                # Only a single, complete refusal before model output can select
                # an alternate. Never shorten an invalid or excessive retry hint.
                if quota and initial_error and isinstance(error, dict):
                    delay = error.get("retryAfterMs")
                    if delay is None or (type(delay) is int and 0 <= delay <= 604800000):
                        self.reported_free_limit = True
                        self.retry_after_ms = delay
                self._observe("agent", "provider.free-limit (HTTP 429)" if quota else "error")
        elif self._agent == "pi":
            message = record.get("message")
            tool_activity = event_type in (
                "tool_execution_start",
                "tool_execution_update",
                "tool_execution_end",
            )
            if tool_activity or event_type in (
                "turn_start",
                "turn_end",
                "agent_end",
                "message_start",
                "message_update",
                "message_end",
                "compaction_start",
                "compaction_end",
                "auto_retry_start",
                "auto_retry_end",
            ):
                # Later work invalidates settlement, and another operation
                # cannot inherit role text from an earlier assistant message.
                assistant_in_progress = (
                    event_type in ("message_start", "message_update")
                    and isinstance(message, dict)
                    and message.get("role") == "assistant"
                )
                if (
                    self._settled
                    or tool_activity
                    or assistant_in_progress
                    or event_type in ("turn_start", "auto_retry_start")
                ):
                    self._set_final_text("")
                self._settled = False
            if event_type == "agent_start":
                self._settled = False
                self._set_final_text("")
                self._assistant_failed = False
                self._observe("agent", "agent_start")
            elif event_type == "message_end":
                if isinstance(message, dict) and message.get("role") == "assistant":
                    self._set_final_text(_pi_message_text(message.get("content")))
                    self._assistant_failed = message.get("stopReason") in (
                        "error",
                        "aborted",
                        "length",
                    )
                    if not self._assistant_failed:
                        self._progress()
                    if self._assistant_failed:
                        self._observe("agent", f"stop_reason={message['stopReason']}")
            elif event_type == "agent_settled":
                aborted = record.get("aborted")
                if type(aborted) is not bool:
                    raise AgentProviderError("Pi settlement omitted its native abort status")
                self._settled = True
                self._failed |= self._assistant_failed or aborted
                self._observe("agent", "agent_settled")
            elif event_type in ("tool_execution_start", "tool_execution_end"):
                if event_type == "tool_execution_end" and not record.get("isError"):
                    self._progress()
                self._observe("tool", event_type, record.get("toolCallId"))
            elif event_type in ("compaction_start", "compaction_end"):
                self._observe("context", event_type)
        else:
            if event_type in ("item.started", "item.updated", "item.completed", "error"):
                # Late native activity cannot borrow a prior turn's completion,
                # even when its turn.started frame was missing or out of order.
                if self._settled:
                    self._set_final_text("")
                self._settled = False
            if event_type == "turn.started":
                self._settled = False
                self._set_final_text("")
                self._observe("agent", "turn.started")
            elif event_type == "turn.completed":
                self._progress()
                self._settled = True
                self._observe("agent", "turn.completed")
            elif event_type == "turn.failed":
                self._failed = True
                self._observe("agent", "error")
            elif event_type == "error":
                # Codex can recover transport diagnostics within the same turn.
                # Require its later terminal completion; never parse message prose.
                self._observe("agent", "error")
            elif event_type == "item.completed":
                item = record.get("item")
                if isinstance(item, dict):
                    if item.get("status") == "completed" and item.get("type") in (
                        "command_execution",
                        "mcp_tool_call",
                        "file_change",
                    ):
                        self._progress()
                    if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                        self._set_final_text(item["text"])
                    elif item.get("type") == "error":
                        self._settled = False
                        self._observe("agent", "item.error")
                    elif item.get("type") in ("command_execution", "mcp_tool_call", "file_change"):
                        name = str(item["type"])
                        if name == "command_execution" and item.get("status") in (
                            "in_progress",
                            "completed",
                            "failed",
                            "declined",
                        ):
                            name += f" status={item['status']}"
                        self._observe("tool", name, item.get("id"))


def decode_native_agent_record(line: str) -> dict[str, Any]:
    def unique_pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate event key")
            result[key] = value
        return result

    try:
        value = json.loads(
            line,
            object_pairs_hook=unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite event")),
        )
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            raise ValueError("event must be a typed object")
        return value
    except (ValueError, UnicodeError, TypeError, RecursionError):
        raise AgentProviderError(
            "Native stdout is not a valid bounded JSONL event stream"
        ) from None


def _pi_message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
    return ""
