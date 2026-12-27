"""Evaluate the coverage of one native Hashmarks navigation observation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from oh_goon.integrations.hashmarks import observe_repository_navigation


def navigation_report(observation: dict[str, Any]) -> dict[str, Any]:
    """Require explicit parse and sample accounting from the admitted producer."""
    profile = observation["profile"]
    sample = profile["overlap"]
    observed, skipped, more = (
        sample["files_observed"],
        sample["files_skipped"],
        sample["more_files"],
    )
    errors = observation["repository_parse_errors"]
    if type(more) is not bool or any(
        type(n) is not int or n < 0 for n in (observed, skipped, errors)
    ):
        raise ValueError("Missing or invalid Hashmarks navigation accounting")
    return {
        "status": "failed"
        if errors
        else "incomplete"
        if not observed or skipped or more
        else "passed",
        "repository_identity": profile["repository_identity"],
        "evidence_identity": profile["evidence_identity"],
        "negative_evidence_admissible": profile["negative_evidence_admissible"],
        "repository_parse_errors": errors,
        "files_observed": observed,
        "files_skipped": skipped,
        "more_files": more,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", default=".")
    parser.add_argument("--limit", type=int, default=16)
    args = parser.parse_args(argv)
    try:
        observation = observe_repository_navigation(
            Path.cwd(), path=args.path, limit=args.limit, overlap=True
        )
        report = navigation_report(observation)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        report = {"status": "incomplete", "error": type(exc).__name__}
    print(json.dumps(report, sort_keys=True))
    return {"passed": 0, "failed": 1, "incomplete": 2}[report["status"]]
