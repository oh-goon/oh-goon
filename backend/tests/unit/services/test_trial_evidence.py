"""Receipt and publication boundaries for private, read-only trial exports."""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from oh_goon.cli import main
from oh_goon.core.errors import FleetPlanInvalid, JournalConflict
from oh_goon.core.models.agent_repair import (
    AgentCampaignPhase,
    AgentCampaignRunEvidence,
    AgentCampaignUnstartedSelection,
    AgentRepairStopReason,
)
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    FleetRunAdmissionIntent,
    fleet_repository_scope,
)
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.product_identity import repository_id
from oh_goon.core.vocabulary import FleetRunStatus
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.journal import Journal
from oh_goon.runtime.journal_store import JournalFactStore
from oh_goon.services import trial_evidence
from tests.factories.journal import admit_run
from tests.factories.run_admission import repository_admissions_for
from tests.unit.core.test_agent_controls import _detail, _selected
from tests.unit.runtime.test_agent_campaign_journal import (
    _PRIMARY,
    _RECOVERY_DIGEST,
    _admit_review,
    _after_controller_exit,
    _control,
    _recovery_review,
    admit_phase,
    campaign,
    decision,
    phase_target,
    settle,
)

_TRIAL = "7" * 64


def _queued(tmp_path: Path, *, agent: bool = True) -> tuple[LocalDatabase, int]:
    path = tmp_path / "state" / "original.sqlite"
    journal = Journal(LocalDatabase(path))
    repository = tmp_path / "source"
    repository.mkdir()
    repo = RepositoryIdentity(
        repository_id=repository_id(repository), path=repository, name="source"
    )
    detail = _detail((_selected(agent="pi"),) if agent else (), status=FleetRunStatus.QUEUED)
    target = detail.run.target
    assert isinstance(target, FleetPlanTarget)
    intent = FleetRunAdmissionIntent(
        target=target,
        capability=detail.run.capability,
        execution=DirectFleetExecutionAdmission(),
        repository_admissions=repository_admissions_for(target, (repo,)),
    )
    admit_run(journal, "private-run", intent, fleet_repository_scope({repo.repository_id}), [repo])
    return LocalDatabase(path, read_only=True), journal.read_view().revision


def _publish(db: LocalDatabase, revision: int, output: Path, run: str = "private-run") -> None:
    trial_evidence.export_trial_evidence(
        db, run, expected_revision=revision, trial_id=_TRIAL, destination=output
    )


@pytest.mark.skipif(os.name != "posix", reason="Requires native no-follow publication")
def test_standalone_pending_agent_remains_incomplete_with_no_claimed_attempt(
    tmp_path: Path,
) -> None:
    db, revision = _queued(tmp_path)
    output = tmp_path / "trial.json"
    _publish(db, revision, output)
    document = json.loads(output.read_bytes())
    assert document["campaign"] is None
    (run,) = document["runs"]
    assert run["status"] == "QUEUED" and run["outcome"] == "IN_PROGRESS"
    assert run["finished_at"] is None and run["steps"][0]["attempts"] == []
    assert b"private-run" not in output.read_bytes()
    assert Journal(db).read_view().revision == revision


def test_an_ordinary_command_run_is_not_agent_evidence(tmp_path: Path) -> None:
    db, revision = _queued(tmp_path, agent=False)
    with pytest.raises(FleetPlanInvalid, match="Agent Run"):
        _publish(db, revision, tmp_path / "ordinary.json")
    assert not (tmp_path / "ordinary.json").exists()


@pytest.mark.skipif(os.name != "posix", reason="Requires native symlinks")
def test_private_export_refuses_aliases_source_state_and_oversize_without_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, revision = _queued(tmp_path)
    workspace = db.path.parent / "workspaces"
    workspace.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "source", target_is_directory=True)
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "elsewhere")
    before = set(tmp_path.rglob("*"))
    for output in (
        tmp_path / "source" / "report",
        db.path.parent / "report",
        workspace / "report",
        alias / "report",
        dangling,
        tmp_path / "source" / ".." / "report",
        tmp_path / "unknown" / "report",
    ):
        with pytest.raises(FleetPlanInvalid):
            _publish(db, revision, output)
    monkeypatch.setattr(trial_evidence, "MAX_TRIAL_BYTES", 128)
    with pytest.raises(FleetPlanInvalid, match="byte limit"):
        _publish(db, revision, tmp_path / "oversize.json")
    assert set(tmp_path.rglob("*")) == before


