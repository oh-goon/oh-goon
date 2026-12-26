"""Check alternate recipients against the original frozen Agent Step declarations."""

import os

from oh_goon.core.agent_review_plan import PROVIDER_HARNESSES
from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.core.models.agent_providers import AgentConnection, AgentProviderError
from oh_goon.core.models.agent_source import FrozenAgentStepHandoff
from oh_goon.integrations.agent_provider_client import (
    contains_provider_credential,
    resolve_agent_connection,
)
from oh_goon.integrations.fleet_plan_environment import require_exportable_host_environment_name
from oh_goon.services.fleet_plan_step_resolution import resolve_delivered_agent_step


def require_failover_credentials(
    routes: tuple[AgentConnection, ...], *, context: str | None = None
) -> None:
    """Preflight validated routes without persisting keys or contacting providers."""
    try:
        # A later recipient can invalidate the whole selection. Check every
        # reference against the Step export policy before loading the first key.
        for route in routes:
            if route.provider.api_key_env is not None:
                require_exportable_host_environment_name(route.provider.api_key_env)
        headers = [
            header
            for connection in routes
            for header in resolve_agent_connection(connection, os.environ).headers
        ]
    except (AgentProviderError, FleetPlanInvalid):
        raise FleetPlanInvalid("A failover provider credential is unavailable") from None
    if len({value for _, value in headers}) != len(headers):
        raise FleetPlanInvalid("Failover providers must use separate credentials")
    if context is not None and any(
        contains_provider_credential(context, {name: value.get_secret_value()})
        for name, value in headers
    ):
        raise FleetPlanInvalid("Cannot safely forward prior campaign context")


def validate_failover_handoffs(
    handoffs: dict[str, FrozenAgentStepHandoff], alternatives: tuple[AgentConnection, ...]
) -> None:
    """Fail before any disclosure if even one occurrence pins a different recipient."""
    if not alternatives:
        return
    if not handoffs:
        raise FleetPlanInvalid("Failover requires a complete direct provider campaign")
    for handoff in handoffs.values():
        if (
            handoff.harness not in PROVIDER_HARNESSES.values()
            or handoff.requested_effects.recipients != ("configured_model",)
            or handoff.requested_effects.model is not None
        ):
            raise FleetPlanInvalid(
                "Failover requires direct provider phases with configured_model disclosure"
            )
        for selected in alternatives:
            resolve_delivered_agent_step(handoff, connection=selected)
