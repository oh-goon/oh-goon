"""Replay eligibility cannot broaden the original Agent disclosure or credential scope."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.local_access_protocol import LOCAL_ACCESS_ENV
from oh_goon.core.models.agent_providers import AgentConnection, AgentModel, AgentProvider
from oh_goon.services.fleet_plan_provider_failover import (
    require_failover_credentials,
    validate_failover_handoffs,
)
from tests.factories.agent_review import agent_review_case


def _route(name: str) -> AgentConnection:
    return AgentConnection(
        profile=f"{name}-review",
        provider_name=name,
        provider=AgentProvider(
            api="openai-chat-completions",
            base_url=f"https://{name}.example/v1",
            api_key_env=f"{name}_KEY",
        ),
        selection=AgentModel(provider=name, model=f"{name}/review", max_output_tokens=8192),
    )


@pytest.mark.parametrize("alternate", [None, "sensitive-primary", "sensitive-alternate"])
def test_preflight_requires_available_separate_credentials_without_retaining_values(
    monkeypatch: pytest.MonkeyPatch, alternate: str | None
) -> None:
    routes = (_route("first"), _route("second"))
    monkeypatch.setenv("first_KEY", "sensitive-primary")
    if alternate is None:
        monkeypatch.delenv("second_KEY", raising=False)
    else:
        monkeypatch.setenv("second_KEY", alternate)
    if alternate == "sensitive-alternate":
        require_failover_credentials(routes)
        with pytest.raises(FleetPlanInvalid, match="prior campaign context"):
            require_failover_credentials(
                routes, context=r'{"regression_feedback":{"message":"sensitive\u002dprimary"}}'
            )
    else:
        with pytest.raises(FleetPlanInvalid) as refused:
            require_failover_credentials(routes)
        assert "sensitive-" not in str(refused.value) and "second_KEY" not in str(refused.value)
    assert "sensitive-" not in repr(routes)


@pytest.mark.parametrize("reserved", ["OH_GOON_DB", LOCAL_ACCESS_ENV])
def test_reserved_alternate_stops_before_resolving_any_route_credentials(
    monkeypatch: pytest.MonkeyPatch, reserved: str
) -> None:
    alternate = _route("second")
    provider = alternate.provider.model_copy(update={"api_key_env": reserved})
    routes = (_route("first"), alternate.model_copy(update={"provider": provider}))
    resolver = Mock(side_effect=AssertionError("Credential access before full preflight"))
    monkeypatch.setattr(
        "oh_goon.services.fleet_plan_provider_failover.resolve_agent_connection", resolver
    )
    with pytest.raises(FleetPlanInvalid) as refused:
        require_failover_credentials(routes)
    assert reserved not in str(refused.value)
    resolver.assert_not_called()


def test_last_occurrence_can_refuse_a_campaign_before_any_agent_work(tmp_path: Path) -> None:
    resolver, plan, _, options = agent_review_case(tmp_path)
    _, handoffs, _ = resolver.resolve_frozen_agents(plan, **options)
    alternate = _route("second")
    validate_failover_handoffs(handoffs, (alternate,))
    last = next(reversed(handoffs))
    frozen = handoffs[last]
    for changed in (
        replace(frozen, harness="native"),
        *(
            replace(frozen, requested_effects=frozen.requested_effects.model_copy(update=update))
            for update in (
                {"recipients": ("test",)},
                {"model": "review"},
                {"repository_access": "write"},
            )
        ),
    ):
        with pytest.raises(FleetPlanInvalid):
            validate_failover_handoffs({**handoffs, last: changed}, (alternate,))
    with pytest.raises(FleetPlanInvalid):
        validate_failover_handoffs({}, (alternate,))
