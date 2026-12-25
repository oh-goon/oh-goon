"""RUN-2: read-only CLI projections from the original Fleet Run control plane.

No separate reducer, journal read, output retention, or outcome classification.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
import tempfile
import time
import webbrowser
from collections.abc import Iterator
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Any

from oh_goon.application import ApplicationRuntime
from oh_goon.cli_plan_summary import configuration_summary
from oh_goon.cli_result import CliTermination
from oh_goon.cli_timeline import (
    MAX_CHAIN_RUNS,
    TERMINAL_RUN_EVENTS,
    TimelineWindow,
    build_run_timeline,
    render_run_timeline,
)
from oh_goon.cli_timeline_html import (
    publish_html,
    render_chain_html,
    render_timeline_html,
)
from oh_goon.core.diagnostic_redaction import redact_diagnostic_text
from oh_goon.core.errors import FleetDomainError, InvalidRequest, RunNotFound
from oh_goon.core.game_tape_pi_session import fleet_run_event_readback, private_pi_step_ids
from oh_goon.core.models.agent_review import AgentReviewRecord
from oh_goon.core.models.fleet_observation import AgentReviewObservation
from oh_goon.core.models.fleet_plan_evidence import CompletedPlanStepExecution
from oh_goon.core.models.game_tape import GameTape
from oh_goon.core.models.game_tape_live_output import GameTapeLiveOutputBatch
from oh_goon.core.models.game_tape_pi_session import GameTapePiSessionEvidence
from oh_goon.core.models.operation import FleetPlanOperationEvidence
from oh_goon.core.models.repository import RepositoryIdentity
from oh_goon.core.models.run import FleetRunDetail
from oh_goon.core.models.run_admission import (
    FleetExecutionAdmission,
    fleet_readmission_parent,
    fleet_rerun_parent,
)
from oh_goon.core.models.target import FleetPlanTarget
from oh_goon.core.projections.run_handoff import handoff_evidence
from oh_goon.core.vocabulary import GameTapeStatus


def _print_json(value: object) -> None:
    print(json.dumps(value, sort_keys=True, ensure_ascii=False))


def _recorded_run_lineage(execution: FleetExecutionAdmission) -> dict[str, str | None]:
    return {
        "rerun_from_run_id": fleet_rerun_parent(execution),
        "readmitted_from_run_id": fleet_readmission_parent(execution),
    }


def _print_run_lineage(execution: FleetExecutionAdmission) -> None:
    if (parent := fleet_rerun_parent(execution)) is not None:
        print(f"Rerun of Run: {parent}")
    if (parent := fleet_readmission_parent(execution)) is not None:
        print(f"Placement readmission of Run: {parent}")


def _terminal_review_text(text: str) -> str:
    # Keep one display line per fact even when an agent supplies terminal controls.
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _public_agent_reviews(
    detail: FleetRunDetail,
) -> Iterator[tuple[RepositoryIdentity, str, AgentReviewRecord]]:
    private_steps = private_pi_step_ids(detail.run.target)
    for operation in detail.operations:
        if not isinstance(operation.evidence, FleetPlanOperationEvidence):
            continue
        for step in operation.evidence.plan.steps:
            if not isinstance(step, CompletedPlanStepExecution) or step.step_id in private_steps:
                continue
            for observation in step.observations:
                if isinstance(observation, AgentReviewObservation) and isinstance(
                    observation.record, AgentReviewRecord
                ):
                    yield operation.repository, step.step_id, observation.record


def print_agent_review_results(detail: FleetRunDetail) -> bool:
    """Display accepted review claims in their original repository and Step scope."""
    displayed = False
    for repository, step_id, record in _public_agent_reviews(detail):
        scope = _terminal_review_text(f"{repository.name} / {step_id}")
        print(f"Agent review {record.verdict} ({scope}, untrusted claim)")
        print(f"  {_terminal_review_text(redact_diagnostic_text(record.summary))}")
        for finding in record.findings:
            explanation = _terminal_review_text(redact_diagnostic_text(finding.explanation))
            print(f"  {finding.finding_id}: {explanation}")
            for evidence in finding.evidence:
                print(f"    {_terminal_review_text(evidence.path)}:{evidence.line}")
        displayed = True
    return displayed


def _print_status_with_agent_reviews(result: dict[str, Any], detail: FleetRunDetail) -> None:
    # Send one review at a time through the CLI's existing bounded JSON reply.
    header = {**result, "journal_revision": detail.journal_revision}
    print(json.dumps(header, ensure_ascii=False)[:-1] + ', "agent_reviews": [', end="")
    separator = ""
    for repository, step_id, record in _public_agent_reviews(detail):
        review = record.model_dump(mode="json", exclude={"schema_id", "reviewed_paths"})
        review["summary"] = redact_diagnostic_text(record.summary)
        for finding in review["findings"]:
            finding["explanation"] = redact_diagnostic_text(finding["explanation"])
        review.update(
            authority="UNTRUSTED_AGENT_CLAIM",
            repository_id=repository.repository_id,
            step_id=step_id,
            reviewed_path_count=len(record.reviewed_paths),
        )
        print(separator + json.dumps(review, ensure_ascii=False), end="")
        separator = ", "
    print("]}")


def run_completion_facts(detail: FleetRunDetail) -> dict[str, object]:
    """Use the original Game Tape summary and guidance from this exact read cut."""
    tape = detail.game_tape
    summary = tape.summary
    return {
        "steps": {
            "planned": summary.planned_steps,
            "executed": summary.executed_steps,
            "passed": summary.passed_steps,
            "failed": summary.failed_steps,
            "skipped": summary.skipped_steps,
            "not_run": summary.not_run_steps,
        },
        "why_not": tape.why_not.model_dump(mode="json") if tape.why_not is not None else None,
        **_pi_session_field(tape),
    }


def _pi_session_field(tape: GameTape) -> dict[str, object]:
    return {"pi_session": tape.pi_session.model_dump(mode="json")} if tape.pi_session else {}


def print_pi_session_readback(evidence: GameTapePiSessionEvidence | None) -> None:
    """Display historical Pi evidence without loading its native storage."""
    if evidence is None:
        return
    print(f"Pi session {evidence.mode} | persistence {evidence.persistence.replace('_', ' ')}")
    if evidence.prior_run_id is not None:
        print(f"Previous Pi Run {evidence.prior_run_id}")
        print(
            "Inspect previous Run "
            + shlex.join(("oh-goon", "runs", "handoff", evidence.prior_run_id, "--json"))
        )
    if evidence.native is not None:
        print(f"Recorded Pi identity {evidence.native.session_id} | leaf {evidence.native.leaf_id}")
    if evidence.byte_identity is not None:
        print(f"Recorded file evidence {evidence.byte_identity.replace('_', ' ')}")
    if evidence.save_verification is not None:
        print(f"Recorded save verification {evidence.save_verification}")
    print("Current Pi session availability was not checked")
    print(f"Admitted Pi implementation {evidence.implementation_identity}")
    if evidence.repository_source is not None:
        print(f"Admitted source sha256:{evidence.repository_source.source_snapshot.sha256}")
    print(f"Frozen Agent and Skill delivery sha256:{evidence.delivery_sha256}")
    if evidence.skill_identity is not None:
        print(f"Captured Skill {evidence.skill_identity}")
    if evidence.quiescent_sequence is not None:
        print(f"Pi writer descendants quiescent at event {evidence.quiescent_sequence}")
    if evidence.settlement is not None:
        item = evidence.settlement
        print(f"Agent Step {evidence.step_id} {item.outcome} | cleanup {item.cleanup}")
    for following in evidence.following_steps:
        outcome = following.settlement.outcome if following.settlement is not None else "UNRECORDED"
        print(f"Following Step {following.step_id} {outcome}")
    if evidence.omitted_following_steps:
        print(f"{evidence.omitted_following_steps} more following Steps are listed in Run Steps")
    if evidence.refusal_code is not None:
        print(f"Pi refusal {evidence.refusal_code}")
    if evidence.safe_next_action is not None:
        print(evidence.safe_next_action)


def _artifact_readback_detail(
    runtime: ApplicationRuntime, args: argparse.Namespace
) -> FleetRunDetail:
    observe = getattr(args, "observe_artifacts", False)
    limit = getattr(args, "artifact_limit", None)
    byte_budget = getattr(args, "artifact_byte_budget", None)
    time_budget = getattr(args, "artifact_time_budget_seconds", None)
    if observe or any(value is not None for value in (limit, byte_budget, time_budget)):
        return runtime.runs.get(
            args.fleet_run_id,
            observe_artifacts=observe,
            artifact_limit=limit,
            artifact_byte_budget=byte_budget,
            artifact_time_budget_seconds=time_budget,
        )
    return runtime.runs.get(args.fleet_run_id)


def _print_artifact_observation(tape: GameTape) -> None:
    snapshot = tape.artifact_observation
    if snapshot is None:
        print(
            "Artifact availability: UNOBSERVED (not requested; collection evidence is historical)."
        )
        print(
            "Check availability: "
            + shlex.join(("oh-goon", "runs", "outputs", tape.fleet_run_id, "--observe-artifacts"))
        )
        return
    print(
        f"Artifact availability: {len(snapshot.observations)} entries; "
        f"{snapshot.omitted_artifacts} omitted; journal revision {snapshot.journal_revision}"
    )
    print(
        "Verified availability is point-in-time evidence; export checks its live reference again."
    )
    for item in snapshot.observations:
        print(
            f"  {item.repository_id}/{item.step_id}: {json.dumps(item.path, ensure_ascii=True)} "
            f"[{item.status}] {item.reason} (checked {item.checked_at.isoformat()})"
        )
        if item.cleanup_failure is not None:
            print(
                f"    Observation staging cleanup: {item.staging_cleanup} ({item.cleanup_failure})"
            )
        if item.status == "AVAILABLE":
            print(
                "    Export with recheck: "
                + shlex.join(
                    (
                        "oh-goon",
                        "runs",
                        "export-artifact",
                        snapshot.fleet_run_id,
                        "--repository-id",
                        item.repository_id,
                        "--step",
                        item.step_id,
                        "--path",
                        item.path,
                        "--output",
                        "./" + PurePosixPath(item.path).name,
                    )
                )
            )


def print_run_completion(detail: FleetRunDetail) -> None:
    """Show bounded original completion evidence from the supplied terminal read cut."""
    tape = detail.game_tape
    print_pi_session_readback(tape.pi_session)
    summary = tape.summary
    print(
        f"Steps: {summary.executed_steps} executed; {summary.passed_steps} passed; "
        f"{summary.failed_steps} failed; {summary.skipped_steps} skipped; {summary.not_run_steps} not run"
    )
    if tape.why_not is not None:
        print(f"Failure: {tape.why_not.code}: {tape.why_not.message}")
        print(f"Next action: {tape.why_not.safe_next_action}")
    failed_steps = (
        (repository.repository.name, step)
        for repository in tape.repositories
        for step in repository.steps
        if step.status is GameTapeStatus.FAILED
    )
    for repository_name, step in islice(failed_steps, 8):
        exit_code = f" (exit {step.exit_code})" if step.exit_code is not None else ""
        print(f"Failed Step: {repository_name}/{step.step_id}{exit_code}")
        if step.reason is not None:
            print(f"  Recorded reason: {step.reason}")
    if next(failed_steps, None) is not None:
        print("More failed Steps are recorded; inspect the Run below.")
    _print_completion_outputs(tape, fleet_run_id=detail.run.fleet_run_id)
    for label, command in (
        ("Inspect Run", "handoff"),
        ("Inspect outputs", "outputs"),
        ("Read logs (while available)", "logs"),
    ):
        print(f"{label}: " + shlex.join(("oh-goon", "runs", command, detail.run.fleet_run_id)))


def _print_completion_outputs(tape: GameTape, *, fleet_run_id: str) -> None:
    outputs = (
        (repository.repository.name, step.step_id, output)
        for repository in tape.repositories
        for step in repository.steps
        for output in step.outputs
    )
    for repository_name, step_id, output in islice(outputs, 8):
        print(
            f"Output evidence: {repository_name}/{step_id}/{output.name} "
            f"({output.byte_count} bytes; sha256:{output.sha256})"
        )
    if next(outputs, None) is not None:
        print("More output evidence is recorded; inspect outputs below.")
    artifacts = (
        (repository.repository, step.step_id, artifact)
        for repository in tape.repositories
        for step in repository.steps
        for artifact in step.artifacts
    )
    for repository, step_id, artifact in islice(artifacts, 8):
        print(f"Artifact: {repository.name}/{step_id}: {artifact.path} [{artifact.status}]")
        if artifact.status == "PRESENT":
            print(f"  Evidence: {artifact.byte_count} bytes; sha256:{artifact.sha256}")
            if artifact.retained_object is not None:
                print(f"  Retained reference: {artifact.retained_object.reference_id}")
                print(
                    "  Export artifact: "
                    + shlex.join(
                        (
                            "oh-goon",
                            "runs",
                            "export-artifact",
                            fleet_run_id,
                            "--repository-id",
                            repository.repository_id,
                            "--step",
                            step_id,
                            "--path",
                            artifact.path,
                            "--output",
                            "./" + PurePosixPath(artifact.path).name,
                        )
                    )
                )
                print("  Recorded selection hint; current byte availability has not been checked.")
    if next(artifacts, None) is not None:
        print("More artifacts are recorded; inspect outputs below.")


def _status(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # One journal projection from the original owner; never recompute status.
    detail = runtime.runs.get(args.fleet_run_id)
    target = detail.run.target
    plan = getattr(target, "plan", None)
    result = {
        "schema": "oh-goon.plan-run-status/v1",
        "fleet_run_id": detail.run.fleet_run_id,
        **_recorded_run_lineage(detail.execution),
        "plan_id": plan.plan_id if plan is not None else None,
        "status": detail.run.status.value,
        "outcome": detail.outcome.value,
        "progress": detail.run.progress.model_dump(mode="json"),
    }
    if args.as_json:
        if getattr(args, "agent_reviews", False):
            _print_status_with_agent_reviews(result, detail)
        else:
            _print_json(result)
    else:
        print(f"Fleet Run ID: {result['fleet_run_id']}")
        print(f"Plan ID: {result['plan_id'] or 'unknown'}")
        print(f"Status: {result['status']}")
        print(f"Outcome: {result['outcome']}")
        _print_run_lineage(detail.execution)
        print(f"Progress: {detail.run.progress.completed}/{detail.run.progress.total}")
        print_agent_review_results(detail)
    return 0


def _history(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Render the original admission-revision page without serializing executable plans."""
    repository_id = getattr(args, "repository_id", None)
    plan_id = getattr(args, "plan_id", None)
    page = runtime.runs.history(
        limit=args.limit,
        before_revision=getattr(args, "before_revision", None),
        repository_id=repository_id,
        plan_id=plan_id,
    )
    items = []
    for item in page.items:
        run = item.run
        target = run.target
        items.append(
            {
                "admitted_revision": item.admitted_revision,
                "fleet_run_id": run.fleet_run_id,
                **_recorded_run_lineage(item.execution),
                "plan_id": target.plan.plan_id if isinstance(target, FleetPlanTarget) else None,
                "plan_name": target.plan.name if isinstance(target, FleetPlanTarget) else None,
                "source": run.source.value,
                "status": run.status.value,
                "outcome": item.outcome.value,
                "progress": run.progress.model_dump(mode="json"),
                "targets": [repository.model_dump(mode="json") for repository in run.targets],
                "accepted_at": run.accepted_at.isoformat(),
                "failure_identity": item.failure_identity.model_dump(mode="json")
                if item.failure_identity is not None
                else None,
            }
        )
    result = {
        "schema": "oh-goon.run-history/v1",
        "journal_revision": page.journal_revision,
        "scope": {"repository_id": repository_id, "plan_id": plan_id},
        "items": items,
        "next_before_revision": page.next_before_revision,
    }
    if args.as_json:
        _print_json(result)
    else:
        print(f"Run history: journal revision {page.journal_revision}")
        if repository_id is not None or plan_id is not None:
            print(f"Scope: repository {repository_id or 'all'}; Plan {plan_id or 'all'}")
        for item, row in zip(page.items, items, strict=True):
            print(
                f"{row['fleet_run_id']} | {row['status']} / {row['outcome']} | "
                f"{row['plan_name'] or row['source']} | admitted revision {row['admitted_revision']}"
            )
            if row["plan_id"] is not None:
                print(f"  Plan ID: {row['plan_id']}")
            _print_run_lineage(item.execution)
            print(
                "  Repositories: "
                + ", ".join(
                    f"{repository.name} ({repository.repository_id})"
                    for repository in item.run.targets[:8]
                )
            )
            if len(item.run.targets) > 8:
                print(f"  {len(item.run.targets) - 8} additional repositories omitted; use --json.")
        if not items:
            print("No Runs in the selected scope.")
        if page.next_before_revision is not None:
            print(f"Continue with --before-revision {page.next_before_revision}")
    return 0


