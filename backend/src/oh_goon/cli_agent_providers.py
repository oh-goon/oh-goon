"""Provider configuration and explicit text requests without Fleet or database setup."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError

from oh_goon.core.errors import FleetDomainError
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    AgentMessage,
    AgentModel,
    AgentProvider,
    AgentProviderError,
    AgentProvidersConfig,
    CodexLoginConnection,
    CodexServiceConnection,
    NativeAgentDefinition,
    NativeAgentName,
    NativeAgentProfile,
    ProviderApi,
)
from oh_goon.integrations.agent_provider_client import AgentProviderClient, resolve_agent_connection
from oh_goon.runtime.agent_providers import (
    agent_providers_path,
    create_agent_providers,
    load_agent_providers,
    read_agent_provider_catalog,
    require_agent_provider_authoring_paths,
    resolve_agent_provider_catalog,
    resolve_native_agent,
    save_agent_provider_catalog,
)

_PROVIDERS: dict[str, tuple[ProviderApi, str, str | None]] = {
    "ollama": ("ollama", "http://127.0.0.1:11434", None),
    "litellm": ("openai-chat-completions", "http://127.0.0.1:4000/v1", None),
    "openrouter": ("openai-chat-completions", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "openai": ("openai-responses", "https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("anthropic-messages", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
}


class UnsupportedNativeSetupCatalog(AgentProviderError):
    code = "UNSUPPORTED_CATALOG_FORMAT"


def _provider_error_message(error: Exception) -> str:
    messages = {
        "UNSUPPORTED_CATALOG_FORMAT": (
            "Guided setup writes JSON catalogs; select a .json path or author TOML manually"
        ),
        "PROVIDER_CONFIGURATION_INVALID": "Provider configuration does not satisfy the catalog contract",
        "PROVIDER_IO_FAILED": "Cannot access the selected provider configuration or input",
        "PROVIDER_REQUEST_INVALID": "Invalid provider configuration or request",
        "FLEET_PLAN_INVALID": "Selected native policy does not satisfy the execution contract",
    }
    return messages.get(
        _provider_error_code(error), "Selected provider or native request was refused"
    )


def _provider_error_code(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "PROVIDER_CONFIGURATION_INVALID"
    if isinstance(error, FleetDomainError):
        return error.code
    return "PROVIDER_IO_FAILED" if isinstance(error, OSError) else "PROVIDER_REQUEST_INVALID"


def _print_provider_refusal(args: argparse.Namespace, error: Exception, *, native: bool) -> None:
    code = _provider_error_code(error)
    if code == "UNSUPPORTED_CATALOG_FORMAT":
        action = "Use --config with a .json path, or manually author the existing TOML catalog."
    elif native and getattr(args, "add_workspace_root", None):
        action = (
            "Select an existing --profile for the harness and add only existing directories "
            "with --add-workspace-root; extension reuses the profile's inference profile and "
            "harness definition and does not change the default profile."
        )
    elif native and isinstance(error, AgentProviderError) and "agent providers setup" in str(error):
        # Preserve the specific prerequisite guidance (e.g. create an
        # inference profile first) instead of a generic refusal.
        action = str(error)
    elif native:
        action = (
            "Inspect the public executable, a new profile name, --workspace-root and --mode; "
            "supply all required options and keep catalog/schema paths outside the native home. "
            "Existing profiles are preserved."
        )
    else:
        action = (
            "Inspect the selected catalog and provider/model selection, including named "
            "environment-variable references; use agent providers validate before requesting work."
        )
    report: dict[str, object] = {
        "status": "rejected",
        "code": code,
        "error": _provider_error_message(error),
        "retryable": error.retryable if isinstance(error, FleetDomainError) else False,
        "safe_next_action": action,
    }
    if native:
        report["schema_version"] = "oh-goon.native-agent-setup/v1"
        report["execution_admitted"] = False
    else:
        report["schema"] = "oh-goon.provider-refusal/v1"
        if isinstance(error, AgentProviderError) and error.usage is not None:
            report["usage"] = error.usage.model_dump(mode="json")
    if args.as_json:
        print(json.dumps(report))
    else:
        print(f"{code}: {report['error']}", file=sys.stderr)
        print(action, file=sys.stderr)


def add_native_setup_command[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    setup = commands.add_parser(
        "setup", help="Configure one installed native agent; observe its version without model work"
    )
    setup.add_argument("harness", choices=("codex", "pi", "opencode"))
    setup.add_argument("--config", type=Path, help="Existing or new JSON provider catalog")
    setup.add_argument("--profile", help="New execution profile name")
    setup.add_argument("--executable", type=Path, help="Selected installed public executable")
    setup.add_argument("--runtime-root", type=Path, action="append", default=[])
    setup.add_argument("--mode", choices=("managed", "codex-login", "codex-service"))
    setup.add_argument(
        "--workspace-root", type=Path, action="append", default=[], help="Allowed workspace root"
    )
    setup.add_argument(
        "--add-workspace-root",
        type=Path,
        action="append",
        default=[],
        help="Add a workspace root to an existing --profile, reusing its inference profile "
        "and harness definition",
    )
    setup.add_argument("--inference-profile", help="Existing model profile for managed inference")
    setup.add_argument(
        "--api-key-env",
        help="Environment variable holding the API key for a provider derived "
        "from the native harness's own configuration (never copied from it)",
    )
    setup.add_argument(
        "--pi-rpc", action="store_true", help="Prepare a headless RPC profile for managed Pi"
    )
    setup.add_argument(
        "--home", type=Path, help="Explicit existing native Codex authentication home"
    )
    setup.add_argument("--model", help="Explicit model for the existing typed Codex connection")
    setup.add_argument("--reasoning-effort", help="Explicit native Codex reasoning selection")
    setup.add_argument("--make-default", action="store_true", help="Select this native default")
    setup.add_argument("--no-input", action="store_true", help="Refuse missing policy choices")
    setup.add_argument("--json", action="store_true", dest="as_json")


def add_native_warmup_command[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    warmup = commands.add_parser(
        "warmup",
        help="Discover installed native agents and report what is usable, without model work",
    )
    warmup.add_argument("--config", type=Path, help="Provider catalog to inspect")
    warmup.add_argument("--json", action="store_true", dest="as_json")


# Setup modes each harness supports; one source for warmup reporting.
_HARNESS_MODES: dict[str, list[str]] = {
    "codex": ["managed", "codex-login", "codex-service"],
    "pi": ["managed"],
    "opencode": ["managed"],
}


def _bubblewrap_overlay_supported() -> tuple[str | None, bool]:
    """Return (executable, supports --overlay-src) for the PATH bubblewrap.

    Older bubblewrap (e.g. 0.9.0) lacks ``--overlay-src``; the isolation
    owner then binds a private copy in attempt-owned scratch instead,
    so overlay support is a reported capability, not a readiness gate.
    Probe once, bounded.
    """
    import shutil

    executable = shutil.which("bwrap")
    if executable is None:
        return None, False
    try:
        from oh_goon.engine.command import run_command

        result = run_command(
            executable,
            "--help",
            timeout=10,
            env=dict(os.environ),
            require_process_group_quiescence=True,
            parent_death_signal=True,
            # --help output is long; --overlay-src appears past 4 KiB.
            max_capture_bytes_per_stream=65536,
        )
        return executable, "--overlay-src" in result.stdout
    except Exception:
        return executable, False


def _warmup_credential_status(provider: object) -> dict[str, Any]:
    """Report whether a credential *reference* is present; never read its value."""
    api_key_env = getattr(provider, "api_key_env", None)
    api_key_file = getattr(provider, "api_key_file", None)
    if api_key_env is not None:
        return {"kind": "env", "reference": api_key_env, "present": api_key_env in os.environ}
    if api_key_file is not None:
        return {
            "kind": "file",
            "reference": api_key_file,
            "present": Path(api_key_file).is_file(),
        }
    return {"kind": "none", "reference": None, "present": True}


def _warmup_home_auth(home: str | None) -> dict[str, Any]:
    """Report whether a native authentication home exists; never read its contents."""
    if home is None:
        return {
            "kind": "native-home",
            "home": None,
            "home_exists": False,
            "auth_file_present": False,
        }
    home_path = Path(home).expanduser()
    return {
        "kind": "native-home",
        "home": str(home_path),
        "home_exists": home_path.is_dir(),
        "auth_file_present": (home_path / "auth.json").is_file(),
    }


def _warmup_profile_auth(catalog: Any, profile: Any) -> dict[str, Any]:
    if profile.codex_service is not None:
        return _warmup_home_auth(profile.codex_service.home)
    if profile.codex_login is not None:
        return _warmup_home_auth(profile.codex_login.home)
    if profile.inference_profile is not None and catalog is not None:
        model = catalog.models.get(profile.inference_profile)
        if model is not None and model.provider in catalog.providers:
            return {
                "kind": "inference",
                "model": profile.inference_profile,
                "credential": _warmup_credential_status(catalog.providers[model.provider]),
            }
        return {"kind": "inference", "model": profile.inference_profile, "credential": None}
    return {"kind": "native-owned"}


def _warmup_profile_ready(profile: Any, auth: dict[str, Any]) -> bool:
    """Presence-only readiness for one profile; never qualification.

    Bubblewrap backends stay ready without ``--overlay-src``: the
    isolation owner falls back to a private copy in attempt-owned
    scratch, preserving the same private-writes guarantee.
    """
    if auth["kind"] == "native-home":
        return bool(auth["home_exists"] and auth["auth_file_present"])
    if auth["kind"] == "inference":
        credential = auth.get("credential")
        return bool(credential is not None and credential.get("present") is True)
    return True


def _warmup_blockers(
    harness: str,
    entry: dict[str, Any],
    own_profiles: list[tuple[str, Any, dict[str, Any]]],
) -> list[str]:
    """Human-readable reasons this harness is not ready; empty when ready."""
    blockers: list[str] = []
    if entry["status"] == "missing":
        blockers.append(f"{harness} executable not found")
        return blockers
    if entry["status"] == "version-unavailable":
        blockers.append(f"{harness} version probe failed")
    if not own_profiles:
        blockers.append("no profile configured")
        return blockers
    for name, _profile, auth in own_profiles:
        if auth["kind"] == "native-home":
            if not auth["home_exists"]:
                blockers.append(f"profile {name} native home missing")
            elif not auth["auth_file_present"]:
                blockers.append(f"profile {name} auth.json missing")
        elif auth["kind"] == "inference":
            credential = auth.get("credential")
            if credential is None or credential.get("present") is not True:
                blockers.append(f"profile {name} credential reference missing")
    return blockers


def _warmup_decision(
    harnesses: dict[str, dict[str, Any]], defaults: dict[str, Any]
) -> dict[str, Any]:
    """One actionable verdict from warmup facts; never qualification.

    Native-first preference is OpenCode, then Pi, then Codex, with
    version-qualified harnesses preferred within each rank so an
    unqualified harness does not shadow a qualified one.
    """
    preference = {"opencode": 0, "pi": 1, "codex": 2}
    ordered = sorted(
        harnesses.items(),
        key=lambda item: (
            preference.get(item[0], 3),
            0 if item[1].get("service_version_qualified") else 1,
        ),
    )
    default_profile = defaults.get("default_native_profile")
    for name, entry in ordered:
        if entry.get("ready"):
            ready = entry["ready_profiles"]
            profile = default_profile if default_profile in ready else ready[0]
            return {
                "action": "run",
                "harness": name,
                "profile": profile,
                "command": f"oh-goon run <run.yml> (native profile {profile})",
                "blockers": [],
            }
    for name, entry in ordered:
        if entry["status"] == "present" and entry["profiles"]:
            return {
                "action": "fix",
                "harness": name,
                "profile": entry["profiles"][0]["name"],
                "command": entry["next_step"],
                "blockers": entry["blockers"],
            }
    for name, entry in ordered:
        if entry["status"] == "present":
            return {
                "action": "setup",
                "harness": name,
                "profile": None,
                "command": entry["next_step"],
                "blockers": entry["blockers"],
            }
    return {
        "action": "install",
        "harness": None,
        "profile": None,
        "command": "Install codex, pi, or opencode, then run: oh-goon agent warmup",
        "blockers": [f"{name}: executable not found" for name in harnesses],
    }


def _warmup_hardware() -> dict[str, Any]:
    hardware: dict[str, Any] = {"cpu_count": os.cpu_count()}
    try:
        fields: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] in {"MemTotal:", "MemAvailable:"}:
                fields[parts[0][:-1]] = int(parts[1]) * 1024
        hardware["memory_total_bytes"] = fields.get("MemTotal")
        hardware["memory_available_bytes"] = fields.get("MemAvailable")
    except (OSError, ValueError):
        hardware["memory_total_bytes"] = None
        hardware["memory_available_bytes"] = None
    return hardware


def _warmup_hashmarks_report() -> dict[str, Any]:
    """Package identity plus daemon/CodeMap status for the current workspace.

    The package check uses the public integration export; the daemon is
    probed through Hashmarks' own CLI, never its internals. A stopped
    daemon does not block Oh-Goon execution, but daemon-backed
    navigation (find/refs/affected/tests/verification relevance) is
    unavailable until it is started and the CodeMap is synced.
    """
    import shutil

    report: dict[str, Any] = {"status": "unavailable"}
    try:
        from oh_goon.integrations.hashmarks import (
            loaded_hashmarks_version,
            require_loaded_hashmarks_runtime,
        )

        report = {
            "status": "loaded",
            "version": loaded_hashmarks_version(),
            "producer_identity": require_loaded_hashmarks_runtime(),
        }
    except Exception as exc:
        report["error"] = type(exc).__name__
    daemon: dict[str, Any] = {"status": "unavailable"}
    executable = shutil.which("hashmarks")
    if executable is not None:
        try:
            from oh_goon.engine.command import run_command

            result = run_command(
                executable,
                "daemon",
                "status",
                "--workspace",
                str(Path.cwd()),
                timeout=10,
                env=dict(os.environ),
                require_process_group_quiescence=True,
                parent_death_signal=True,
                max_capture_bytes_per_stream=65536,
            )
            if result.returncode != 0:
                # A stopped daemon exits non-zero without a status payload;
                # that is "not running", not a parse failure.
                daemon["error"] = "daemon not running"
            else:
                parsed = json.loads(result.stdout)
                if isinstance(parsed, dict) and parsed.get("ok") is True:
                    daemon = {
                        "status": "running",
                        "pid": parsed.get("pid"),
                        "generation": parsed.get("generation"),
                        "capabilities": parsed.get("capabilities", []),
                        "socket": parsed.get("socket"),
                        "state_dir": parsed.get("state_dir"),
                    }
                else:
                    daemon["error"] = "daemon status did not report ok"
        except Exception as exc:
            daemon["error"] = type(exc).__name__
    report["daemon"] = daemon
    report["codemap"] = "daemon-backed" if daemon["status"] == "running" else "local-fallback"
    if daemon["status"] == "running":
        report["missing_capabilities"] = []
    else:
        report["missing_capabilities"] = [
            "find",
            "refs",
            "affected",
            "tests",
            "verification-relevance",
            "map",
        ]
        report["next_step"] = (
            "hashmarks daemon start --workspace . && hashmarks --workspace . map sync"
        )
    return report


def collect_native_agent_warmup(config: Path | None = None) -> dict[str, Any]:
    """Read-only native-agent discovery report, shared by warmup and doctor.

    Never submits a task, connects to a model, or admits execution. A
    version observation is not qualification: every harness reports
    NOT_QUALIFIED until an admitted Run proves its mode.
    """
    import shutil

    from oh_goon.runtime.agent_providers import agent_providers_path, load_agent_providers

    catalog_path = agent_providers_path(os.environ, explicit=config)
    catalog = None
    catalog_error = None
    if catalog_path.exists():
        try:
            catalog = load_agent_providers(catalog_path)
        except (OSError, ValueError) as exc:
            catalog_error = type(exc).__name__
    definitions = catalog.native_agents if catalog is not None else {}
    profiles = catalog.native_profiles if catalog is not None else {}
    bwrap_executable, overlay_supported = _bubblewrap_overlay_supported()
    bubblewrap: dict[str, Any] = {
        "executable": bwrap_executable,
        "overlay_supported": overlay_supported,
    }
    harnesses: dict[str, dict[str, Any]] = {}
    for harness in ("codex", "pi", "opencode"):
        definition = definitions.get(harness)
        executable = (
            Path(definition.executable)
            if definition is not None and definition.executable
            else None
        )
        if executable is None:
            found = shutil.which(harness)
            executable = Path(found) if found else None
        entry: dict[str, Any] = {"executable": str(executable) if executable else None}
        if executable is None or not executable.is_file():
            entry["status"] = "missing"
        else:
            try:
                entry["version"] = _native_setup_version(executable, harness)
                entry["status"] = "present"
            except AgentProviderError:
                entry["status"] = "version-unavailable"
        # One auth observation per profile, reused by the entry, the
        # readiness verdict and the blockers below.
        own_profiles = [
            (name, profile, _warmup_profile_auth(catalog, profile))
            for name, profile in profiles.items()
            if harness in profile.allowed_agents
        ]
        entry["profiles"] = [
            {
                "name": name,
                "backend": profile.backend,
                "inference_profile": profile.inference_profile,
                "auth": auth,
            }
            for name, profile, auth in own_profiles
        ]
        entry["qualification"] = "NOT_QUALIFIED"
        from oh_goon.integrations.agent_native_execution import (
            native_agent_service_version_qualified,
        )

        entry["service_version_qualified"] = native_agent_service_version_qualified(
            harness, entry.get("version")
        )
        if entry["status"] == "missing":
            entry["next_step"] = f"Install {harness} or select its executable with --executable"
        elif entry["profiles"]:
            entry["next_step"] = (
                "Configured: prepare a workflow with one of these profiles to qualify it"
            )
        else:
            inference = catalog.default_model if catalog is not None else None
            setup_command = (
                f"oh-goon agent setup {harness} --config {catalog_path}"
                f" --profile {harness}-managed --executable {entry['executable']}"
                " --workspace-root <workspace-root> --mode managed"
                f" --inference-profile {inference or '<inference-profile>'}"
            )
            if inference is None and harness == "opencode":
                # Native-first: managed OpenCode setup derives its
                # inference profile from the harness's own global
                # configuration; no providers prerequisite is needed.
                # (Setup itself falls back to providers guidance when
                # no harness default can be derived.)
                entry["next_step"] = setup_command.replace(
                    " --inference-profile <inference-profile>", ""
                )
            elif inference is None:
                # No inference profile exists yet: creating one is the
                # prerequisite, through the existing providers owner.
                entry["next_step"] = (
                    f"oh-goon agent providers setup --config {catalog_path}"
                    " --provider <provider> --model <model-id> --profile <inference-profile>,"
                    f" then: {setup_command}"
                )
            else:
                entry["next_step"] = setup_command
        entry["modes"] = _HARNESS_MODES[harness]
        # Readiness: executable + observed version + at least one profile
        # whose backend requirement (Bubblewrap overlay) and auth presence
        # both check out. Presence only — never qualification.
        entry["ready_profiles"] = [
            name
            for name, profile, auth in own_profiles
            if _warmup_profile_ready(profile, auth)
        ]
        entry["ready"] = entry["status"] == "present" and bool(entry["ready_profiles"])
        entry["blockers"] = _warmup_blockers(harness, entry, own_profiles)
        harnesses[harness] = entry
    defaults: dict[str, Any] = {
        "default_model": catalog.default_model if catalog is not None else None,
        "default_native_profile": (catalog.default_native_profile if catalog is not None else None),
        "model": None,
    }
    if catalog is not None and catalog.default_model in catalog.models:
        model = catalog.models[catalog.default_model]
        provider = catalog.providers.get(model.provider)
        defaults["model"] = {
            "name": catalog.default_model,
            "provider": model.provider,
            "model_id": model.model,
            "base_url": provider.base_url if provider is not None else None,
            "credential": _warmup_credential_status(provider) if provider is not None else None,
        }
    hashmarks = _warmup_hashmarks_report()
    report: dict[str, Any] = {
        "schema_version": "oh-goon.native-agent-warmup/v1",
        "execution_admitted": False,
        "catalog": str(catalog_path) if catalog is not None else None,
        "catalog_error": catalog_error,
        "defaults": defaults,
        "hardware": {**_warmup_hardware(), "sandbox_ready": bubblewrap["executable"] is not None},
        "bubblewrap": bubblewrap,
        "hashmarks": hashmarks,
        "harnesses": harnesses,
        "decision": _warmup_decision(harnesses, defaults),
        "qualification": "NOT_QUALIFIED",
    }
    return report


def run_native_warmup_command(args: argparse.Namespace) -> int:
    report = collect_native_agent_warmup(getattr(args, "config", None))
    defaults = report["defaults"]
    bubblewrap = report["bubblewrap"]
    hashmarks = report["hashmarks"]
    harnesses = report["harnesses"]
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("Native agent warmup (diagnostic only; nothing qualified or admitted)")
        decision = report["decision"]
        print(
            f"  DECISION: {decision['action']}"
            f" harness={decision['harness']} profile={decision['profile']}"
        )
        print(f"  next: {decision['command']}")
        print(
            f"  defaults: model={defaults['default_model']}"
            f" native_profile={defaults['default_native_profile']}"
        )
        hardware = report["hardware"]
        print(
            f"  hardware: cpu={hardware['cpu_count']}"
            f" memory_total={hardware['memory_total_bytes']}"
            f" memory_available={hardware['memory_available_bytes']}"
            f" sandbox_ready={hardware['sandbox_ready']}"
        )
        print(
            f"  bubblewrap: {bubblewrap['executable'] or 'missing'}"
            f" (overlay-src: {'yes' if bubblewrap['overlay_supported'] else 'no'})"
        )
        print(
            f"  hashmarks: {hashmarks['status']}"
            f" version={hashmarks.get('version')}"
            f" producer_identity={str(hashmarks.get('producer_identity', ''))[:16]}"
            f" daemon={hashmarks['daemon']['status']}"
            f" codemap={hashmarks['codemap']}"
        )
        if hashmarks["missing_capabilities"]:
            print(f"      missing (daemon down): {', '.join(hashmarks['missing_capabilities'])}")
            print(f"      next: {hashmarks['next_step']}")
        for name, entry in harnesses.items():
            profiles_text = ", ".join(str(p["name"]) for p in entry["profiles"]) or "none"
            print(
                f"  {name}: {entry['status']} ready={entry['ready']}"
                f" executable={entry['executable']}"
                f" version={entry.get('version')}"
                f" profiles=[{profiles_text}]"
            )
            for blocker in entry["blockers"]:
                print(f"      blocked: {blocker}")
    return 0


def _setup_choice(args: argparse.Namespace, value: str | None, label: str) -> str:
    if value is None:
        if args.no_input or args.as_json or not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise AgentProviderError(f"Native setup requires {label}; provide its explicit option")
        print(f"{label}: ", end="", file=sys.stderr, flush=True)
        try:
            value = input().strip()
        except EOFError:
            raise AgentProviderError(f"Native setup requires {label}") from None
    if not value.strip():
        raise AgentProviderError(f"Native setup requires {label}")
    return value


def _require_setup_catalog_separation(home: str | None, requested: Path, resolved: Path) -> None:
    from oh_goon.integrations.agent_native_execution import (
        require_codex_authentication_home_separation,
    )

    paths = (
        requested,
        requested.with_suffix(".schema.json"),
        resolved,
        resolved.with_suffix(".schema.json"),
    )
    if home is not None:
        require_codex_authentication_home_separation(Path(home), paths)
    require_agent_provider_authoring_paths(paths)


def _run_native_setup_add_workspace_root(args: argparse.Namespace) -> int:
    """Extend one existing native profile's workspace roots without re-creating it.

    Only ``workspace_roots`` changes: the profile's backend, allowed agents,
    inference profile, Codex connection and the harness definition are reused
    exactly as authored. The extended candidate is validated through the
    same owners as creation (catalog resolution, native resolution, workspace
    scope, compatibility, version and digest observation) before the existing
    catalog writer publishes it against the captured revision, so extension
    cannot bypass profile identity or containment checks and is idempotent.
    """
    from oh_goon.integrations.agent_native_execution import (
        native_agent_qualified_service_version,
        native_executable_sha256,
    )
    from oh_goon.integrations.fleet_plan_native_steps import require_native_agent_compatibility
    from oh_goon.integrations.fleet_plan_process_isolation import require_native_workspace_scope

    try:
        profile_name = args.profile
        if profile_name is None or not profile_name.strip():
            raise AgentProviderError("--add-workspace-root requires an existing --profile")
        if any(
            (
                args.workspace_root,
                args.executable is not None,
                args.runtime_root,
                args.mode is not None,
                args.inference_profile is not None,
                args.pi_rpc,
                args.home is not None,
                args.model is not None,
                args.reasoning_effort is not None,
                args.make_default,
            )
        ):
            raise AgentProviderError(
                "--add-workspace-root extends an existing profile; do not supply creation "
                "options such as --executable, --mode, --inference-profile or --make-default"
            )
        requested_roots = [root.expanduser().resolve() for root in args.add_workspace_root]
        if not requested_roots:
            raise AgentProviderError("--add-workspace-root requires at least one workspace root")
        requested_path = agent_providers_path(os.environ, args.config, resolve=False)
        path = requested_path.resolve()
        if path.suffix.lower() != ".json":
            raise UnsupportedNativeSetupCatalog(
                "Guided setup writes JSON catalogs; select --config with a .json path or "
                "author the existing TOML catalog manually"
            )
        _require_setup_catalog_separation(None, requested_path, path)
        catalog = read_agent_provider_catalog(path, missing_ok=True, for_authoring=True)
        config = catalog.config
        existing = config.native_profiles.get(profile_name)
        if existing is None:
            raise AgentProviderError(
                f"Native profile {profile_name} does not exist; "
                "create it with agent setup before adding workspace roots"
            )
        harness = cast(NativeAgentName, args.harness)
        if harness not in existing.allowed_agents:
            raise AgentProviderError(
                "Selected native agent is not allowed by the execution profile"
            )
        normalized_existing = tuple(
            str(Path(root).expanduser().resolve()) for root in existing.workspace_roots
        )
        merged: list[str] = []
        for root in (*normalized_existing, *(str(root) for root in requested_roots)):
            if root not in merged:
                merged.append(root)
        if len(merged) > 32:
            raise AgentProviderError("Native workspace roots exceed the profile limit")
        added = [str(root) for root in requested_roots if str(root) not in normalized_existing]
        extended = existing.model_copy(update={"workspace_roots": tuple(merged)})
        candidate = AgentProvidersConfig.model_validate(
            {
                **config.model_dump(mode="python", by_alias=True, exclude_unset=True),
                "native_profiles": {**config.native_profiles, profile_name: extended},
            }
        )
        resolved = resolve_agent_provider_catalog(candidate, path)
        selected = resolve_native_agent(
            resolved,
            harness,
            profile_name,
            workspace=requested_roots[0],
            environment=os.environ,
        )
        require_native_workspace_scope(requested_roots[0], selected)
        require_native_agent_compatibility(selected)
        assert selected.definition.executable is not None
        executable = Path(selected.definition.executable)
        from oh_goon.integrations.hashmarks import require_loaded_hashmarks_runtime

        require_loaded_hashmarks_runtime()
        _require_setup_catalog_separation(None, requested_path, path)
        version = _native_setup_version(executable, harness)
        if native_executable_sha256(executable) != selected.executable_sha256:
            raise AgentProviderError("Selected native executable changed during setup")
        if extended.backend == "bubblewrap":
            bwrap_executable, _overlay_supported = _bubblewrap_overlay_supported()
            if bwrap_executable is None:
                raise AgentProviderError("Managed native setup requires a bubblewrap executable")
        if extended.codex_service is not None:
            qualified = native_agent_qualified_service_version("codex")
            if version != qualified:
                raise AgentProviderError(
                    f"Codex service setup requires the qualified codex-cli {qualified} build"
                )
        _require_setup_catalog_separation(None, requested_path, path)
        save_agent_provider_catalog(path, candidate, expected_revision=catalog.revision)
        mode = (
            "codex-service"
            if extended.codex_service is not None
            else "codex-login" if extended.codex_login is not None else "managed"
        )
        report = {
            "schema_version": "oh-goon.native-agent-setup/v1",
            "status": "configured_not_qualified",
            "config": str(path),
            "agent": harness,
            "profile": profile_name,
            "default_native_profile": candidate.default_native_profile,
            "mode": mode,
            "workspace_roots": merged,
            "added_workspace_roots": added,
            "executable": str(executable),
            "executable_sha256": selected.executable_sha256,
            "native_version": version,
            "execution_admitted": False,
            "qualification": "NOT_QUALIFIED",
            "native_authentication": "unverified",
        }
    except (AgentProviderError, FleetDomainError, OSError, ValueError) as exc:
        _print_provider_refusal(args, exc, native=True)
        return 2
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"Extended native {harness} profile {profile_name} workspace roots: {path}")
        print(f"Observed native version {version}. Execution remains NOT_QUALIFIED.")
    return 0


def _opencode_global_config_paths(environment: Any) -> list[Path]:
    """Candidate OpenCode global configuration locations, in preference order."""
    home = Path.home()
    candidates = [home / ".opencode" / "opencode.json"]
    config_home = environment.get("XDG_CONFIG_HOME") if isinstance(environment, dict) else None
    base = Path(config_home).expanduser() if config_home else home / ".config"
    candidates.extend(
        [base / "opencode" / "opencode.json", base / "opencode" / "opencode.jsonc"]
    )
    return candidates


def _strip_jsonc_comments(text: str) -> str:
    """Remove JSONC line comments without touching string contents."""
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
            index += 2
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _discover_opencode_default(environment: Any) -> dict[str, Any] | None:
    """Read only provider names, base URLs and model IDs from OpenCode's
    own global configuration. Key values are never read or copied; the
    result reports only whether a credential is present inline."""
    import re

    for path in _opencode_global_config_paths(environment):
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if path.suffix == ".jsonc":
            raw = _strip_jsonc_comments(raw)
            raw = re.sub(r",(\s*[}\]])", r"\1", raw)
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        default_model = data.get("model")
        providers = data.get("providers")
        if not isinstance(default_model, str) or "/" not in default_model:
            continue
        if not isinstance(providers, dict):
            continue
        provider_name, model_id = default_model.split("/", 1)
        entry = providers.get(provider_name)
        if not isinstance(entry, dict):
            continue
        settings = entry.get("settings") if isinstance(entry.get("settings"), dict) else {}
        base_url = settings.get("baseURL")
        if not isinstance(base_url, str) or not base_url:
            continue
        models = entry.get("models") if isinstance(entry.get("models"), dict) else {}
        if model_id not in models:
            continue
        return {
            "provider": provider_name,
            "model": model_id,
            "base_url": base_url,
            "has_inline_key": bool(settings.get("apiKey")),
        }
    return None


def _derive_opencode_inference(
    args: argparse.Namespace, config: Any
) -> tuple[Any, str] | None:
    """Derive a managed inference profile from OpenCode's own config.

    Returns (updated catalog config, inference profile name) or None
    when no unambiguous default model exists. Inline credentials are
    never copied: a provider with an inline key requires an explicit
    --api-key-env reference; a keyless provider needs none.
    """
    from oh_goon.core.models.agent_providers import AgentModel, AgentProvider

    discovered = _discover_opencode_default(os.environ)
    if discovered is None:
        return None
    provider_name = discovered["provider"]
    if provider_name in config.providers:
        # The catalog already knows this provider. The harness
        # configuration stays authoritative: if its default model or
        # endpoint has drifted from the catalog entry, refuse rather
        # than silently execute against stale derived metadata.
        existing = config.providers[provider_name]
        if existing.base_url != discovered["base_url"]:
            raise AgentProviderError(
                f"OpenCode provider {provider_name!r} now points at "
                f"{discovered['base_url']!r} but the catalog records "
                f"{existing.base_url!r}; re-derive by removing the stale "
                "catalog entry or select --inference-profile explicitly."
            )
        for name, model in config.models.items():
            if model.provider == provider_name and model.model == discovered["model"]:
                return config, name
        # Same provider and endpoint, new harness default model: a valid
        # derived change. Refresh by adding the model entry only — no
        # credential, endpoint or pinned default changes.
        profile_name = f"{provider_name}-{discovered['model']}"
        if profile_name in config.models:
            # The generated name is taken by a different provider/model
            # (the match loop above would have returned it otherwise);
            # never bind the new profile to that unrelated entry.
            raise AgentProviderError(
                f"Derived profile name {profile_name!r} already exists for "
                "a different provider/model; select --inference-profile "
                "explicitly or rename the existing catalog entry."
            )
        return config.model_copy(
            update={
                "models": {
                    **config.models,
                    profile_name: AgentModel(
                        provider=provider_name, model=discovered["model"]
                    ),
                }
            }
        ), profile_name
    if discovered["has_inline_key"] and not getattr(args, "api_key_env", None):
        raise AgentProviderError(
            f"OpenCode provider {provider_name!r} uses an inline key in its own "
            "configuration; OH-Goon never copies credentials. Re-run with "
            "--api-key-env <ENV> naming an environment variable that holds the key."
        )
    profile_name = f"{provider_name}-{discovered['model']}"
    existing_model = config.models.get(profile_name)
    if existing_model is not None and (
        existing_model.provider != provider_name or existing_model.model != discovered["model"]
    ):
        raise AgentProviderError(
            f"Derived profile name {profile_name!r} already exists for a "
            "different provider/model; select --inference-profile "
            "explicitly or rename the existing catalog entry."
        )
    updated = config.model_copy(
        update={
            "providers": {
                **config.providers,
                provider_name: AgentProvider(
                    api="openai-chat-completions",
                    base_url=discovered["base_url"],
                    api_key_env=getattr(args, "api_key_env", None),
                ),
            },
            "models": {
                **config.models,
                profile_name: AgentModel(provider=provider_name, model=discovered["model"]),
            },
            # First derivation only: never displace an existing pin.
            **({"default_model": profile_name} if config.default_model is None else {}),
        }
    )
    return updated, profile_name


def run_native_setup_command(args: argparse.Namespace) -> int:
    """Add one explicit native selection; native login and model state stay untouched."""
    if getattr(args, "add_workspace_root", None):
        return _run_native_setup_add_workspace_root(args)
    from oh_goon.integrations.agent_native_execution import native_executable_sha256
    from oh_goon.integrations.fleet_plan_native_steps import require_native_agent_compatibility

    try:
        mode = (
            args.mode if args.mode is not None else ("managed" if args.harness != "codex" else None)
        )
        mode = _setup_choice(args, mode, "--mode (managed, codex-login or codex-service)")
        if mode not in {"managed", "codex-login", "codex-service"}:
            raise AgentProviderError("Select managed, codex-login or codex-service setup mode")
        if args.harness != "codex" and mode != "managed":
            raise AgentProviderError("Protected native login/service setup requires Codex")
        if args.pi_rpc and (args.harness != "pi" or mode != "managed"):
            raise AgentProviderError("Pi RPC requires managed Pi setup")
        if mode == "managed" and any(
            value is not None for value in (args.home, args.model, args.reasoning_effort)
        ):
            raise AgentProviderError("Managed setup uses its configured inference profile")
        if mode != "managed" and args.inference_profile is not None:
            raise AgentProviderError("Protected Codex setup cannot select managed inference")
        roots = args.workspace_root or [Path(_setup_choice(args, None, "--workspace-root"))]
        workspace_roots = tuple(str(root.expanduser().resolve()) for root in roots)
        home = model = reasoning = None
        if mode != "managed":
            home = str(
                Path(_setup_choice(args, str(args.home) if args.home else None, "--home"))
                .expanduser()
                .resolve()
            )
            model = _setup_choice(args, args.model, "--model")
            reasoning = _setup_choice(args, args.reasoning_effort, "--reasoning-effort")
        requested_path = agent_providers_path(os.environ, args.config, resolve=False)
        path = requested_path.resolve()
        if path.suffix.lower() != ".json":
            raise UnsupportedNativeSetupCatalog(
                "Guided setup writes JSON catalogs; select --config with a .json path or "
                "author the existing TOML catalog manually"
            )
        _require_setup_catalog_separation(home, requested_path, path)
        catalog = read_agent_provider_catalog(path, missing_ok=True, for_authoring=True)
        config = catalog.config
        profile_name = args.profile if args.profile is not None else f"{args.harness}-{mode}"
        if profile_name in config.native_profiles:
            raise AgentProviderError("Native profile already exists; select a new --profile name")
        harness = cast(NativeAgentName, args.harness)
        definition = config.native_agents.get(harness)
        if definition is None:
            definition = NativeAgentDefinition(
                executable=str(args.executable.expanduser().resolve())
                if args.executable is not None
                else None,
                runtime_roots=tuple(str(root.expanduser().resolve()) for root in args.runtime_root),
            )
        elif args.executable is not None or args.runtime_root:
            raise AgentProviderError(
                "Native agent definition already exists; reuse it without --executable or --runtime-root"
            )
        if mode == "managed":
            derived_inference: str | None = None
            if args.inference_profile is None and args.harness == "opencode":
                # Native-first: derive (or refresh) the managed
                # inference profile from OpenCode's own global
                # configuration instead of requiring a hand-authored
                # OH-Goon catalog. Explicit --inference-profile wins.
                derived = _derive_opencode_inference(args, config)
                if derived is not None:
                    config, derived_inference = derived
            try:
                # Explicitness is `is not None`: a blank explicit
                # --inference-profile must refuse, not fall back.
                inference_value = (
                    args.inference_profile
                    if args.inference_profile is not None
                    else derived_inference if derived_inference is not None else config.default_model
                )
                inference = _setup_choice(
                    args,
                    inference_value,
                    "--inference-profile from the provider catalog",
                )
            except AgentProviderError as exc:
                # No inference profile exists yet: name the existing
                # providers owner as the prerequisite instead of a
                # bare refusal, so fresh setups do not require
                # hand-authoring the catalog.
                raise AgentProviderError(
                    f"{exc} Create one first with: oh-goon agent providers setup"
                    f" --config {path} --provider <provider> --model <model-id>"
                    " --profile <inference-profile>, then retry agent setup"
                ) from None
            profile = NativeAgentProfile(
                backend="bubblewrap",
                allowed_agents=(harness,),
                workspace_roots=workspace_roots,
                inference_profile=inference,
                pi_rpc=args.pi_rpc,
            )
        else:
            assert home is not None and model is not None and reasoning is not None
            connection = {"home": home, "model": model, "reasoning_effort": reasoning}
            profile = NativeAgentProfile(
                backend="local",
                allowed_agents=(harness,),
                workspace_roots=workspace_roots,
                codex_login=CodexLoginConnection(**connection) if mode == "codex-login" else None,
                codex_service=CodexServiceConnection(**connection)
                if mode == "codex-service"
                else None,
            )
        candidate = AgentProvidersConfig.model_validate(
            {
                **config.model_dump(mode="python", by_alias=True, exclude_unset=True),
                "native_agents": {**config.native_agents, harness: definition},
                "native_profiles": {**config.native_profiles, profile_name: profile},
                "default_native_profile": profile_name
                if args.make_default
                else config.default_native_profile,
            }
        )
        resolved = resolve_agent_provider_catalog(candidate, path)
        selected = resolve_native_agent(
            resolved,
            harness,
            profile_name,
            workspace=Path(workspace_roots[0]),
            environment=os.environ,
        )
        require_native_agent_compatibility(selected)
        assert selected.definition.executable is not None
        executable = Path(selected.definition.executable)
        from oh_goon.integrations.hashmarks import require_loaded_hashmarks_runtime

        require_loaded_hashmarks_runtime()
        _require_setup_catalog_separation(home, requested_path, path)
        version = _native_setup_version(executable, harness)
        if native_executable_sha256(executable) != selected.executable_sha256:
            raise AgentProviderError("Selected native executable changed during setup")
        if mode == "managed":
            # Managed profiles always run under Bubblewrap. Refuse here,
            # before writing the catalog, only when Bubblewrap is absent;
            # without --overlay-src the isolation owner binds a private
            # copy in attempt-owned scratch with the same guarantees.
            bwrap_executable, _overlay_supported = _bubblewrap_overlay_supported()
            if bwrap_executable is None:
                raise AgentProviderError(
                    "Managed native setup requires a bubblewrap executable"
                )
        if mode == "codex-service":
            from oh_goon.integrations.agent_native_execution import (
                native_agent_qualified_service_version,
            )

            qualified = native_agent_qualified_service_version("codex")
            if version != qualified:
                raise AgentProviderError(
                    f"Codex service setup requires the qualified codex-cli {qualified} build"
                )
        if harness not in config.native_agents:
            candidate = candidate.model_copy(
                update={"native_agents": {**candidate.native_agents, harness: selected.definition}}
            )
        _require_setup_catalog_separation(home, requested_path, path)
        save_agent_provider_catalog(path, candidate, expected_revision=catalog.revision)
        report = {
            "schema_version": "oh-goon.native-agent-setup/v1",
            "status": "configured_not_qualified",
            "config": str(path),
            "agent": harness,
            "profile": profile_name,
            "default_native_profile": candidate.default_native_profile,
            "mode": mode,
            "executable": str(executable),
            "executable_sha256": selected.executable_sha256,
            "native_version": version,
            "execution_admitted": False,
            "qualification": "NOT_QUALIFIED",
            "native_authentication": "unverified",
        }
    except (AgentProviderError, FleetDomainError, OSError, ValueError) as exc:
        _print_provider_refusal(args, exc, native=True)
        return 2
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"Configured native {harness} profile {profile_name}: {path}")
        print(f"Observed native version {version}. Execution remains NOT_QUALIFIED.")
    return 0


def _native_setup_version(executable: Path, harness: NativeAgentName) -> str:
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
    prefix = {"codex": r"(?:codex-cli )?", "pi": r"(?:pi )?", "opencode": r"(?:opencode )?"}
    version = re.fullmatch(
        prefix[harness] + r"v?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?)", result.stdout.strip()
    )
    if (
        result.returncode != 0
        or not result.supervisor.final_process_group_quiescent
        or result.stdout_truncated
        or version is None
    ):
        raise AgentProviderError("Native executable did not report a bounded version observation")
    return version.group(1)


def agent_connection_from_args(args: argparse.Namespace) -> AgentConnection:
    path = agent_providers_path(os.environ, explicit=getattr(args, "agent_providers_file", None))
    return AgentConnection.select(
        load_agent_providers(path), getattr(args, "agent_model_profile", None)
    )


def repair_provider_connections(
    primary_profile: str, alternatives: list[tuple[str, str]]
) -> tuple[AgentConnection, tuple[AgentConnection, ...]]:
    """Resolve the ordered disclosure selection from one catalog, without reading credentials."""
    from oh_goon.core.agent_provider_routes import (
        MAX_FAILOVER_CONNECTIONS,
        validate_failover_connections,
    )

    if not 1 <= len(alternatives) <= MAX_FAILOVER_CONNECTIONS:
        raise AgentProviderError("Select one to three alternate providers")
    catalog = load_agent_providers(agent_providers_path(os.environ))
    primary = AgentConnection.select(catalog, primary_profile)
    selected = []
    for provider, profile in alternatives:
        connection = AgentConnection.select(catalog, profile)
        if connection.provider_name != provider:
            raise AgentProviderError("Alternate provider does not match the selected profile")
        selected.append(connection)
    return primary, validate_failover_connections(primary, tuple(selected))


def add_provider_commands[_Parser: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[_Parser],
) -> None:
    providers = commands.add_parser(
        "providers", help="Configure external model provider connections"
    )
    actions = providers.add_subparsers(dest="provider_command", required=True)
    for name, help_text in (
        ("setup", "Create provider/model configuration and its JSON schema without connecting"),
        ("schema", "Print the provider configuration JSON schema"),
        ("path", "Print the selected provider configuration path"),
        ("list", "List configured providers and model profiles without connecting"),
        ("validate", "Validate configuration offline, without credentials or installed servers"),
        ("request", "Send explicitly supplied text to one configured model profile"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument(
            "--config", type=Path, help="Select one JSON or TOML configuration file"
        )
        action.add_argument("--json", action="store_true", dest="as_json")
        if name == "setup":
            action.add_argument("--provider", required=True, choices=tuple(_PROVIDERS))
            action.add_argument("--model", required=True, help="Installed model or gateway alias")
            action.add_argument("--profile", default="default")
            action.add_argument("--base-url", help="Override the provider's setup URL")
            action.add_argument("--api-key-env", help="Environment variable containing the API key")
        if name == "request":
            action.add_argument(
                "--model", help="Configured model profile; otherwise use default_model"
            )
            source = action.add_mutually_exclusive_group(required=True)
            source.add_argument("--prompt", help="Explicit text to send")
            source.add_argument(
                "--prompt-file", type=Path, help="UTF-8 text file, or - for standard input"
            )


def _provider_config_report(config: AgentProvidersConfig, path: Path) -> dict[str, object]:
    """Offline catalog report; never connects or reads credentials."""
    report: dict[str, object] = {
        "status": "configured_not_connected",
        "config": str(path),
        "default_model": config.default_model,
        "providers": {
            name: {
                "api": provider.api,
                "base_url": provider.base_url,
                "api_key_env": provider.api_key_env,
                "api_key_file": provider.api_key_file,
                "header_names": list(provider.headers),
                "headers_from_env": provider.headers_from_env,
            }
            for name, provider in config.providers.items()
        },
        "models": {
            name: {"provider": model.provider, "model": model.model}
            for name, model in config.models.items()
        },
    }
    if config.default_native_profile is not None:
        report["default_native_profile"] = config.default_native_profile
    return report


def run_provider_command(args: argparse.Namespace) -> int:
    path = agent_providers_path(os.environ, args.config)
    report: dict[str, object]
    try:
        if args.provider_command == "schema":
            print(json.dumps(AgentProvidersConfig.model_json_schema(), indent=2))
            return 0
        elif args.provider_command == "setup":
            api, base_url, key_name = _PROVIDERS[args.provider]
            config = AgentProvidersConfig(
                default_model=args.profile,
                providers={
                    args.provider: AgentProvider(
                        api=api,
                        base_url=args.base_url or base_url,
                        api_key_env=args.api_key_env or key_name,
                    )
                },
                models={args.profile: AgentModel(provider=args.provider, model=args.model)},
            )
            config.providers[args.provider].require_exportable_credentials()
            create_agent_providers(path, config)
            if args.as_json:
                print(json.dumps({"status": "configured_not_connected", "config": str(path)}))
            else:
                print(f"Configured {args.provider}/{args.model}: {path}")
            return 0
        elif args.provider_command == "path":
            report = {"config": str(path)}
        else:
            config = load_agent_providers(path)
            if args.provider_command == "request":
                selected = resolve_agent_connection(
                    AgentConnection.select(config, args.model), os.environ
                )
                prompt = _prompt(args, selected.provider.max_request_bytes)
                reply = AgentProviderClient().complete(selected, [AgentMessage("user", prompt)])
                if args.as_json:
                    report = asdict(reply)
                    report["usage"] = (
                        reply.usage.model_dump(mode="json") if reply.usage is not None else None
                    )
                    print(json.dumps({"status": "model_reply", **report}, ensure_ascii=False))
                else:
                    print(reply.text)
                return 0
            report = _provider_config_report(config, path)
    except (FleetDomainError, OSError, ValueError) as exc:
        _print_provider_refusal(args, exc, native=False)
        return 2
    if args.as_json:
        print(json.dumps(report, indent=2))
    elif args.provider_command == "path":
        print(path)
    else:
        print(f"Provider configuration: {path}")
        print("Configuration is valid. No provider connection or installation check performed.")
        if config.default_native_profile is not None:
            print(f"Default native profile: {config.default_native_profile}")
        for name, provider in config.providers.items():
            print(f"  {name}: {provider.api} at {provider.base_url}")
        for name, model in config.models.items():
            suffix = " (default)" if name == config.default_model else ""
            print(f"  model {name}: {model.provider} / {model.model}{suffix}")
    return 0


def _prompt(args: argparse.Namespace, limit: int) -> str:
    try:
        data: bytes
        if args.prompt is not None:
            data = args.prompt.encode("utf-8")
        elif str(args.prompt_file) == "-":
            data = sys.stdin.buffer.read(limit + 1)
        else:
            with args.prompt_file.open("rb") as stream:
                data = stream.read(limit + 1)
        if not data or len(data) > limit:
            raise AgentProviderError(
                "Prompt must be non-empty and fit the configured request byte limit"
            )
        return data.decode("utf-8", errors="strict")
    except (OSError, UnicodeError) as exc:
        raise AgentProviderError("Cannot read the explicit prompt as bounded UTF-8 text") from exc
