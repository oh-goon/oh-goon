"""Explicit model connections, independent of provider servers and Agent execution."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, JsonValue, SecretStr, field_validator, model_validator

from oh_goon.core.control_plane_environment import is_control_plane_environment_name
from oh_goon.core.errors import InvalidRequest, PiSessionRefusalCode
from oh_goon.core.models.base import ImmutableModel
from oh_goon.core.models.fleet_plan_isolation import CicdResourcePolicy
from oh_goon.core.models.model_usage import ModelUsageReport

ProviderApi = Literal["ollama", "openai-chat-completions", "openai-responses", "anthropic-messages"]
NativeAgentName = Literal["opencode", "pi", "codex"]
NATIVE_AGENT_PREFERENCE: tuple[NativeAgentName, ...] = ("opencode", "pi", "codex")
DEFAULT_NATIVE_AGENT = NATIVE_AGENT_PREFERENCE[0]
DEFAULT_NATIVE_AGENT_PROFILE = "isolated-managed"
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_OWNED_HEADERS = {
    "host",
    "content-length",
    "content-type",
    "transfer-encoding",
    "connection",
    "accept-encoding",
    "proxy-authorization",
}
_SECRET_HEADERS = {"authorization", "proxy-authorization", "x-api-key", "cookie"}
_OWNED_PARAMETERS = {
    "model",
    "messages",
    "input",
    "stream",
    "max_tokens",
    "max_completion_tokens",
    "max_output_tokens",
}


class AgentProviderError(InvalidRequest):
    """Safe provider/configuration refusal; messages never contain credential values."""

    code = "AGENT_PROVIDER_ERROR"

    def __init__(self, message: str, *, usage: ModelUsageReport | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class PiSessionSelectionError(AgentProviderError):
    """A fixed diagnostic that does not expose the caller's selection text."""

    code = "PI_SESSION_SELECTION_INVALID"


class PiSessionUnavailable(PiSessionSelectionError):
    """The selected persistent mode lacks the required session authority."""

    code = PiSessionRefusalCode.UNAVAILABLE


class PiSessionHostPreflightUnavailable(PiSessionUnavailable):
    """The selected persistent Pi host could not establish native isolation."""

    def __init__(self) -> None:
        super().__init__(
            "Persistent Pi requires Linux Bubblewrap mount and namespace preflight. "
            "Use the matching runtime with native user namespaces, descriptor execution "
            "and private filesystem custody before retrying."
        )


class NoPersistentPiSession(PiSessionUnavailable):
    code = PiSessionRefusalCode.NO_PERSISTENT_SESSION


class PiSessionIdentityMismatch(PiSessionUnavailable):
    code = PiSessionRefusalCode.IDENTITY_MISMATCH


class PiSessionCleanupUnverified(PiSessionUnavailable):
    code = PiSessionRefusalCode.CLEANUP_UNVERIFIED


class PiNativeConfigurationMismatch(PiSessionUnavailable):
    code = PiSessionRefusalCode.NATIVE_CONFIGURATION_MISMATCH


class PiSessionHistoryUnqualified(PiSessionUnavailable):
    code = PiSessionRefusalCode.HISTORY_UNQUALIFIED


class PiSessionSettlementUncertain(PiSessionUnavailable):
    code = PiSessionRefusalCode.SETTLEMENT_UNCERTAIN


class PiSessionIntent(ImmutableModel):
    """One Pi mode and, for continuation, an exact original Fleet Run reference."""

    mode: Literal["ephemeral", "new", "continue"]
    prior_run_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$",
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def require_exact_reference(self) -> PiSessionIntent:
        if (self.mode == "continue") != (self.prior_run_id is not None):
            raise ValueError("A prior Fleet Run ID is required for continuation only")
        return self

    @property
    def persistent(self) -> bool:
        return self.mode != "ephemeral"

    @classmethod
    def from_selector(cls, selector: str) -> PiSessionIntent:
        if selector == "ephemeral":
            return cls(mode="ephemeral")
        if selector == "new":
            return cls(mode="new")
        if selector.startswith("run:"):
            try:
                return cls(mode="continue", prior_run_id=selector.removeprefix("run:"))
            except ValueError:
                pass
        raise PiSessionSelectionError("Select a Pi session with ephemeral, new, or run:<RUN_ID>")


