"""A provider route changes the declared recipient without expanding its policy."""

import pytest

from oh_goon.core.agent_provider_routes import validate_failover_connections
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import AgentConnection, AgentModel, AgentProvider


def _route(name: str, url: str) -> AgentConnection:
    return AgentConnection(
        profile=f"{name}-review",
        provider_name=name,
        provider=AgentProvider(api="openai-responses", base_url=url, api_key_env=f"{name}_KEY"),
        selection=AgentModel(provider=name, model=f"{name}/review"),
    )


def test_routes_are_independent_ordered_snapshots_with_distinct_endpoints() -> None:
    primary = _route("first", "https://one.example/v1")
    second = _route("second", "https://two.example/v1")
    last = _route("last", "https://three.example/v1")
    assert validate_failover_connections(primary, ()) == ()
    selected = validate_failover_connections(primary, (last, second))
    assert selected == (last, second)
    last.selection.parameters["tools"] = ["late-change"]
    assert not selected[0].selection.parameters


@pytest.mark.parametrize(
    "primary,alternate",
    [
        ("https://one.example/v1", "https://ONE.example:443/V1/"),
        ("https://one.example/v1", "https://one.example/legacy/../v1"),
        ("http://127.0.0.1:8080", "http://LOCALHOST:8080"),
        ("https://[::ffff:127.0.0.1]/v1", "https://remote.example/v1"),
        ("https://one.example/v1", "https://bad..example/v1"),
        ("https://one.example/v1", "http://two.example/v1"),
        ("https://one.example/v1", "http://127.0.0.1:9999/v1"),
        ("http://127.0.0.1:8080", "https://remote.example/v1"),
    ],
)
def test_no_endpoint_alias_or_transport_downgrade(primary: str, alternate: str) -> None:
    with pytest.raises(FleetPlanInvalid):
        validate_failover_connections(_route("first", primary), (_route("second", alternate),))


@pytest.mark.parametrize(
    "field,value",
    [
        ("api", "anthropic-messages"),
        ("timeout_seconds", 120),
        ("max_request_bytes", 2048),
        ("max_response_bytes", 2048),
        ("api_key_env", "first_KEY"),
        ("headers", {"X-Account": "PRIVATE_VALUE"}),
        ("headers_from_env", {"Authorization": "PRIVATE_VALUE"}),
        ("proxy_url", "https://proxy.example"),
        ("ca_file", "/private/ca"),
        ("api_key_file", "/private/key"),
        ("parameters", {"tools": [{"name": "unapproved"}]}),
        ("allow_provider_history", True),
        ("max_output_tokens", 4096),
        ("chat_token_parameter", "max_completion_tokens"),
        ("provider", "mismatched"),
    ],
)
def test_failover_preserves_request_policy_and_credential_separation(
    field: str, value: object
) -> None:
    primary = _route("first", "https://one.example/v1")
    alternate = _route("second", "https://two.example/v1")
    changes = {field: value}
    if field == "api_key_file":
        changes["api_key_env"] = None
    attribute = "provider" if field in AgentProvider.model_fields else "selection"
    modified = getattr(alternate, attribute).model_copy(update=changes)
    alternate = alternate.model_copy(update={attribute: modified})
    with pytest.raises(FleetPlanInvalid) as refused:
        validate_failover_connections(primary, (alternate,))
    assert "PRIVATE_VALUE" not in str(refused.value)


def test_each_transition_preserves_local_disclosure_even_after_a_switch() -> None:
    primary = _route("first", "https://one.example/v1")
    local = _route("second", "https://127.0.0.1:8443")
    last = _route("last", "https://three.example/v1")
    with pytest.raises(FleetPlanInvalid):
        validate_failover_connections(primary, (local, last))


@pytest.mark.parametrize(
    "alternates",
    [
        (),
        ("opencode/first-free",),
        ("opencode/paid",),
        ("other/different-free",),
        ("opencode/next-free", "opencode/next-free"),
        ("opencode/next-free#extra",),
        tuple(f"opencode/choice-{i}-free" for i in range(4)),
    ],
)
def test_review_approval_excludes_paid_other_recipient_repeated_or_unbounded_routes(
    alternates: tuple[str, ...],
) -> None:
    from oh_goon.core.agent_provider_routes import validate_native_review_models

    with pytest.raises(FleetPlanInvalid):
        validate_native_review_models(alternates, "opencode/first-free")