@pytest.mark.skipif(sys.platform != "linux", reason="Requires native controller custody")
def test_private_controls_and_recovery_publish_revisions_without_custody_tokens(
    tmp_path: Path,
) -> None:
    root = tmp_path / "state"
    root.mkdir()
    journal = _after_controller_exit(root, "settled")
    first = journal.agent_campaign("campaign")
    claimed = journal.claim_agent_campaign(
        "campaign", expected_revision=first.latest_revision, recovery_digest=_RECOVERY_DIGEST
    )
    request = _control(claimed, "pause", "private-control-id")
    paused = journal.control_agent_campaign("campaign", request)
    stop = journal.change_supervision(
        expected_revision=0, reason="operator_hold", request_id="private-hold"
    )
    output = tmp_path / "trial.json"
    _publish(LocalDatabase(root / "state.db", read_only=True), stop.revision, output, "campaign")
    raw = output.read_text()
    info = json.loads(raw)["campaign"]
    assert info["supervision_stop_revision"] == stop.revision and info["stop_reason"] is None
    assert info["recoveries"] == [
        {"revision": claimed.controller_revision, "phase_revision": first.latest_revision}
    ]
    assert info["controls"] == [
        {
            "revision": paused.revision,
            "action": "pause",
            "recorded_at": paused.recorded_at.isoformat(),
            "active_run_sha256": None,
        }
    ]
    for private in (
        _RECOVERY_DIGEST,
        request.authority_token,
        request.request_id,
        "private-hold",
        str(tmp_path),
    ):
        assert private not in raw


@pytest.mark.parametrize("mismatch", ["terminal_sequence", "operation_ids", "queued"])
def test_decision_must_consume_exact_historical_run_evidence(tmp_path: Path, mismatch: str) -> None:
    journal, repo, _ = campaign(tmp_path / "state")
    run_id, target = admit_phase(journal, repo)
    if mismatch == "queued":
        supplied = AgentCampaignRunEvidence(fleet_run_id=run_id, terminal_sequence=1)
    else:
        settle(journal, repo, run_id, target)
        (actual,) = decision(journal).consumed_runs
        supplied = actual.model_copy(
            update={
                mismatch: actual.terminal_sequence + 1 if mismatch == "terminal_sequence" else ()
            }
        )
    forged = decision(journal).model_copy(
        update={"consumed_runs": (supplied,), "unresolved_run_ids": ()}
    )
    with journal._database.transaction(write=True) as connection:
        JournalFactStore(journal._database).append_campaign(connection, forged)
    output = tmp_path / "partial.json"
    with pytest.raises(JournalConflict, match="original Run evidence"):
        _publish(
            LocalDatabase(journal._database.path, read_only=True),
            journal.read_view().revision,
            output,
            run_id,
        )
    assert not output.exists()


@pytest.mark.skipif(os.name != "posix", reason="Requires native no-follow publication")
def test_later_settlement_does_not_rewrite_an_unresolved_decision(tmp_path: Path) -> None:
    journal, repo, _ = campaign(tmp_path / "state")
    first, review = admit_phase(journal, repo)
    settle(journal, repo, first, review, record=_recovery_review("candidate", clean=True))
    journal.commit_agent_campaign_decision(decision(journal))
    second, check = admit_phase(journal, repo, ordinal=2, phase="verification")
    journal.commit_agent_campaign_decision(
        decision(journal, decision_id="stop", stop=AgentRepairStopReason.EXECUTION_UNRESOLVED)
    )
    settle(journal, repo, second, check)
    output = tmp_path / "trial.json"
    _publish(
        LocalDatabase(journal._database.path, read_only=True),
        journal.read_view().revision,
        output,
        second,
    )
    document = json.loads(output.read_bytes())
    advance, stop = document["campaign"]["decisions"]
    assert advance["run_sha256"] == document["runs"][0]["run_sha256"]
    assert document["runs"][1]["status"] == "COMPLETED"
    assert stop["run_sha256"] is None
    assert stop["unresolved_run_sha256s"] == [document["runs"][1]["run_sha256"]]