def require_pi_session_execution(
    session: PiSessionIntent | None,
    *,
    agent: str,
    interactive: bool = False,
    handoff: bool = False,
    profile: NativeAgentProfile | None = None,
    definition: NativeAgentDefinition | None = None,
) -> None:
    """Refuse unsupported choices before resolving or launching a native workload."""
    if session is None:
        return
    if agent != "pi":
        raise PiSessionSelectionError("Pi session selection requires the Pi harness")
    if session.mode == "continue" and handoff:
        raise PiSessionSelectionError("Pi continuation cannot be combined with --handoff-from")
    if interactive:
        raise PiSessionSelectionError("Explicit Pi session selection requires headless execution")
    if session.mode == "new" and handoff:
        raise PiSessionSelectionError(
            "New persistent Pi sessions require a fresh task without a handoff"
        )
    if (
        session.persistent
        and profile is not None
        and (
            profile.backend != "bubblewrap"
            or profile.allowed_agents != ("pi",)
            or profile.sandbox_owner != "harness"
            or profile.inference_profile is None
            or not profile.pi_rpc
            or any(value is not None for value in profile.resources.model_dump().values())
            or definition is None
            or definition.configuration_directory is not None
            or bool(definition.arguments)
        )
    ):
        raise PiNativeConfigurationMismatch(
            "Persistent Pi sessions require a dedicated managed Pi RPC Bubblewrap profile "
            "with its default native configuration and no separate Step resource scope"
        )


class AgentResponseTruncated(AgentProviderError):
    """The selected provider explicitly reported its output-token limit."""

    code = "AGENT_RESPONSE_TRUNCATED"


PROVIDER_HISTORY_AUTHORIZATION_MESSAGE = (
    "Provider-held history requires explicit selected-model allow_provider_history=true. "
    "Request data cannot change this policy; authorization includes the selected provider scope."
)


class ProviderHistoryAuthorizationRequired(ValueError):
    """A fixed policy refusal, never a provider handle or credential diagnostic."""

    def __init__(self) -> None:
        super().__init__(PROVIDER_HISTORY_AUTHORIZATION_MESSAGE)


def validate_provider_history_policy(
    request: Mapping[str, object], *, allow_provider_history: bool
) -> None:
    """Known provider-held history needs explicit selected execution policy.

    Opaque references do not identify their owning Run. Default denial therefore
    covers same-Run and foreign references alike, without a local history store.
    Inline text and null/omitted reset fields do not select provider-held history.
    Native input items with provider IDs also require permission, even when the
    caller supplies content; this boundary does not infer their storage meaning.
    """
    if "allow_provider_history" in request:
        raise ProviderHistoryAuthorizationRequired()
    items = request.get("input")
    stored_item = isinstance(items, list) and any(
        isinstance(item, Mapping)
        and (item.get("type") == "item_reference" or item.get("id") is not None)
        for item in items
    )
    if allow_provider_history is not True and (
        stored_item
        or any(request.get(name) is not None for name in ("previous_response_id", "conversation"))
    ):
        raise ProviderHistoryAuthorizationRequired()


def _http_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("endpoint must be an HTTP(S) URL with a valid port") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(ch.isspace() or ord(ch) < 32 for ch in value)
        or "\\" in value
        or port == 0
    ):
        raise ValueError("endpoint must be an HTTP(S) URL without credentials, query or fragment")
    return value.rstrip("/")


MAX_PROVIDER_HEADER_VALUE_BYTES = 8192


def _header_value(value: str) -> str:
    if (
        not value
        or len(value) > MAX_PROVIDER_HEADER_VALUE_BYTES
        or any(ord(ch) < 32 or ord(ch) > 126 for ch in value)
    ):
        raise ValueError("header values must be bounded printable ASCII")
    return value


