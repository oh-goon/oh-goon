"""Blind snapshot preparation for ``workflow prepare`` (M08.1).

The lock owner already captures the selected Agent repository through the
existing agent source capture owner while authoring the lock. This helper
materializes a blind snapshot only from that exact frozen capture, bound to
the captured repository content identity. It re-reads no source paths and
grants no execution authority: preparation is presentation of a prepared,
not-admitted target. A missing or unbindable capture fails closed before
any snapshot is published.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oh_goon.core.errors import FleetPlanInvalid
from oh_goon.services.blind_snapshot_preparation import (
    PreparedBlindSnapshot,
    prepare_blind_snapshot,
)


def prepare_blind_snapshot_for_args(args: argparse.Namespace) -> PreparedBlindSnapshot:
    """Materialize the blind snapshot bound to the lock owner's capture."""
    destination = getattr(args, "blind_snapshot", None)
    if not isinstance(destination, Path):
        raise FleetPlanInvalid(
            "--blind-snapshot requires an explicit destination directory"
        )
    capture = getattr(args, "_blind_snapshot_capture", None)
    if capture is None:
        raise FleetPlanInvalid(
            "--blind-snapshot requires an agent source capture; "
            "select an agent workflow whose repository is captured during preparation"
        )
    return prepare_blind_snapshot(
        capture,
        destination=destination,
        candidate_identity=capture.repository.content_identity,
    )


def blind_snapshot_report(prepared: PreparedBlindSnapshot) -> dict[str, Any]:
    """Present the manifest identity of a prepared blind snapshot."""
    return {
        "destination": str(prepared.destination),
        "manifest": str(prepared.manifest_path),
        "snapshot_digest": prepared.snapshot_digest,
        "candidate_identity": prepared.candidate_identity,
        "capture_identity": prepared.capture_identity,
        "authority": "BLIND_SNAPSHOT_PREPARED_NOT_ADMITTED",
    }
