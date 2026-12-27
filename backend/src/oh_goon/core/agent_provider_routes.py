"""Compatibility of an explicitly ordered set of direct provider recipients."""

from __future__ import annotations

import re
from dataclasses import replace
from ipaddress import IPv6Address, ip_address
from posixpath import normpath
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

from pydantic import TypeAdapter

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import (
    AgentConnection,
    AgentProvidersConfig,
    ResolvedNativeAgent,
)
from oh_goon.core.product_identity import stable_id

MAX_FAILOVER_CONNECTIONS = 3


def _snapshot(value: AgentConnection | None) -> AgentConnection:
    if type(value) is not AgentConnection:
        raise FleetPlanInvalid("Failover requires explicitly selected direct provider profiles")
    try:
        route = AgentConnection.model_validate(value.model_dump(warnings="error"), strict=True)
        # Reuse the catalog's name and provider-reference checks for typed
        # callers too. This validates supplied values without loading a catalog.
        AgentProvidersConfig(
            providers={route.provider_name: route.provider},
            models={route.profile: route.selection},
        )
    except (ValueError, TypeError, RecursionError):
        raise FleetPlanInvalid("Invalid provider or model profile in failover selection") from None
    provider, model = route.provider, route.selection
    if (
        model.allow_provider_history
        or model.parameters
        or provider.headers
        or provider.headers_from_env
        or provider.proxy_url
        or provider.ca_file
        or provider.api_key_file
    ):
        raise FleetPlanInvalid(
            "Failover requires direct text profiles without history, extra parameters, "
            "custom headers, proxies or file-backed settings"
        )
    return route


class _Endpoint(NamedTuple):
    scheme: str
    host: str
    port: int
    path: str


def _endpoint(route: AgentConnection) -> _Endpoint:
    """Compare declared destinations without DNS discovery or endpoint probes."""
    parsed = urlsplit(route.provider.base_url)
    host = (parsed.hostname or "").removesuffix(".").casefold()
    if not host or host.endswith("."):
        raise FleetPlanInvalid("Failover requires a valid provider hostname")
    try:
        address = ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise FleetPlanInvalid("Failover requires a valid provider hostname") from None
    else:
        if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        host = "localhost" if address.is_loopback else address.compressed
    if parsed.scheme != "https" and host != "localhost":
        raise FleetPlanInvalid("Remote provider failover requires HTTPS")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = normpath("/" + unquote(parsed.path).lstrip("/")).casefold()
    return _Endpoint(parsed.scheme, host, port, path)


def validate_failover_connections(
    primary: AgentConnection | None,
    alternatives: tuple[AgentConnection, ...],
) -> tuple[AgentConnection, ...]:
    """Validate the primary even when checking it alone at initial admission."""
    if type(alternatives) is not tuple or len(alternatives) > MAX_FAILOVER_CONNECTIONS:
        raise FleetPlanInvalid("Select at most three ordered alternate providers")
    original = _snapshot(primary)
    selected = tuple(_snapshot(item) for item in alternatives)
    routes = (original, *selected)
    endpoints = tuple(_endpoint(item) for item in routes)
    if (
        len({item.profile.casefold() for item in routes}) != len(routes)
        or len({item.provider_name.casefold() for item in routes}) != len(routes)
        or len(set(endpoints)) != len(routes)
    ):
        raise FleetPlanInvalid("Failover requires distinct providers, profiles and endpoints")
    keys = [item.provider.api_key_env for item in routes if item.provider.api_key_env is not None]
    if len(set(keys)) != len(keys):
        raise FleetPlanInvalid("Each failover recipient requires a separate credential reference")
    for route, previous, endpoint in zip(selected, endpoints[:-1], endpoints[1:], strict=True):
        if (
            (previous.scheme == "https" and endpoint.scheme != "https")
            or (previous.host == "localhost" and endpoint.host != "localhost")
            or route.provider.api != original.provider.api
            or route.provider.timeout_seconds != original.provider.timeout_seconds
            or route.provider.max_request_bytes != original.provider.max_request_bytes
            or route.provider.max_response_bytes != original.provider.max_response_bytes
            or route.selection.max_output_tokens != original.selection.max_output_tokens
            or route.selection.chat_token_parameter != original.selection.chat_token_parameter
        ):
            raise FleetPlanInvalid(
                "Alternate providers must preserve disclosure policy, protocol and limits"
            )
    return selected


_FREE_ID = re.compile(r"opencode/[a-z0-9][a-z0-9.-]{0,100}-free")


def native_route_digest(selected: ResolvedNativeAgent) -> str:
    """Bind the entire resolved harness, including the account reference, without credentials."""
    if (
        selected.agent != "opencode"
        or selected.connection is not None
        or selected.profile.backend != "bubblewrap"
        or selected.interactive
        or selected.session is not None
        or not _FREE_ID.fullmatch(selected.profile.native_model or "")
    ):
        raise FleetPlanInvalid("Review failover requires an explicit native OpenCode free model")
    return stable_id(
        "native-route", TypeAdapter(ResolvedNativeAgent).dump_python(selected, mode="json")
    ).removeprefix("native-route-")


def validate_native_review_models(alternates: tuple[str, ...], primary: str | None = None) -> None:
    if type(alternates) is not tuple or not 1 <= len(alternates) <= MAX_FAILOVER_CONNECTIONS:
        raise FleetPlanInvalid("Select one to three ordered free review alternatives")
    if any(type(model) is not str or not _FREE_ID.fullmatch(model) for model in alternates):
        raise FleetPlanInvalid("Only exact opencode/<model>-free review alternatives are eligible")
    if len(set(alternates)) != len(alternates) or primary in alternates:
        raise FleetPlanInvalid(
            "Native review alternatives must be distinct from the original and each other"
        )


def native_review_routes(
    primary: ResolvedNativeAgent | None,
    alternates: tuple[str, ...],
) -> tuple[ResolvedNativeAgent, ...]:
    """Only operator-named models within the same native provider can be substituted."""
    if primary is None:
        raise FleetPlanInvalid("Native review alternatives require an explicit primary")
    native_route_digest(primary)
    validate_native_review_models(alternates, primary.profile.native_model)
    routes = [primary]
    for model in alternates:
        routes.append(
            replace(primary, profile=primary.profile.model_copy(update={"native_model": model}))
        )
    return tuple(routes)