def _select_last_run(runtime: ApplicationRuntime, args: argparse.Namespace) -> None:
    """Resolve one explicitly scoped historical identity through its original owner."""
    if not getattr(args, "last", False):
        return
    if getattr(args, "fleet_run_id", None):
        raise InvalidRequest("Select an exact Run ID or --last, never both")
    repository_id = getattr(args, "repository_id", None)
    plan_id = getattr(args, "plan_id", None)
    if not repository_id or not plan_id:
        raise InvalidRequest(
            "--last requires --repository-id and --plan-id in the selected state root; "
            "use 'runs list' to select an exact Run or scope"
        )
    page = runtime.runs.history(limit=1, repository_id=repository_id, plan_id=plan_id)
    if not page.items:
        raise RunNotFound("No Run matches the exact repository and Plan scope in this state root")
    args.fleet_run_id = page.items[0].run.fleet_run_id


def _events(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # Preserve original journal cursor and revision; no second pagination owner.
    batch = runtime.runs.events(args.fleet_run_id, after=args.after, limit=args.limit)
    pi_session = batch.pi_session
    if args.as_json:
        _print_json(fleet_run_event_readback(batch))
    else:
        print(f"Fleet Run ID: {batch.run.fleet_run_id}")
        print_pi_session_readback(pi_session)
        for event in batch.events:
            print(f"{event.sequence}: {event.event_type.value}")
        print(f"Next sequence: {batch.next_sequence}")
        print(f"More events: {'yes' if batch.has_more else 'no'}")
        print(f"Journal revision: {batch.journal_revision}")
    return 0


def _timeline_steps(
    runtime: ApplicationRuntime, fleet_run_id: str
) -> tuple[list[dict[str, Any]], str | None, str | None, dict[str, str]]:
    """Canonical Game Tape step rows, Run status, campaign and lineage."""
    detail = runtime.runs.get(fleet_run_id)
    steps: list[dict[str, Any]] = []
    for repository in detail.game_tape.repositories:
        for step in repository.steps:
            steps.append(step.model_dump(mode="json", exclude_computed_fields=True))
    lineage: dict[str, str] = {}
    for key in ("rerun_from_run_id", "readmitted_from_run_id"):
        value = getattr(detail.execution, key, None)
        if value:
            lineage[key] = value
    campaign_id = detail.campaign_journal.campaign_id if detail.campaign_journal else None
    return steps, detail.run.status.value, campaign_id, lineage


def _timeline(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # Presentation only: step rows come from the Game Tape projection;
    # journal events supply the Run spine, counts and full history.
    # --follow re-pages the same cursor until a terminal journal event;
    # observing never cancels or replays work.
    if args.follow and args.event is not None:
        raise InvalidRequest("--follow cannot be combined with --event")
    if args.follow and args.as_json:
        raise InvalidRequest("--follow cannot be combined with --json")
    if args.follow and (args.html or args.open):
        raise InvalidRequest("--follow cannot be combined with --html or --open")
    if args.follow and args.all_events:
        raise InvalidRequest(
            "--follow cannot be combined with --all; the live view shows the recent "
            "window. Use one-shot --all for complete history."
        )
    if args.chain and (args.follow or args.event is not None):
        raise InvalidRequest("--chain cannot be combined with --follow or --event")

    def collect_events(
        fleet_run_id: str, *, target_sequence: int | None = None
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        after = 0
        while True:
            batch = runtime.runs.events(fleet_run_id, after=after, limit=100)
            collected.extend(batch.model_dump(mode="json")["events"])
            # A single-event lookup stops at the page containing it;
            # later pages are never fetched for a one-event answer.
            if target_sequence is not None and any(
                event.get("sequence") == target_sequence for event in collected
            ):
                return collected
            if not batch.has_more or batch.next_sequence <= after:
                break
            after = batch.next_sequence
        return collected

    def build(
        fleet_run_id: str,
        collected: list[dict[str, Any]],
        parts: tuple[list[dict[str, Any]], str | None, str | None, dict[str, str]] | None = None,
        *,
        include_outputs: bool = True,
        include_attempt_details: bool = True,
    ) -> dict[str, Any]:
        if parts is None:
            parts = _timeline_steps(runtime, fleet_run_id)
        steps, run_status, campaign_id, lineage = parts
        try:
            return build_run_timeline(
                steps,
                collected,
                run_status=run_status,
                campaign_id=campaign_id,
                lineage=lineage,
                include_outputs=include_outputs,
                include_attempt_details=include_attempt_details,
            )
        except ValueError as exc:
            raise InvalidRequest(f"Journal events failed validation: {exc}") from exc

    if args.chain:
        # Walk the lineage backward (readmission/rerun links), bounded
        # and cycle-guarded; render oldest first as iterations.
        chain: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        visited: set[str] = set()
        current = args.fleet_run_id
        while current and current not in visited and len(chain) < MAX_CHAIN_RUNS:
            visited.add(current)
            events = collect_events(current)
            parts = _timeline_steps(runtime, current)
            chain.append(
                (
                    build(
                        current,
                        events,
                        parts=parts,
                        include_outputs=bool(args.html or args.open or args.as_json),
                        include_attempt_details=bool(args.attempts or args.as_json),
                    ),
                    events,
                )
            )
            current = (
                parts[3].get("readmitted_from_run_id") or parts[3].get("rerun_from_run_id") or ""
            )
        chain.reverse()
        if args.html or args.open:
            document = render_chain_html(
                [timeline for timeline, _events in chain], show_attempts=args.attempts
            )
            return _publish_timeline_html(args, document)
        summary = [
            {
                "fleet_run_id": timeline["fleet_run_id"],
                "status": timeline["status"],
                "duration_seconds": timeline["duration_seconds"],
                "passed": sum(1 for step in timeline["steps"] if step["status"] == "PASSED"),
                "failed": sum(
                    1
                    for step in timeline["steps"]
                    if step["status"] in ("FAILED", "ATTENTION_REQUIRED")
                ),
                "other": sum(
                    1
                    for step in timeline["steps"]
                    if step["status"] not in ("PASSED", "FAILED", "ATTENTION_REQUIRED")
                ),
                "steps": len(timeline["steps"]),
            }
            for timeline, _events in chain
        ]
        if args.as_json:
            _print_json(
                {
                    "schema": "oh-goon.run-timeline-chain/v1",
                    "summary": summary,
                    "iterations": [
                        {**timeline, **({"events": events} if args.all_events else {})}
                        for timeline, events in chain
                    ],
                }
            )
        else:
            for index, (timeline, events) in enumerate(chain, start=1):
                print(f"Iteration {index}")
                print(
                    render_run_timeline(
                        timeline,
                        show_all=args.all_events,
                        events=events,
                        show_attempts=args.attempts,
                    )
                )
                print()
            print("Chain summary:")
            for entry in summary:
                print(
                    f"  {entry['fleet_run_id']}  {entry['status']}  "
                    f"{entry['passed']} passed · {entry['failed']} failed · "
                    f"{entry['steps']} steps"
                )
        return 0

    if args.follow:
        if getattr(args, "duration_seconds", None) is not None and not (
            isinstance(args.duration_seconds, (int, float)) and args.duration_seconds > 0
        ):
            raise InvalidRequest("--duration-seconds requires a positive number")
        window = TimelineWindow()
        after = 0
        consecutive_failures = 0
        observation_started = time.monotonic()
        try:
            while True:
                duration_seconds = getattr(args, "duration_seconds", None)
                if duration_seconds is not None and (
                    time.monotonic() - observation_started >= duration_seconds
                ):
                    print(
                        "Observation window elapsed; the Run continues "
                        "independently of this observer.",
                        file=sys.stderr,
                    )
                    return 0
                try:
                    batch = runtime.runs.events(args.fleet_run_id, after=after, limit=100)
                    consecutive_failures = 0
                except RunNotFound:
                    # Detached admission allocates the identity before
                    # the child records the Run. A not-yet-recorded
                    # identity is an admission delay, not an invalid
                    # observation: wait briefly (bounded by the
                    # observation window or a 60s admission grace)
                    # instead of failing the observation.
                    grace_deadline = observation_started + 60.0
                    if duration_seconds is not None and (
                        time.monotonic() - observation_started >= duration_seconds
                    ):
                        print(
                            "Observation window elapsed before the Run was "
                            "recorded; the detached child may still admit it.",
                            file=sys.stderr,
                        )
                        return 0
                    if time.monotonic() >= grace_deadline:
                        raise
                    time.sleep(0.5)
                    continue
                except OSError as exc:
                    # Transport failures only: domain refusals are
                    # permanent and must not be retried here.
                    consecutive_failures += 1
                    if consecutive_failures >= 5:
                        raise
                    print(
                        f"Journal read failed ({type(exc).__name__}); "
                        "observation continues, Run state unaffected.",
                        file=sys.stderr,
                    )
                    time.sleep(min(0.5 * consecutive_failures, 2.0))
                    continue
                page = batch.model_dump(mode="json")["events"]
                if page:
                    try:
                        fresh = window.ingest(page)
                    except ValueError as exc:
                        raise InvalidRequest(f"Journal events failed validation: {exc}") from exc
                    if fresh:
                        events, stats = window.snapshot()
                        steps, run_status, campaign_id, lineage = _timeline_steps(
                            runtime, args.fleet_run_id
                        )
                        try:
                            timeline = build_run_timeline(
                                steps,
                                events,
                                run_status=run_status,
                                campaign_id=campaign_id,
                                lineage=lineage,
                                history_stats=stats,
                                # Text-only live view: outputs are never
                                # rendered; attempt rows only on request.
                                include_outputs=False,
                                include_attempt_details=bool(args.attempts),
                            )
                        except ValueError as exc:
                            raise InvalidRequest(
                                f"Journal events failed validation: {exc}"
                            ) from exc
                        if sys.stdout.isatty():
                            sys.stdout.write("\033[H\033[J")
                        print(
                            render_run_timeline(
                                timeline,
                                show_all=args.all_events,
                                events=events,
                                show_attempts=args.attempts,
                            )
                        )
                if batch.next_sequence > after:
                    after = batch.next_sequence
                if any(event["event_type"] in TERMINAL_RUN_EVENTS for event in page):
                    break
                time.sleep(0.5)
        except KeyboardInterrupt as exc:
            print(
                "Stopped following the Run timeline; this observer requested no Run cancellation.",
                file=sys.stderr,
            )
            return 143 if isinstance(exc, CliTermination) else 130
        return 0
    collected = collect_events(args.fleet_run_id, target_sequence=args.event)
    if args.event is not None:
        for event in collected:
            if event.get("sequence") == args.event:
                _print_json(event)
                return 0
        raise InvalidRequest(f"No journal event with sequence {args.event} for this Run")
    timeline = build(
        args.fleet_run_id,
        collected,
        include_outputs=bool(args.html or args.open or args.as_json),
        include_attempt_details=bool(args.attempts or args.as_json),
    )
    if not any(event.get("event_type") in TERMINAL_RUN_EVENTS for event in collected):
        # Current liveness observation from the canonical Game Tape
        # projection; historical readback never claims health.
        from datetime import UTC, datetime

        from oh_goon.core.game_tape_liveness import project_game_tape_liveness
        from oh_goon.runtime.process_group import LocalProcessLivenessProbe

        timeline["liveness"] = project_game_tape_liveness(
            collected,
            fleet_run_id=args.fleet_run_id,
            lifecycle_state=timeline["status"],
            terminal=False,
            probe=LocalProcessLivenessProbe(),
            observed_at=datetime.now(UTC),
        ).model_dump(mode="json")
    if args.html or args.open:
        document = render_timeline_html(
            timeline,
            show_attempts=args.attempts,
            events=collected if args.all_events else None,
        )
        return _publish_timeline_html(args, document)
    if args.as_json:
        if args.all_events:
            timeline["events"] = collected
        _print_json(timeline)
    else:
        print(
            render_run_timeline(
                timeline, show_all=args.all_events, events=collected, show_attempts=args.attempts
            )
        )
    return 0


def _publish_timeline_html(args: argparse.Namespace, document: str) -> int:
    """Publish an HTML snapshot atomically; --open launches the browser."""
    if args.html is not None:
        try:
            destination = publish_html(document, args.html, force=args.force)
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
        print(f"HTML report: {destination}")
        return 0
    destination = Path(tempfile.gettempdir()) / f"oh-goon-timeline-{args.fleet_run_id}.html"
    try:
        publish_html(document, destination, force=True)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    print(f"HTML report: {destination}")
    webbrowser.open(destination.as_uri())
    return 0


def _logs(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # Live output is transient (ACTIVE/SEALED/UNAVAILABLE), NOT durable journal
    # evidence. The control plane alone determines retention and its cursor.
    follow = getattr(args, "follow", False)
    batch = runtime.runs.game_tape_live_output(args.fleet_run_id, after=args.after)
    if args.as_json:
        _print_json(batch.model_dump(mode="json"))
    else:
        print(f"Fleet Run ID: {batch.fleet_run_id}")
        print(f"Live output: {batch.state}")
        _print_log_batch(batch)
        if batch.state == "UNAVAILABLE" and not follow:
            # Raw output is transient and process-local by design; after
            # settlement it is gone. Render the canonical durable
            # failure facts from the shared handoff projection rather
            # than re-deriving them here.
            try:
                projection = run_handoff_projection(runtime.runs.get(args.fleet_run_id))
            except Exception:
                projection = None
            if projection is not None:
                print("Durable failure summary (raw output is transient; see runs explain):")
                why_not = projection.get("why_not")
                if why_not is not None:
                    print(f"  Failure: {why_not['code']} stage={why_not['stage']}")
                for failed in projection.get("failed_steps", []):
                    print(
                        f"  {failed['step_id']} [{failed['status']}] exit={failed['exit_code']}"
                        + (f" reason={failed['reason']}" if failed["reason"] else "")
                    )
        if follow:
            try:
                while batch.state == "ACTIVE":
                    time.sleep(0.2)
                    previous = batch
                    batch = runtime.runs.game_tape_live_output(
                        args.fleet_run_id, after=batch.next_sequence
                    )
                    if batch.chunks or (
                        batch.state,
                        batch.next_sequence,
                        batch.retained_from_sequence,
                        batch.dropped_chunk_count,
                    ) != (
                        previous.state,
                        previous.next_sequence,
                        previous.retained_from_sequence,
                        previous.dropped_chunk_count,
                    ):
                        _print_log_batch(batch)
            except KeyboardInterrupt as exc:
                print(
                    "Stopped following transient output; this observer requested no Run cancellation.",
                    file=sys.stderr,
                )
                return 143 if isinstance(exc, CliTermination) else 130
        if not batch.available:
            print("Transient output unavailable; consult durable Run events/Game Tape.")
    return 3 if batch.state == "UNAVAILABLE" else 0


def _print_log_batch(batch: GameTapeLiveOutputBatch) -> None:
    for chunk in batch.chunks:
        print(
            f"[{chunk.sequence} {chunk.repository_id}/{chunk.step_id} {chunk.stream}] {chunk.text}"
        )
    dropped = getattr(batch, "dropped_chunk_count", 0)
    retained_from = getattr(batch, "retained_from_sequence", 0)
    print(
        f"Next sequence: {batch.next_sequence} | retained from: {retained_from} | "
        f"dropped chunks: {dropped} | state: {batch.state}"
    )


def _explain(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Explain one original read cut, preserving settlement and unknown evidence."""
    detail = runtime.runs.get(args.fleet_run_id)
    result = run_handoff_projection(detail)
    result["schema"] = "oh-goon.run-explanation/v1"
    if args.as_json:
        _print_json(result)
    else:
        print(f"Fleet Run ID: {detail.run.fleet_run_id}")
        print(f"Status: {detail.run.status.value} | Outcome: {detail.outcome.value}")
        print(f"Game Tape status: {detail.game_tape.status.value}")
        _print_run_lineage(detail.execution)
        print_run_completion(detail)
    return 0


def _tape(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # Use the already-owned FleetRunDetail Game Tape, not a second journal
    # replay, event interpretation, status reducer or output store.
    tape = _artifact_readback_detail(runtime, args).game_tape
    if args.as_json:
        _print_json(tape.model_dump(mode="json"))
    else:
        print(f"Fleet Run ID: {tape.fleet_run_id}")
        print(f"Game Tape status: {tape.status.value}")
        print(f"Journal revision: {tape.journal_revision}")
        print_pi_session_readback(tape.pi_session)
        if tape.parallel_agent_work is not None:
            observation = tape.parallel_agent_work
            print(f"Parallel work {observation.work.intent.work_id}")
            print(
                f"  {len(observation.publications)} note publications and "
                f"{len(observation.deliveries)} delivery observations"
            )
        for line in configuration_summary(tape.configuration):
            print(line)
        if tape.why_not is not None:
            print(f"Failure: {tape.why_not.code} stage={tape.why_not.stage}")
            print(tape.why_not.message)
            print(f"Next action: {tape.why_not.safe_next_action}")
        for repo in tape.repositories:
            print(f"Repository: {repo.repository.name} ({repo.repository_execution_id})")
            for step in repo.steps:
                print(
                    f"  {step.order}: {step.step_id} [{step.status.value}] "
                    f"({step.step_execution_id})"
                )
                if step.reason is not None:
                    print(f"    Recorded reason: {step.reason}")
        print(
            "For durable output evidence use 'runs outputs'; for transient bytes use 'runs logs'."
        )
        _print_artifact_observation(tape)
    return 0


def _steps(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # Transport the *original* step and repository objects, including their
    # stable execution IDs and already projected reason/why/evidence. Do not
    # reconstruct status, progress, or failure links from events.
    tape = runtime.runs.get(args.fleet_run_id).game_tape
    result = {
        "schema": "oh-goon.plan-run-steps/v1",
        "fleet_run_id": tape.fleet_run_id,
        "issue_focus": [focus.model_dump(mode="json") for focus in tape.issue_focus],
        "repositories": [
            {
                "repository_execution_id": repo.repository_execution_id,
                "repository": repo.repository.model_dump(mode="json"),
                "status": repo.status.value,
                "steps": [step.model_dump(mode="json") for step in repo.steps],
            }
            for repo in tape.repositories
        ],
    }
    if args.as_json:
        _print_json(result)
    else:
        print(f"Fleet Run ID: {tape.fleet_run_id}")
        for repo in tape.repositories:
            print(f"Repository: {repo.repository.name} ({repo.repository_execution_id})")
            for step in repo.steps:
                print(
                    f"  {step.order}: {step.step_id} [{step.status.value}] "
                    f"({step.step_execution_id})"
                )
        if tape.issue_focus:
            print("Original issue focus is available with --json or 'runs tape'.")
    return 0


def _outputs(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    # All output/artifact/evidence objects come verbatim from the same Game Tape
    # projection. Raw process output is transient and stays with runs logs.
    tape = _artifact_readback_detail(runtime, args).game_tape
    repositories: list[dict[str, Any]] = []
    for repo in tape.repositories:
        steps: list[dict[str, Any]] = []
        for step in repo.steps:
            steps.append(
                {
                    "step_execution_id": step.step_execution_id,
                    "step_id": step.step_id,
                    "output_names": list(step.output_names),
                    "outputs": [item.model_dump(mode="json") for item in step.outputs],
                    "artifacts": [item.model_dump(mode="json") for item in step.artifacts],
                    "stdout_evidence": (
                        step.stdout_evidence.model_dump(mode="json")
                        if step.stdout_evidence is not None
                        else None
                    ),
                    "stderr_evidence": (
                        step.stderr_evidence.model_dump(mode="json")
                        if step.stderr_evidence is not None
                        else None
                    ),
                }
            )
        repositories.append(
            {
                "repository_execution_id": repo.repository_execution_id,
                "repository": repo.repository.model_dump(mode="json"),
                "steps": steps,
            }
        )
    result = {
        "schema": "oh-goon.plan-run-outputs/v1",
        "fleet_run_id": tape.fleet_run_id,
        "repositories": repositories,
        **_pi_session_field(tape),
        "artifact_observation": (
            tape.artifact_observation.model_dump(mode="json")
            if tape.artifact_observation is not None
            else None
        ),
    }
    if args.as_json:
        _print_json(result)
    else:
        print(f"Fleet Run ID: {tape.fleet_run_id}")
        print_pi_session_readback(tape.pi_session)
        for repository_output in repositories:
            print(
                f"Repository: {repository_output['repository']['name']} ({repository_output['repository_execution_id']})"
            )
            for step_output in repository_output["steps"]:
                print(
                    f"  {step_output['step_id']} ({step_output['step_execution_id']}): "
                    f"{len(step_output['outputs'])} published outputs, "
                    f"{len(step_output['artifacts'])} artifacts"
                )
        print("Evidence metadata only; raw output uses 'runs logs' when available.")
        _print_artifact_observation(tape)
    return 0


# Presentation-only readback inventory for independent agents.  These are
# argv tokens, never shell scripts or instructions to retry/re-execute work.
# All destinations are the existing read-only Plan CLI views; consumers still
# decide which evidence to inspect and the original owner decides its meaning.
_READBACK_EVIDENCE_KINDS = (
    ("show", "durable_run_projection"),
    ("events", "durable_journal"),
    ("tape", "durable_game_tape_projection"),
    ("steps", "durable_game_tape_projection"),
    ("outputs", "durable_game_tape_projection"),
    ("logs", "transient_live_output"),
)


def _readback_references(fleet_run_id: str) -> dict[str, dict[str, object]]:
    """Render navigable original views without classifying the Run or logs."""
    views: dict[str, dict[str, object]] = {}
    for command, evidence_kind in _READBACK_EVIDENCE_KINDS:
        argv = ["oh-goon", "runs", command, fleet_run_id]
        item: dict[str, object] = {"argv": argv, "evidence_kind": evidence_kind}
        if command == "events":
            argv.extend(("--after", "0", "--limit", "100"))
            item["resume_cursor_field"] = "next_sequence"
            item["has_more_field"] = "has_more"
        if command == "logs":
            argv.extend(("--after", "0"))
            item["availability"] = "not_checked"
        argv.append("--json")
        views[command] = item
    return views


def run_handoff_projection(detail: FleetRunDetail) -> dict[str, Any]:
    """Project ONE supplied canonical read cut; retain uncertainty and omission facts."""
    tape = detail.game_tape
    return {
        "schema": "oh-goon.plan-run-handoff/v1",
        "feedback": detail.feedback.model_dump(mode="json", by_alias=True),
        "fleet_run_id": detail.run.fleet_run_id,
        **_recorded_run_lineage(detail.execution),
        **_pi_session_field(tape),
        "journal_revision": detail.journal_revision,
        "artifact_observation": (
            tape.artifact_observation.model_dump(mode="json")
            if tape.artifact_observation is not None
            else None
        ),
        "campaign_journal": detail.campaign_journal.model_dump(mode="json")
        if detail.campaign_journal is not None
        else None,
        "plan_id": tape.plan_id,
        "status": detail.run.status.value,
        "outcome": detail.outcome.value,
        "game_tape_status": tape.status.value,
        "progress": detail.run.progress.model_dump(mode="json"),
        "receipt": tape.receipt.model_dump(mode="json"),
        "summary": tape.summary.model_dump(mode="json"),
        "issue_count": tape.issue_count,
        "issue_focus": [item.model_dump(mode="json") for item in tape.issue_focus],
        "hidden_issue_count": tape.hidden_issue_count,
        "why_not": tape.why_not.model_dump(mode="json") if tape.why_not is not None else None,
        # Durable failure identity for consumers that need it without
        # raw transient output: failed/cancelled steps with recorded
        # exit codes and reasons, projected once here.
        "failed_steps": [
            {
                "step_id": step.step_id,
                "status": step.status.value,
                "exit_code": step.exit_code,
                "reason": (
                    step.failure.reason_code if getattr(step, "failure", None) is not None else None
                ),
            }
            for repository in tape.repositories
            for step in repository.steps
            if step.status.value in {"FAILED", "CANCELLED"}
        ],
        "enforcer_receipt_available": tape.enforcer_receipt_available,
        "observability": tape.observability.model_dump(mode="json"),
        # Navigation references carry no recommendation, diagnosis or retry
        # permission.  The Fleet Run ID remains one argv element even if the
        # caller chooses a shell-sensitive literal ID.
        "readback": _readback_references(detail.run.fleet_run_id),
        **handoff_evidence(detail),
        "supporting_diagnostics": {
            "path_readback_argv": ["oh-goon", "local-state", "diagnostics-path"],
            "correlate_fleet_run_id": detail.run.fleet_run_id,
            "availability": "not_checked; bounded rotation or storage failure may remove supporting output",
            "authority": "supporting controller diagnostics; no Run outcome, permission or cleanup authority",
        },
        "native_payload_retention": "Only native observations from accepted Step results are projected; cancelled/interrupted work without such a result has unavailable journal payload. Cancellation receipts retain physical settlement and cleanup evidence. Supporting diagnostics may retain earlier visible output.",
        "record_authority": "Original journal/Game Tape facts; native summaries remain untrusted claims",
        "remaining_work": "Not independently inferred; inspect canonical Step statuses, why_not and explicitly unverified claims",
    }


def _handoff(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Read the original Run once; render its reusable non-authorizing handoff."""
    detail = _artifact_readback_detail(runtime, args)
    result = run_handoff_projection(detail)
    if args.as_json:
        _print_json(result)
    else:
        print(f"Fleet Run ID: {result['fleet_run_id']}")
        print(f"Plan ID: {result['plan_id'] or 'unknown'}")
        print(f"Status: {result['status']} | Outcome: {result['outcome']}")
        print(f"Game Tape status: {result['game_tape_status']}")
        _print_run_lineage(detail.execution)
        print_pi_session_readback(detail.game_tape.pi_session)
        print(
            f"Issues: {result['issue_count']} (displayed: {len(result['issue_focus'])}, "
            f"hidden: {result['hidden_issue_count']})"
        )
        for focus in result["issue_focus"]:
            identity = focus["step_execution_id"] or focus["repository_execution_id"] or "run"
            print(f"  {focus['scope']}: {identity} | {focus['code'] or 'no code'}")
        if result["why_not"] is not None:
            print(f"Original guidance: {result['why_not']['safe_next_action']}")
        print(
            "Inspect exact evidence using the structured readback argv references "
            "from --json; raw logs may be unavailable."
        )
        _print_artifact_observation(detail.game_tape)
    return 0


def _print_campaign_operator(operator: dict[str, Any]) -> None:
    def seconds(name: str) -> str:
        value = operator[name]
        return "unknown" if value is None else f"{value:.1f}s"

    print(
        f"State: {operator['state']} | revision {operator['revision']} | cleanup {operator['cleanup']}"
    )
    if operator["active_run_id"]:
        print(f"Active Run: {operator['active_run_id']}")
    if operator["goal_summary"]:
        print(f"Goal: {json.dumps(operator['goal_summary'])}")
    elif operator["goal_sha256"]:
        print(f"Goal SHA-256: {operator['goal_sha256']}")
    if operator["last_milestone"]:
        print(f"Last milestone: {json.dumps(operator['last_milestone'])}")
    if operator["last_gain_age_seconds"] is not None:
        print(f"Last measured gain: {seconds('last_gain_age_seconds')} ago")
    print(
        f"Time: {seconds('elapsed_seconds')} elapsed | {seconds('active_seconds')} active | "
        f"{seconds('waiting_seconds')} waiting | {seconds('unknown_seconds')} unclassified"
    )
    print(f"Remaining: {operator['remaining_runs']} Runs | {seconds('remaining_seconds')}")
    if operator["current_provider"]:
        print(f"Provider: {operator['current_provider']}")
    if operator["switch_reason"]:
        print(f"Switch reason: {json.dumps(operator['switch_reason'])}")
    if operator["final_candidate"]:
        print(f"Final candidate: {operator['final_candidate']}")
    if operator["allowed_actions"]:
        print(f"Available controls: {', '.join(operator['allowed_actions'])}")
        print(
            "Review --operator-only --json for the revision and authority token before using runs campaign-control."
        )
    print(f"Next action: {operator['next_safe_action'].replace('_', ' ')}")


def _campaign(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    result = runtime.runs.agent_campaign(args.fleet_run_id)
    controller = result["controller_result"]
    if args.operator_only and args.as_json:
        # Retain the complete original authority even when cumulative Run
        # history exceeds the CLI JSON bound. Never truncate the scope.
        _print_json(
            {
                "schema": "oh-goon.campaign-operator/v1",
                "campaign_id": result["campaign_id"],
                "journal_revision": result["journal_revision"],
                "result": result["result"],
                "intent": result["intent"],
                "operator": result.get("operator"),
                "stop_reason": controller["stop_reason"],
                "message": controller.get("message"),
            }
        )
        return 0
    if args.as_json:
        _print_json(result)
    else:
        print(f"Campaign: {result['campaign_id']}")
        print(f"Result: {result['result']}")
        if operator := result.get("operator"):
            _print_campaign_operator(operator)
        if controller["stop_reason"]:
            print(f"Stop reason: {controller['stop_reason']}")
            if controller.get("message"):
                print(f"Campaign message: {json.dumps(controller['message'])}")
        if args.operator_only:
            if intent := result["intent"]:
                print(f"Repository: {intent['repository_id']}")
                print(f"Write roots: {json.dumps(intent['write_roots'])}")
                print(f"Original budget: {json.dumps(intent['budget'])}")
                print(f"Maximum Runs: {intent['maximum_runs']} | deadline {intent['deadline_at']}")
                if goal := intent.get("goal"):
                    print(f"Goal policy: {json.dumps(goal['policy'])}")
                if providers := intent.get("provider_labels"):
                    print(f"Provider order: {json.dumps(providers)}")
            else:
                print("Original campaign intent unavailable.")
            return 0
        for run in result["runs"]:
            print(
                f"  {run['phase']} pass {run['review_pass']}: "
                f"{run['fleet_run_id']} | {run['status']} / {run['outcome']}"
            )
        print(f"Reviews: {len(result['reviews'])} | Findings: {len(result['findings'])}")
        for reason in result["incomplete_reasons"]:
            print(f"Incomplete: {reason}")
        print(
            "Use --json for source-bound findings, adjudications and native verification results."
        )
    return 0


def _repair_recovery(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    inspection = runtime.plans.inspect_repair_recovery(args.fleet_run_id)
    if args.as_json:
        _print_json(
            {
                "schema": "oh-goon.repair-recovery/v1",
                "campaign_id": args.fleet_run_id,
                "action": inspection.action,
                "reason": inspection.reason,
                "next_phase": inspection.next_phase,
                "remaining_runs": inspection.remaining_runs,
            }
        )
    else:
        print(f"Campaign {args.fleet_run_id} | recovery action {inspection.action}")
        print(
            f"Next phase {inspection.next_phase or 'none'} | remaining Runs {inspection.remaining_runs}"
        )
        if inspection.reason:
            print(inspection.reason)
        print("Read-only inspection. No work was started.")
    return 0


def _feedback(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Render the same bounded observation returned by the original Run API."""
    feedback = runtime.runs.get(args.fleet_run_id).feedback
    if args.as_json:
        _print_json(feedback.model_dump(mode="json", by_alias=True))
    else:
        print(f"Fleet Run ID: {feedback.fleet_run_id or '[omitted; inspect recorded identity]'}")
        print(f"Status: {feedback.status} | Outcome: {feedback.outcome}")
        print(f"Diagnostic: {feedback.diagnostic.classification} ({feedback.diagnostic.reason})")
        for step in feedback.steps:
            for attempt in (*step.attempts, step.cancellation):
                if attempt is None or attempt.provider_failure is None:
                    continue
                failure = attempt.provider_failure
                label = (
                    f"attempt {attempt.attempt}" if attempt.attempt is not None else "cancellation"
                )
                status = f" · HTTP {failure.http_status}" if failure.http_status is not None else ""
                code = f" · {failure.rejection_code}" if failure.rejection_code else ""
                multiple = " · multiple requests" if failure.multiple_requests else ""
                print(
                    f"  {step.step_id} {label} · {failure.origin} · {failure.kind}{status}{code}"
                    f" · {failure.stage} · {failure.acceptance}{multiple}"
                    f" · tool effects {failure.tool_effects} · cleanup {step.settlement.cleanup}"
                )
        for control in feedback.controls.controls:
            print(f"  {control.action}: {control.state} | {control.reason}")
        print("Read-only context; fresh resolution and admission remain required.")
    return 0


def _liveness(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Present the canonical Game Tape liveness projection.

    All interpretation lives in `core.game_tape_liveness`; this
    handler only collects Journal events, supplies the native
    process probe, and renders the result. Read-only; never
    terminalizes a Run.
    """
    from datetime import UTC, datetime

    from oh_goon.core.game_tape_liveness import project_game_tape_liveness
    from oh_goon.runtime.process_group import LocalProcessLivenessProbe

    page = runtime.runs.history(limit=getattr(args, "limit", 100))
    observations = []
    for item in page.items:
        run = item.run
        if run.status.terminal:
            continue
        after = 0
        collected: list[dict[str, Any]] = []
        while True:
            batch = runtime.runs.events(run.fleet_run_id, after=after, limit=100)
            collected.extend(batch.model_dump(mode="json")["events"])
            if not batch.has_more or batch.next_sequence <= after:
                break
            after = batch.next_sequence
        observations.append(
            project_game_tape_liveness(
                collected,
                fleet_run_id=run.fleet_run_id,
                lifecycle_state=run.status.value,
                terminal=False,
                probe=LocalProcessLivenessProbe(),
                observed_at=datetime.now(UTC),
            )
        )
    escalations = [o for o in observations if o.escalate]
    if args.as_json:
        _print_json(
            {
                "schema": "oh-goon.run-liveness/v1",
                "active_runs": len(observations),
                "escalations": len(escalations),
                "unverifiable": sum(1 for o in observations if o.assessment == "unverifiable"),
                "runs": [o.model_dump(mode="json") for o in observations],
            }
        )
    else:
        for observation in observations:
            print(
                f"{observation.fleet_run_id} {observation.lifecycle_state} {observation.assessment}"
                f" last_event={observation.last_event_sequence} ({observation.last_event_type})"
            )
        if escalations:
            print(f"{len(escalations)} execution owner(s) lost; reconciliation required.")
        elif not observations:
            print("No active Runs.")
    return 2 if escalations else 0


def run_reconcile_command(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Reconcile one abandoned Run through the existing custody owner.

    This never terminalizes directly: `recover_worker_exit` refuses
    live custody, requires a dead worker and process quiescence,
    and records RECONCILIATION_* journal events before any
    settlement. A refusal leaves the Run explicitly unresolved.
    """
    try:
        runtime.recovery.recover_worker_exit(args.fleet_run_id)
    except Exception as exc:  # custody refusal, busy, or invalid scope
        print(f"Reconciliation refused for {args.fleet_run_id}: {type(exc).__name__}: {exc}")
        return 2
    detail = runtime.runs.get(args.fleet_run_id)
    print(f"Reconciled {args.fleet_run_id}: {detail.run.status.value}")
    # Settling the Run does not clear uncertain effects: report any
    # remaining quarantines so admission blocks stay explainable.
    try:
        quarantines = runtime.recovery.status().effect_quarantines
    except Exception:
        quarantines = ()
    for quarantine in quarantines:
        print(
            f"Unresolved effect quarantine {quarantine.operation_id} "
            f"({quarantine.status.value}); inspect with 'oh-goon dev effect-quarantines'"
        )
    return 0 if detail.run.status.terminal else 2


_READ_COMMANDS = {
    "liveness": _liveness,
    "list": _history,
    "show": _status,
    "explain": _explain,
    "status": _status,
    "events": _events,
    "timeline": _timeline,
    "logs": _logs,
    "tape": _tape,
    "steps": _steps,
    "outputs": _outputs,
    "handoff": _handoff,
    "feedback": _feedback,
    "campaign": _campaign,
    "repair-recovery": _repair_recovery,
}


def run_plan_readback(runtime: ApplicationRuntime, args: argparse.Namespace) -> int:
    """Dispatch presentation only; do not interpret Run truth or start work."""
    try:
        command = args.runs_command if args.command == "runs" else args.plan_command
        if command in ("logs", "timeline") and getattr(args, "follow", False) and args.as_json:
            raise InvalidRequest(
                "--follow cannot be combined with --json; read bounded JSON snapshots with --after "
                "and the original next_sequence cursor"
            )
        _select_last_run(runtime, args)
        return _READ_COMMANDS[command](runtime, args)
    except (FleetDomainError, OSError) as exc:
        unavailable = isinstance(exc, (RunNotFound, OSError))
        code = type(exc).code if isinstance(exc, FleetDomainError) else "RUN_READ_UNAVAILABLE"
        message = (
            "Requested Run evidence is unavailable in this state root."
            if unavailable
            else "The Run readback request was refused."
        )
        action = (
            "Use runs list in the selected state root and select an exact Run ID, or both exact "
            "--repository-id and --plan-id for --last. Preserve retained state; this read grants "
            "no repair, cancellation or replay authority. For logs, read bounded JSON snapshots "
            "with --after or use text --follow while the original owner is active."
        )
        if args.as_json:
            _print_json(
                {
                    "schema": "oh-goon.plan-run-read-error/v1",
                    "fleet_run_id": getattr(args, "fleet_run_id", None),
                    "status": "error",
                    "code": code,
                    "message": message,
                    "safe_next_action": action,
                }
            )
        else:
            print(f"Run readback refused: {code}")
            print(action)
        return 3 if unavailable else 2
