"""One reviewed request to the existing campaign Journal, without application startup."""

from __future__ import annotations

import argparse
import json
import sqlite3

from oh_goon.cli_result import CliUsageRejected
from oh_goon.cli_runtime_state import existing_run_database_path
from oh_goon.core.errors import FleetDomainError
from oh_goon.core.models.agent_campaign_control import AgentCampaignControlRequest
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal


def run_supervision_control(args: argparse.Namespace) -> int:
    """Local supervision only. Never boot an application or run its recovery on inspection."""
    try:
        path = existing_run_database_path()
        receipt = None
        if args.supervision_action == "status":
            change = Journal(LocalDatabase(path, read_only=True)).read_view().supervision_change()
        else:
            (revision,) = args.expected_revision
            (request_id,) = args.request_id
            if args.supervision_action == "disable":
                (reason,) = args.reason
            elif args.supervision_action == "enable" and args.confirm_reviewed:
                reason = "reapproved"
            else:
                raise ValueError("Missing supervision decision")
            journal = Journal(LocalDatabase.open_existing_for_control(path))
            receipt = journal.change_supervision(
                expected_revision=revision, reason=reason, request_id=request_id
            )
            # An idempotent retry may describe a superseded decision.
            change = journal.read_view().supervision_change()
    except (FleetDomainError, OSError, sqlite3.Error, ValueError) as exc:
        raise CliUsageRejected(
            exc.code if isinstance(exc, FleetDomainError) else "SUPERVISION_UNAVAILABLE",
            "Inspect runs supervision status in the original runtime. Review the current revision "
            "and settle all active supervised Runs before reapproval.",
        ) from None
    result = {
        "schema": "oh-goon.supervision/v1",
        "revision": change.revision if change else 0,
        "enabled": change.fact.enabled if change else True,
        "change": change.fact.model_dump(mode="json") if change else None,
        "request_revision": receipt.revision if receipt else None,
    }
    if args.as_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(
            "Supervised admissions",
            "available for fresh approvals" if result["enabled"] else "disabled",
        )
        print(f"Policy revision {result['revision']}")
        if change:
            print(f"Recorded {change.fact.reason} at {change.fact.recorded_at.isoformat()}")
        if receipt and receipt != change:
            print(f"This request was superseded after revision {receipt.revision}")
    return 0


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
