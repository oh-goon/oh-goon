"""One reviewed request to the existing campaign Journal, without application startup."""

from __future__ import annotations

import argparse
import sqlite3

from oh_goon.cli_result import CliUsageRejected
from oh_goon.cli_runtime_state import existing_run_database_path
from oh_goon.core.errors import FleetDomainError
from oh_goon.core.models.agent_campaign_control import AgentCampaignControlRequest
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal


def run_campaign_control(args: argparse.Namespace) -> int:
    try:
        # Argparse normally takes the last repeated value. Require one reviewed cut.
        (revision,) = args.expected_revision
        (token,) = args.authority_token
        (request_id,) = args.request_id
        request = AgentCampaignControlRequest(
            action=args.action,
            expected_revision=revision,
            authority_token=token,
            request_id=request_id,
        )
    except ValueError:
        raise CliUsageRejected(
            "CAMPAIGN_CONTROL_INVALID",
            "Select one revision and token from runs campaign ID --json and one request ID.",
        ) from None
    try:
        database = LocalDatabase.open_existing_for_control(existing_run_database_path())
        receipt = Journal(database).control_agent_campaign(args.campaign_id, request)
    except (FleetDomainError, OSError, sqlite3.Error, ValueError) as exc:
        raise CliUsageRejected(
            exc.code if isinstance(exc, FleetDomainError) else "CAMPAIGN_CONTROL_UNAVAILABLE",
            "Check the selected local state and inspect runs campaign ID --json for the "
            "current revision, allowed actions and existing request receipts before retrying.",
        ) from None
    if args.as_json:
        print(receipt.model_dump_json())
    else:
        print(
            f"Recorded {receipt.action} for campaign {receipt.campaign_id} at revision "
            f"{receipt.revision} (request {receipt.request_id})."
        )
        print(
            f"Inspect progress and cleanup with oh-goon runs campaign {receipt.campaign_id} --json"
        )
    return 0
