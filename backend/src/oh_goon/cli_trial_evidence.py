"""Export an existing Journal observation without constructing an application."""

from __future__ import annotations

import argparse
import json
import sqlite3

from oh_goon.cli_result import CliUsageRejected
from oh_goon.cli_runtime_state import existing_run_database_path
from oh_goon.core.errors import FleetDomainError
from oh_goon.integrations.exact_file_write import ExactPublicationDurabilityError
from oh_goon.runtime.database import LocalDatabase
from oh_goon.services.trial_evidence import export_trial_evidence


def run_trial_evidence_export(args: argparse.Namespace) -> int:
    try:
        (revision,) = args.expected_revision
        (trial_id,) = args.trial_id
        (destination,) = args.output
        receipt = export_trial_evidence(
            LocalDatabase(existing_run_database_path(), read_only=True),
            args.fleet_run_id,
            expected_revision=revision,
            trial_id=trial_id,
            destination=destination,
        )
    except ExactPublicationDurabilityError:
        raise CliUsageRejected(
            "TRIAL_EVIDENCE_DURABILITY_UNKNOWN",
            "The output became visible but its durability is unconfirmed. Inspect the selected file.",
        ) from None
    except (FleetDomainError, OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise CliUsageRejected(
            exc.code if isinstance(exc, FleetDomainError) else "TRIAL_EVIDENCE_REFUSED",
            "Check the selected Run, exact Journal revision, lowercase 64-digit hexadecimal trial ID "
            "and a new file in a private directory outside the repository and runtime state.",
        ) from None
    if args.as_json:
        print(json.dumps(receipt, sort_keys=True))
    else:
        print(f"Exported {receipt['run_count']} Run(s) at Journal revision {revision}")
        print(f"SHA-256 {receipt['sha256']}")
    return 0