class AgentProvider(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    api: ProviderApi
    base_url: str = Field(min_length=1, max_length=2048)
    api_key_env: str | None = None
    api_key_file: str | None = Field(
        default=None, min_length=1, max_length=4096, exclude_if=lambda value: value is None
    )
    headers: dict[str, str] = Field(default_factory=dict, max_length=32, repr=False)
    headers_from_env: dict[str, str] = Field(default_factory=dict, max_length=32)
    timeout_seconds: float = Field(default=60.0, gt=0, le=600, allow_inf_nan=False)
    max_request_bytes: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    max_response_bytes: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    proxy_url: str | None = None
    ca_file: str | None = Field(default=None, min_length=1, max_length=2048)

    def require_exportable_credentials(self) -> None:
        """Check the selected references before reading any credential values."""
        for name in (self.api_key_env, *self.headers_from_env.values()):
            if name is not None and is_control_plane_environment_name(name):
                raise AgentProviderError(
                    "Provider credentials cannot use process-local control-plane variables"
                )

    @field_validator("base_url", "proxy_url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        return _http_url(value) if value is not None else None

    @field_validator("api_key_env")
    @classmethod
    def validate_key_reference(cls, value: str | None) -> str | None:
        if value is not None and _ENV_NAME.fullmatch(value) is None:
            raise ValueError("api_key_env must name an environment variable")
        return value

    @field_validator("api_key_file")
    @classmethod
    def validate_key_path(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("api_key_file must name a nonblank path without NUL")
        return value

    @model_validator(mode="after")
    def validate_headers(self) -> AgentProvider:
        if self.api_key_env is not None and self.api_key_file is not None:
            raise ValueError("select api_key_env or api_key_file, not both")
        seen = set()
        auth_header = "x-api-key" if self.api == "anthropic-messages" else "authorization"
        if self.api_key_env is not None or self.api_key_file is not None:
            seen.add(auth_header)
        for headers, from_env in ((self.headers, False), (self.headers_from_env, True)):
            for name, value in headers.items():
                lower = name.lower()
                if _HEADER_NAME.fullmatch(name) is None or lower in _OWNED_HEADERS or lower in seen:
                    raise ValueError(
                        "header names must be unique and leave HTTP envelope fields to the client"
                    )
                if from_env:
                    if _ENV_NAME.fullmatch(value) is None:
                        raise ValueError(
                            "headers_from_env must reference environment variable names"
                        )
                else:
                    if lower in _SECRET_HEADERS:
                        raise ValueError(
                            "credential headers require api_key_env or headers_from_env"
                        )
                    _header_value(value)
                seen.add(lower)
        return self


class AgentModel(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    provider: str
    model: str = Field(min_length=1, max_length=240)
    max_output_tokens: int = Field(default=1024, ge=1, le=1_048_576)
    chat_token_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    # Canonical absence is no grant and preserves recorded Plan identities; true is identity-bound.
    allow_provider_history: bool = Field(
        default=False,
        exclude_if=lambda value: value is False,
        description=(
            "Authorize provider-held history and context IDs within the selected credential "
            "scope; this does not establish per-Run ownership or isolation."
        ),
    )
    parameters: dict[str, JsonValue] = Field(default_factory=dict, max_length=32, repr=False)

    def require_history_authorization(self) -> None:
        """Validate current execution policy without changing passive receipt decoding."""
        try:
            validate_provider_history_policy(
                self.parameters, allow_provider_history=self.allow_provider_history
            )
        except ProviderHistoryAuthorizationRequired:
            raise AgentProviderError(PROVIDER_HISTORY_AUTHORIZATION_MESSAGE) from None

    @field_validator("model")
    @classmethod
    def validate_model_id(cls, value: str) -> str:
        if value != value.strip() or any(ord(ch) < 32 for ch in value):
            raise ValueError("model must be a non-empty printable provider model ID")
        return value

    @field_validator("parameters")
    @classmethod
    def validate_parameters(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if _OWNED_PARAMETERS.intersection(value):
            raise ValueError(
                "native parameters cannot replace model, messages, input, stream or token limits"
            )
        try:
            encoded = json.dumps(value, allow_nan=False).encode()
        except ValueError as exc:
            raise ValueError("native parameters must contain finite JSON values") from exc
        if len(encoded) > 65_536:
            raise ValueError("native parameters exceed 65536 bytes")
        return value


@dataclass(frozen=True, slots=True)
class ResolvedAgentModel:
    """Selected connection snapshot; consumers never reread config or environment."""

    profile: str
    provider_name: str
    provider: AgentProvider
    model: str
    max_output_tokens: int
    chat_token_parameter: str
    parameters_json: bytes = field(repr=False)
    headers: tuple[tuple[str, SecretStr], ...] = field(repr=False)
    allow_provider_history: bool = False


class NativeAgentDefinition(ImmutableModel):
    """Caller-selected native program and public resources, never model settings.

    A configuration directory is an explicit public native configuration input.
    Native code owns its contents; Oh-Goon neither discovers nor copies them.
    """

    executable: str | None = Field(default=None, min_length=1, max_length=4096)
    runtime_roots: tuple[str, ...] = Field(default=(), max_length=32)
    configuration_directory: str | None = Field(default=None, min_length=1, max_length=4096)
    arguments: tuple[str, ...] = Field(default=(), max_length=64)

    @field_validator("executable", "configuration_directory")
    @classmethod
    def native_path(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("native paths must be nonblank without NUL")
        return value

    @field_validator("runtime_roots")
    @classmethod
    def native_roots(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value) or any(
            not root.strip() or "\x00" in root or len(root) > 4096 for root in value
        ):
            raise ValueError("native runtime roots must be distinct bounded paths")
        return value

    @field_validator("arguments")
    @classmethod
    def native_arguments(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any("\x00" in argument or len(argument) > 4096 for argument in value):
            raise ValueError("native arguments must be bounded without NUL")
        return value


class CodexLoginConnection(ImmutableModel):
    """Explicit native authentication location; only Codex reads its contents."""

    home: str = Field(min_length=1, max_length=4096)
    model: str = Field(min_length=1, max_length=256)
    reasoning_effort: str = Field(min_length=1, max_length=256)

    @field_validator("home", "model", "reasoning_effort")
    @classmethod
    def bounded_native_value(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("native connection values must be nonblank without NUL")
        return value


class CodexServiceConnection(ImmutableModel):
    """Explicit native-owned directory scope and public service model settings.

    Oh-Goon verifies directory separation without reading its files. Native Codex
    alone owns authentication and personal configuration within that directory;
    the original Step owns service startup and its explicit socket.
    """

    home: str = Field(min_length=1, max_length=4096)
    model: str = Field(min_length=1, max_length=256)
    reasoning_effort: str = Field(min_length=1, max_length=256)

    @field_validator("home", "model", "reasoning_effort")
    @classmethod
    def bounded_native_value(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("native connection values must be nonblank without NUL")
        return value


# Provider identity is required for disclosure. Catalog membership, prices
# and credentials are owned by the selected native program.
NATIVE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._:+/-]{0,190}")


class NativeCLIState(ImmutableModel):
    """Native file references frozen at resolution. No account data is serialized."""

    configuration: tuple[tuple[str, int, int, int, int], ...] = Field(default=(), max_length=3)
    # Credential files referenced by `{file:...}` in a configuration file.
    # Each entry is (host_path, sandbox_target, dev, ino, size, mtime_ns);
    # the harness opens them itself, Oh-Goon only binds their identity.
    credentials: tuple[tuple[str, str, int, int, int, int], ...] = Field(
        default=(), max_length=8, exclude_if=lambda value: not value
    )
    account_identity: tuple[int, int, int, int] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    account: str | None = Field(default=None, max_length=4096)
    node_runtime: tuple[str, str] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class NativeAgentProfile(ImmutableModel):
    """Existing backend and resource policy selected for one native workload."""

    backend: Literal["local", "bubblewrap"] = "local"
    sandbox_owner: Literal["harness", "execution_backend"] = Field(
        default="harness", exclude_if=lambda value: value == "harness"
    )
    allowed_agents: tuple[NativeAgentName, ...] = NATIVE_AGENT_PREFERENCE
    workspace_roots: tuple[str, ...] = Field(default=(), max_length=32)
    timeout_seconds: float = Field(default=7200.0, gt=0, le=21600, allow_inf_nan=False, strict=True)
    resources: CicdResourcePolicy = Field(default_factory=CicdResourcePolicy)
    inference_profile: str | None = None
    native_model: str | None = Field(
        default=None,
        pattern=rf"^(default|{NATIVE_MODEL.pattern})$",
        exclude_if=lambda value: value is None,
    )
    pi_rpc: bool = Field(default=False, exclude_if=lambda value: value is False)
    codex_login: CodexLoginConnection | None = None
    codex_service: CodexServiceConnection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def native_model_selection(self) -> Literal["harness_default", "explicit"] | None:
        if self.native_model is None:
            return None
        return "harness_default" if self.native_model == "default" else "explicit"

    @property
    def connection_mode(self) -> str:
        if self.native_model is not None:
            return "native"
        if self.codex_service is not None:
            return "codex-service"
        if self.codex_login is not None:
            return "codex-login"
        return "managed" if self.inference_profile else "unconfigured"

    @model_validator(mode="after")
    def native_login_boundary(self) -> NativeAgentProfile:
        if self.native_model is not None and (
            self.backend != "bubblewrap"
            or self.sandbox_owner != "harness"
            or self.allowed_agents not in {("opencode",), ("pi",)}
            or self.inference_profile is not None
            or self.codex_login is not None
            or self.codex_service is not None
            or self.pi_rpc
        ):
            raise ValueError(
                "Native catalog execution requires its own protected profile without a managed connection"
            )
        if self.pi_rpc and (
            self.backend != "bubblewrap"
            or self.allowed_agents != ("pi",)
            or self.inference_profile is None
            or self.sandbox_owner != "harness"
            or self.codex_login is not None
            or self.codex_service is not None
        ):
            raise ValueError("Pi RPC requires a Pi-only Bubblewrap profile with broker inference")
        if self.sandbox_owner == "execution_backend" and self.backend != "bubblewrap":
            raise ValueError("Execution backend sandbox ownership requires Bubblewrap")
        if self.codex_service is not None:
            if self.codex_login is not None or self.inference_profile is not None:
                raise ValueError("Codex service cannot use login-home or broker inference")
            if self.backend != "local" or self.sandbox_owner != "harness":
                raise ValueError("Codex service requires its native-owned tool sandbox")
        if self.codex_login is not None:
            if self.inference_profile is not None:
                raise ValueError("Codex login cannot use broker inference")
            if self.backend != "local" or self.sandbox_owner != "harness":
                raise ValueError(
                    "Protected native sign-in requires a qualified service connection; "
                    "authentication and configuration files cannot be mounted into agent tools"
                )
        return self

    @field_validator("allowed_agents")
    @classmethod
    def unique_agents(cls, value: tuple[NativeAgentName, ...]) -> tuple[NativeAgentName, ...]:
        if len(set(value)) != len(value):
            raise ValueError("allowed native agents must be unique")
        return value

    @field_validator("workspace_roots")
    @classmethod
    def workspace_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value) or any(
            not root.strip() or "\x00" in root or len(root) > 4096 for root in value
        ):
            raise ValueError("native workspace roots must be distinct bounded paths")
        return value

    @field_validator("inference_profile")
    @classmethod
    def native_inference_profile(cls, value: str | None) -> str | None:
        if value is not None and _NAME.fullmatch(value) is None:
            raise ValueError("native inference must name a model profile")
        return value


class AgentProvidersConfig(ImmutableModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, serialize_by_alias=True)

    schema_uri: str | None = Field(default=None, alias="$schema", max_length=2048)
    version: int = Field(default=1, ge=1, le=1)
    default_model: str | None = None
    default_native_profile: str | None = Field(default=None, exclude_if=lambda value: value is None)
    providers: dict[str, AgentProvider] = Field(default_factory=dict, max_length=64)
    models: dict[str, AgentModel] = Field(default_factory=dict, max_length=256)
    native_agents: dict[NativeAgentName, NativeAgentDefinition] = Field(
        default_factory=dict, max_length=3, exclude_if=lambda value: not value
    )
    native_profiles: dict[str, NativeAgentProfile] = Field(
        default_factory=dict, max_length=64, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def validate_references(self) -> AgentProvidersConfig:
        if any(
            _NAME.fullmatch(name) is None
            for name in (*self.providers, *self.models, *self.native_profiles)
        ):
            raise ValueError(
                "provider and model profile names must use letters, numbers, underscores or hyphens"
            )
        if any(model.provider not in self.providers for model in self.models.values()):
            raise ValueError("every model profile must reference a declared provider")
        if self.default_model is not None and self.default_model not in self.models:
            raise ValueError("default_model must reference a declared model profile")
        if (
            self.default_native_profile is not None
            and self.default_native_profile not in self.native_profiles
        ):
            raise ValueError("default_native_profile must reference a declared native profile")
        if any(
            profile.inference_profile is not None and profile.inference_profile not in self.models
            for profile in self.native_profiles.values()
        ):
            raise ValueError("native inference must reference a declared model profile")
        return self

    def selected_snapshot(self, name: str) -> tuple[AgentModel, AgentProvider]:
        """Check the same nested mappings that will supply the selected request."""
        model = self.models[name].model_copy(deep=True)
        model.require_history_authorization()
        provider = self.providers[model.provider].model_copy(deep=True)
        provider.require_exportable_credentials()
        return model, provider

    def resolve(
        self,
        profile: str | None,
        *,
        environment: Mapping[str, str],
        file_api_key: SecretStr | None = None,
    ) -> ResolvedAgentModel:
        selected = profile if profile is not None else self.default_model
        if selected is None or selected not in self.models:
            raise AgentProviderError(
                "Select a configured model profile with --model or default_model"
            )
        model, provider = self.selected_snapshot(selected)
        headers = dict(provider.headers)

        def credential(name: str) -> str:
            value = environment.get(name)
            if not value:
                raise AgentProviderError(f"Selected provider requires environment variable {name}")
            try:
                return _header_value(value)
            except ValueError as exc:
                raise AgentProviderError(
                    "Selected provider credential is not a valid HTTP header value"
                ) from exc

        for name, variable in provider.headers_from_env.items():
            headers[name] = credential(variable)
        if provider.api_key_env is not None or provider.api_key_file is not None:
            if provider.api_key_file is not None:
                if file_api_key is None:
                    raise AgentProviderError("Selected provider requires resolved API key file")
                try:
                    key = _header_value(file_api_key.get_secret_value())
                    if not key.strip():
                        raise ValueError("blank API key")
                except ValueError:
                    raise AgentProviderError("Selected provider API key file is invalid") from None
            else:
                assert provider.api_key_env is not None
                key = credential(provider.api_key_env)
            if provider.api == "anthropic-messages":
                headers["x-api-key"] = key
            else:
                headers["Authorization"] = f"Bearer {key}"
        return ResolvedAgentModel(
            profile=selected,
            provider_name=model.provider,
            provider=provider,
            model=model.model,
            max_output_tokens=model.max_output_tokens,
            chat_token_parameter=model.chat_token_parameter,
            parameters_json=json.dumps(model.parameters, allow_nan=False).encode(),
            headers=tuple((name, SecretStr(value)) for name, value in headers.items()),
            allow_provider_history=model.allow_provider_history,
        )


@dataclass(frozen=True, slots=True)
class AgentMessage:
    role: Literal["system", "user", "assistant"]
    content: str = field(repr=False)


class AgentConnection(ImmutableModel):
    """Frozen public connection facts. Credential values remain process authority."""

    profile: str
    provider_name: str
    provider: AgentProvider
    selection: AgentModel

    def has_same_history_recipient(self, previous: AgentConnection) -> bool:
        """Compare frozen disclosure policy before the worker proves its actual credentials."""
        transport_limits = {"timeout_seconds", "max_request_bytes", "max_response_bytes"}
        request_limits = {"max_output_tokens", "chat_token_parameter"}
        return (
            self.provider_name == previous.provider_name
            and self.provider.model_dump(exclude=transport_limits)
            == previous.provider.model_dump(exclude=transport_limits)
            and self.selection.model_dump(exclude=request_limits)
            == previous.selection.model_dump(exclude=request_limits)
        )

    @classmethod
    def select(cls, config: AgentProvidersConfig, profile: str | None = None) -> AgentConnection:
        name = profile if profile is not None else config.default_model
        if name is None or name not in config.models:
            raise AgentProviderError("Select an agent model profile or configure default_model")
        model, provider = config.selected_snapshot(name)
        return cls(
            profile=name,
            provider_name=model.provider,
            provider=provider,
            selection=model,
        )

    def resolve(
        self, environment: Mapping[str, str], *, file_api_key: SecretStr | None = None
    ) -> ResolvedAgentModel:
        return AgentProvidersConfig(
            default_model=self.profile,
            providers={self.provider_name: self.provider},
            models={self.profile: self.selection},
        ).resolve(self.profile, environment=environment, file_api_key=file_api_key)


class PiRuntimeIdentity(ImmutableModel):
    """Public package metadata and content of the selected managed RPC bundle."""

    entrypoint: Literal["cli.js", "cli-runtime.js"]
    version: str = Field(max_length=80, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
    bundle_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ResolvedNativeAgent:
    """Resolved host facts transported unchanged to the existing execution owner."""

    agent: NativeAgentName
    profile_name: str
    definition: NativeAgentDefinition
    profile: NativeAgentProfile
    executable_sha256: str
    connection: AgentConnection | None = None
    interactive: bool = False
    backend_configuration_id: str | None = None
    session: Annotated[PiSessionIntent | None, Field(exclude_if=lambda value: value is None)] = None

    cli_state: Annotated[NativeCLIState | None, Field(exclude_if=lambda value: value is None)] = (
        None
    )
    # Digest of the providers catalog file this selection was resolved
    # from, or None when resolved from an in-memory/empty catalog.
    # Provenance only: it records which host catalog produced the frozen
    # selection so a later re-resolution from a changed catalog is visible.
    providers_catalog_sha256: Annotated[
        str | None, Field(exclude_if=lambda value: value is None)
    ] = None
    pi_runtime: Annotated[
        PiRuntimeIdentity | None, Field(exclude_if=lambda value: value is None)
    ] = None

    @property
    def uses_persistent_pi_session(self) -> bool:
        return self.session is not None and self.session.persistent

    @property
    def continues_pi_session(self) -> bool:
        return self.session is not None and self.session.mode == "continue"

    @property
    def native_account_access(
        self,
    ) -> Literal["none", "pi_native_auth_read_only", "opencode_native_auth_read_only"]:
        state = self.cli_state
        if state is None or not (state.account or state.credentials or state.configuration):
            return "none"
        return (
            "pi_native_auth_read_only" if self.agent == "pi" else "opencode_native_auth_read_only"
        )

    @property
    def disclosure_recipients(self) -> tuple[str, ...]:
        if self.profile.native_model is not None:
            return (self.profile.native_model.partition("/")[0],)
        if self.profile.codex_login is not None or self.profile.codex_service is not None:
            return ("codex",)
        return (self.connection.provider_name,) if self.connection is not None else ()


@dataclass(frozen=True, slots=True)
class AgentReply:
    profile: str
    provider: str
    model: str
    text: str = field(repr=False)
    finish_reason: str
    response_model: str | None = None
    usage: ModelUsageReport | None = None
