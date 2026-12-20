"""An explicitly exported summary can be captured anew without sharing its Run reference."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from oh_goon.application import ApplicationRuntime
from oh_goon.core.errors import (
    FleetContentIntegrityError,
    FleetContentReferenceUnavailable,
    FleetPlanInvalid,
    RunNotFound,
)
from oh_goon.core.models.fleet_plan import ResolvedCommandStep
from oh_goon.core.models.fleet_plan_evidence import MissingPlanArtifact, PresentPlanArtifact
from oh_goon.core.models.game_tape import GameTapeArtifactAvailability
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.path_authority import RepositoryScopedPath
from oh_goon.core.path_layouts import ApplicationStatePathLayout
from oh_goon.core.product_identity import repository_id
from oh_goon.core.projections.run_handoff import native_handoff
from oh_goon.core.vocabulary import GameTapeStatus
from oh_goon.integrations.fleet_content_store import FleetContentStore
from tests.factories.python_goon_projects import write_isolated_build_project
from tests.integration.services.test_run_storage_retention import _prepared, _private_environment

pytestmark = [
    pytest.mark.process,
    pytest.mark.no_resume,
    pytest.mark.skipif(
        sys.platform != "linux" or shutil.which("uv") is None,
        reason="Requires Linux process identity and native uv",
    ),
]

_ORIGINAL = b"Inspect parser\n"
_ALTERNATE = b"Inspect writer\n"
_PRODUCER = """from pathlib import Path

def main():
    rows = Path("checks.txt").read_text().splitlines()
    advice = "Inspect parser" if rows.count("fail") == 1 else "Inspect writer"
    Path("summary.txt").write_text(advice + "\\n")
"""
_CONSUMER = """from pathlib import Path

def main():
    incoming = Path("incoming.txt")
    if incoming.is_file():
        Path("summary.txt").write_bytes(incoming.read_bytes())