def test_extra_phase_without_its_own_run_invalidates_the_entire_export(tmp_path: Path) -> None:
    journal, repo, _ = campaign(tmp_path / "state")
    _admit_review(journal, repo, _PRIMARY)
    view = journal.read_view()
    context = phase_target(journal, ordinal=2, phase="verification").agent_repair
    assert context is not None
    orphan = AgentCampaignPhase(
        campaign_id="campaign",
        expected_revision=view.campaign("campaign").latest_revision,
        fleet_run_id="missing",
        context=context,
        execution_digest="missing",
        selected_step_ids=("verification",),
    )
    with journal._database.transaction(write=True) as connection:
        JournalFactStore(journal._database).append_campaign(connection, orphan)
    output = tmp_path / "partial.json"
    with pytest.raises(JournalConflict):
        _publish(
            LocalDatabase(journal._database.path, read_only=True),
            journal.read_view().revision,
            output,
            "campaign",
        )
    assert not output.exists()


def test_missing_state_does_not_initialize_runtime_or_write_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "missing-state"
    monkeypatch.setenv("OH_GOON_DB", str(state / "runtime.sqlite"))
    output = tmp_path / "report.json"
    assert (
        main(
            [
                "runs",
                "export-evidence",
                "unavailable",
                "--expected-revision",
                "1",
                "--trial-id",
                _TRIAL,
                "--output",
                str(output),
                "--json",
            ]
        )
        == 2
    )
    assert str(tmp_path) not in capsys.readouterr().out
    assert not state.exists() and not output.exists()


@pytest.mark.skipif(os.name != "posix", reason="Requires native directory permissions")
def test_export_requires_a_private_parent_and_never_chmods_it(tmp_path: Path) -> None:
    db, revision = _queued(tmp_path)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o750)
    with pytest.raises(PermissionError, match="owner-only"):
        _publish(db, revision, shared / "trial.json")
    assert shared.stat().st_mode & 0o777 == 0o750
    assert not list(shared.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="Requires native no-follow publication")
def test_unstarted_selection_is_not_attributed_to_the_prior_run(tmp_path: Path) -> None:
    journal, repo, _ = campaign(tmp_path / "state")
    first, review = admit_phase(journal, repo)
    settle(journal, repo, first, review, record=_recovery_review("candidate", clean=True))
    journal.commit_agent_campaign_decision(decision(journal))
    selected = AgentCampaignUnstartedSelection(
        selected_run_id="private-unstarted-verifier",
        phase_ordinal=2,
        phase="verification",
        selected_step_ids=("verification",),
    )
    stop = decision(journal, decision_id="stop", stop=AgentRepairStopReason.EXECUTION_UNRESOLVED)
    journal.commit_agent_campaign_decision(
        stop.model_copy(update={"unstarted_selection": selected})
    )
    output = tmp_path / "trial.json"
    _publish(
        LocalDatabase(journal._database.path, read_only=True),
        journal.read_view().revision,
        output,
        first,
    )
    document = json.loads(output.read_bytes())
    assert len(document["runs"]) == 1
    advance, blocked = document["campaign"]["decisions"]
    assert advance["run_sha256"] == document["runs"][0]["run_sha256"]
    assert blocked["run_sha256"] is None
    assert (
        blocked["unstarted_run_sha256"]
        == hashlib.sha256(selected.selected_run_id.encode()).hexdigest()
    )
    assert selected.selected_run_id not in output.read_text()
