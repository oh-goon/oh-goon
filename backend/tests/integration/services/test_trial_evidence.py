"""Publish evidence from the original SQLite Journal after a real controller exits."""

import hashlib
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from oh_goon.application import ApplicationRuntime
from oh_goon.cli import main
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal
from tests.integration.services.test_agent_provider_failover import _campaign, _controller
from tests.integration.services.test_cli_workflow_lifecycle import _database_snapshot


@pytest.mark.process
@pytest.mark.skipif(sys.platform != "linux", reason="Uses supervised Linux worker custody")
def test_export_from_verifier_includes_original_failure_without_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The approved provider fixture is local and synthetic. Exit both providers
    # and the application before reading a member of its durable campaign.
    with _campaign(tmp_path, monkeypatch) as case, _controller(case) as runtime:
        result = runtime.plans.repair(**case.repair)
        assert result.converged and len(result.admitted_run_ids) == 3
    capsys.readouterr()

    def forbid_startup(*args: object, **kwargs: object) -> None:
        pytest.fail("Evidence export must not initialize or recover an application")

    monkeypatch.setattr(ApplicationRuntime, "build", forbid_startup)
    trial_id = hashlib.sha256(b"synthetic author-approved trial").hexdigest()
    before = _database_snapshot(case.database)
    view = Journal(LocalDatabase(case.database, read_only=True)).read_view()
    output = tmp_path / "trial.json"

    def export(
        member: str, destination: Path, *, revision: int = view.revision, expected: int = 0
    ) -> dict[str, Any]:
        assert (
            main(
                [
                    "runs",
                    "export-evidence",
                    member,
                    "--trial-id",
                    trial_id,
                    "--expected-revision",
                    str(revision),
                    "--output",
                    str(destination),
                    "--json",
                ]
            )
            == expected
        )
        captured = capsys.readouterr()
        assert str(tmp_path) not in captured.out + captured.err
        response: dict[str, Any] = json.loads(captured.out)
        return response

    first, replacement, verifier = result.admitted_run_ids
    receipt = export(verifier, output)
    payload = output.read_bytes()
    assert 0 < len(payload) == receipt["byte_count"] <= 1_048_576
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert receipt["sha256"] == hashlib.sha256(payload).hexdigest()
    assert receipt["run_count"] == 3
    evidence = json.loads(payload)
    assert (
        payload
        == (
            json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode()
    )
    assert evidence["schema"] == "oh-goon.trial-evidence/v1"
    assert evidence["journal_revision"] == view.revision and evidence["trial_id"] == trial_id
    assert [row["run_sha256"] for row in evidence["runs"]] == [
        hashlib.sha256(run.encode()).hexdigest() for run in result.admitted_run_ids
    ]
    assert [row["outcome"] for row in evidence["runs"]] == [
        "ATTENTION_REQUIRED",
        "SUCCESS",
        "SUCCESS",
    ]
    campaign = evidence["campaign"]
    assert campaign["stop_reason"] == "converged"
    switch = campaign["decisions"][0]["provider_switch"]
    assert switch["successor_run_sha256"] == hashlib.sha256(replacement.encode()).hexdigest()
    assert switch["kind"] == "transient_refusal"
    for private in (
        first,
        replacement,
        verifier,
        str(tmp_path),
        "code.txt",
        "synthetic/primary",
        "synthetic-alternate-secret",
        "127.0.0.1",
        "PRIVATE_PROVIDER_ERROR_CANARY",
    ):
        assert private.encode() not in payload
    duplicate = tmp_path / "same-cut.json"
    assert export(first, duplicate)["sha256"] == receipt["sha256"]
    assert duplicate.read_bytes() == payload
    stale = tmp_path / "stale.json"
    export(first, stale, revision=view.revision - 1, expected=2)
    assert not stale.exists()
    export(verifier, output, expected=2)
    assert output.read_bytes() == payload
    assert _database_snapshot(case.database) == before