"""


def _project(root: Path, program: str) -> tuple[Path, Path]:
    package = root / "goons/general/isolated-build"
    application = root / "application"
    write_isolated_build_project(application)
    (application / "isolated_app.py").write_text(program)
    package.mkdir(parents=True)
    (application / "goon.yml").unlink()
    (package / "README.md").write_text("# general/isolated-build\n")
    (package / "goon.yml").write_text(
        "runtime: python\nuv: {lock_mode: frozen}\n"
        f"application: {{path: {json.dumps(str(application))}}}\nsteps:\n"
        "  - id: publish\n    run: isolated-build\n"
        "    artifacts: [{path: summary.txt, retention: content_store}]\n"
    )
    (root / "plan.yml").write_text("goons:\n- import: general/isolated-build\n  from: goons\n")
    return root / "plan.yml", application


def _run(runtime: ApplicationRuntime, plan: Path, owner: str, run_id: str) -> FleetRunDetail:
    target = _prepared(runtime, plan, {})
    started = runtime.runs.start_prepared_plan(target, repository_ids={owner}, fleet_run_id=run_id)
    terminal = runtime.runs.wait_for_terminal(started.fleet_run_id, timeout=60)
    detail = runtime.runs.get(run_id, observe_artifacts=True)
    assert detail.run.fleet_run_id == terminal.run.fleet_run_id == run_id
    assert detail.run.target == terminal.run.target
    return detail


def _observed(
    detail: FleetRunDetail, owner: str, expected: bytes | None
) -> tuple[GameTapeArtifactAvailability, str]:
    tape = detail.game_tape
    assert tape.status == GameTapeStatus.PASSED
    assert isinstance(detail.run.target, FleetPlanTarget)
    assert tape.plan_id == detail.run.target.plan.plan_id
    (declared,) = detail.run.target.plan.steps
    assert isinstance(declared, ResolvedCommandStep)
    observed = tape.artifact_observation
    assert observed is not None
    assert observed.fleet_run_id == detail.run.fleet_run_id
    assert observed.journal_revision is not None
    assert observed.journal_revision == detail.journal_revision
    (repo,) = tape.repositories
    (step,) = repo.steps
    (artifact,) = step.artifacts
    (item,) = observed.observations
    assert item.repository_id == repo.repository.repository_id == owner
    assert item.repository_execution_id == repo.repository_execution_id
    assert item.step_execution_id == step.step_execution_id
    assert item.step_id == step.step_id == declared.step_id
    assert step.project_source is not None and step.project_source == declared.project_source
    assert item.path == artifact.path == "summary.txt"
    assert item.recorded_status == artifact.status
    if expected is not None:
        assert isinstance(artifact, PresentPlanArtifact)
        assert item.staging_cleanup == "VERIFIED"
        retained = artifact.retained_object
        assert retained is not None and retained.owner_repository_id == owner
        assert item.reference_id == retained.reference_id
        assert item.recorded_sha256 == artifact.sha256 == hashlib.sha256(expected).hexdigest()
        assert item.recorded_byte_count == artifact.byte_count == len(expected)
    else:
        assert isinstance(artifact, MissingPlanArtifact) and item.reference_id is None
        assert item.staging_cleanup == "NOT_REQUIRED"
    return item, step.project_source.content_sha256


def _export(
    runtime: ApplicationRuntime,
    run_id: str,
    item: GameTapeArtifactAvailability,
    destination: Path,
    *,
    expected: bytes = _ORIGINAL,
) -> None:
    receipt = runtime.runs.export_artifact(
        run_id,
        repository_id=item.repository_id,
        step_id=item.step_id,
        artifact_path=item.path,
        destination=destination,
    )
    assert receipt.fleet_run_id == run_id and receipt.repository_id == item.repository_id
    assert receipt.step_id == item.step_id and receipt.artifact_path == item.path
    assert receipt.reference_id == item.reference_id
    assert (receipt.sha256, receipt.byte_count) == (item.recorded_sha256, item.recorded_byte_count)
    assert receipt.cleanup_status == "verified" and receipt.destination == destination
    assert destination.read_bytes() == expected


def _check_handoff(
    detail: FleetRunDetail,
    item: GameTapeArtifactAvailability,
    summary: bytes,
    canonical_digest: str,
) -> None:
    run_id = detail.run.fleet_run_id
    context = native_handoff(detail, run_id=run_id, repository_id=item.repository_id)
    assert context["fleet_run_id"] == run_id
    assert context["recorded_steps"]["steps"][0]["step_execution_id"] == item.step_execution_id
    serialized = json.dumps(context)
    assert item.reference_id is not None and item.recorded_sha256 is not None
    for private in (
        summary.decode().strip(),
        item.reference_id,
        item.recorded_sha256,
        canonical_digest,
    ):
        assert private not in serialized


def test_derived_artifact_recipients(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _private_environment(tmp_path, monkeypatch)
    layout = ApplicationStatePathLayout.from_database(Path(env["OH_GOON_DB"]))
    repos = tmp_path / "repositories"
    left, right = repos / "left", repos / "right"
    for repo in (left, right):
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "subject.txt").write_text("fixture subject\n")
    origin, recipient = repository_id(left), repository_id(right)
    produce, producer = _project(tmp_path / "producer", _PRODUCER)
    receive, consumer = _project(tmp_path / "consumer", _CONSUMER)
    checks = producer / "checks.txt"
    checks.write_text("pass\npass\nfail\npass\n")
    runtime = ApplicationRuntime.build(standard_local=True)
    try:
        runtime.locations.add(repos)
        first = _run(runtime, produce, origin, "producer")
        source, producer_identity = _observed(first, origin, _ORIGINAL)
        assert (source.status, source.reason) == ("AVAILABLE", "VERIFIED")
        assert source.reference_id is not None
        store = FleetContentStore(layout.content_store)
        stored = store.get(source.reference_id, owner_repository_id=origin, expected_kind="file")

        # A later result at the same Step and path must not replace the first.
        checks.write_text("fail\nfail\nfail\npass\n")
        later = _run(runtime, produce, origin, "alternate")
        alternate, later_identity = _observed(later, origin, _ALTERNATE)
        assert (alternate.status, alternate.reason) == ("AVAILABLE", "VERIFIED")
        assert later_identity != producer_identity
        assert alternate.step_id == source.step_id
        assert alternate.step_execution_id != source.step_execution_id
        assert alternate.reference_id is not None and alternate.reference_id != source.reference_id
        other = store.get(alternate.reference_id, owner_repository_id=origin, expected_kind="file")
        assert other.identity.byte_count == stored.identity.byte_count
        assert other.identity.sha256 != stored.identity.sha256
        _export(runtime, "alternate", alternate, tmp_path / "alternate.txt", expected=_ALTERNATE)

        _check_handoff(first, source, _ORIGINAL, stored.identity.sha256)
        _check_handoff(later, alternate, _ALTERNATE, other.identity.sha256)
        with pytest.raises(FleetPlanInvalid):
            native_handoff(first, run_id="alternate", repository_id=origin)
        with pytest.raises(FleetPlanInvalid):
            native_handoff(first, run_id="producer", repository_id=recipient)

        # A digest cannot replace a live reference. A file cannot seed a cache tree.
        with pytest.raises(FleetPlanInvalid):
            store.get(stored.object_id, owner_repository_id=origin, expected_kind="file")
        with pytest.raises(FleetContentIntegrityError):
            store.get(source.reference_id, owner_repository_id=origin, expected_kind="tree")
        incoming = consumer / "incoming.txt"
        with pytest.raises(RunNotFound):
            _export(runtime, "unknown-origin", source, incoming)
        assert not incoming.exists()

        # The same Step and path in a fresh Run have no implicit input.
        without = _run(runtime, receive, recipient, "unbound")
        missing, before = _observed(without, recipient, None)
        assert (missing.status, missing.reason) == ("UNAVAILABLE", "NOT_COLLECTED")
        assert not incoming.exists()

        # Operator promotion, then a separate application capture and Run.
        _export(runtime, "producer", source, incoming)
        second = _run(runtime, receive, recipient, "recipient")
        copy, after = _observed(second, recipient, _ORIGINAL)
        assert (copy.status, copy.reason) == ("AVAILABLE", "VERIFIED")
        assert before != after
        assert copy.step_id == missing.step_id == source.step_id
        assert copy.step_execution_id not in {source.step_execution_id, missing.step_execution_id}
        assert copy.reference_id is not None and copy.reference_id != source.reference_id
        rebound = store.get(copy.reference_id, owner_repository_id=recipient, expected_kind="file")
        assert rebound.object_id == stored.object_id
        assert rebound.identity == stored.identity

        # Even with its own reference to the same bytes, the recipient cannot
        # use the producer's reference. Keep the destination and digest fixed.
        scoped = RepositoryScopedPath.create(
            owner_repository_id=recipient,
            root=right,
            path=right / "received.txt",
            label="summary input",
        )
        with pytest.raises(FleetContentReferenceUnavailable):
            store.materialize_file(source.reference_id, scoped, expected_identity=stored.identity)
        assert not scoped.path.exists()
        store.materialize_file(copy.reference_id, scoped, expected_identity=stored.identity)
        assert scoped.path.read_bytes() == _ORIGINAL

        # A repository selector identifies the recorded producer. It cannot
        # reassign the file to the recipient or to its earlier empty Run.
        destination = tmp_path / "copy.txt"
        with pytest.raises(FleetPlanInvalid, match="No recorded Step"):
            _export(runtime, "producer", copy, destination)
        assert not destination.exists()
        with pytest.raises(FleetPlanInvalid, match="no recorded present file"):
            _export(runtime, "unbound", copy, destination)
        assert not destination.exists()

        # A still-live identical object cannot revive an earlier reference.
        store.release_reference(source.reference_id, owner_repository_id=origin)
        released, historical = _observed(
            runtime.runs.get("producer", observe_artifacts=True), origin, _ORIGINAL
        )
        assert (
            historical == producer_identity
            and released.step_execution_id == source.step_execution_id
        )
        assert (
            released.reference_id == source.reference_id and released.recorded_status == "PRESENT"
        )
        assert (released.status, released.reason) == ("UNAVAILABLE", "REFERENCE_UNAVAILABLE")
        assert source.status == "AVAILABLE"
        with pytest.raises(FleetContentReferenceUnavailable):
            _export(runtime, "producer", source, destination)
        assert not destination.exists()
        _export(runtime, "recipient", copy, destination)
    finally:
        runtime.shutdown(wait_for_runs=True)
