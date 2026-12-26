from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import ValidationError

from oh_goon.core.models.pytest_selection import StructuredPytestMember
from oh_goon.runtime.execution.executed_membership_identity import (
    executed_verification_membership_identity,
)
from oh_goon.runtime.execution.shard_models import (
    ShardExecutionContext,
    ShardExecutionReport,
    ShardResult,
    physical_attempt_identity,
)


@dataclass(frozen=True, slots=True)
class VerificationExecutionCoverage:
    attempted: tuple[str, ...]
    resumed: tuple[str, ...]
    completed: tuple[str, ...]
    missing: tuple[str, ...]
    duplicates: tuple[str, ...]
    extras: tuple[str, ...]
    lineage: tuple[dict[str, object], ...]
    terminal_success: bool


def _walk_results(results: tuple[ShardResult, ...]) -> tuple[ShardResult, ...]:
    rows: list[ShardResult] = []

    def visit(result: ShardResult) -> None:
        rows.append(result)
        for child in result.children:
            visit(child)

    for result in results:
        visit(result)
    return tuple(rows)


def _attempt_payload(result: ShardResult) -> list[dict[str, object]]:
    return [
        {
            "attempt_identity": attempt.attempt_identity,
            "attempt": attempt.attempt,
            "status": attempt.status,
            "retry_admitted": attempt.retry_admitted,
            "retry_reason": attempt.retry_reason,
        }
        for attempt in result.attempts
    ]


def _lineage_row(result: ShardResult) -> dict[str, object]:
    return {
        "shard_id": result.shard_id,
        "described_work_identity": result.described_work_identity,
        "work_identity": result.work_identity,
        "parent_work_identity": result.parent_work_identity,
        "refinement_depth": result.refinement_depth,
        "members": list(result.members),
        "pytest_projection_identities": [
            member.projection_identity for member in result.pytest_members
        ],
        "status": result.status,
        "resumed": result.resumed,
        "attempts": _attempt_payload(result),
    }


def _require_passing_attempts(result: ShardResult) -> None:
    """Check the recorded attempts without making a new retry or resume decision."""
    if result.status == "RESUMED_PASS" or (result.children and result.resumed is True):
        if result.resumed is not True or result.attempts:
            raise ValueError("resumed work requires reuse without a fresh attempt")
        return
    if result.resumed is not False or not result.attempts:
        raise ValueError("fresh work requires its own execution attempts")
    for number, attempt in enumerate(result.attempts, start=1):
        if (
            attempt.physical_work_identity != result.work_identity
            or type(attempt.attempt) is not int
            or attempt.attempt != number
        ):
            raise ValueError("passing shard has an inconsistent physical attempt sequence")
        if number < len(result.attempts):
            if (
                attempt.retry_admitted is not True
                or not isinstance(attempt.retry_reason, str)
                or not attempt.retry_reason.strip()
                or attempt.status not in {"FAIL", "TIMEOUT", "ENVIRONMENT_BLOCKED"}
                or (attempt.returncode is not None and type(attempt.returncode) is not int)
                or attempt.returncode == 0
                or (attempt.status == "TIMEOUT" and attempt.returncode is not None)
                or (attempt.status == "FAIL" and attempt.returncode is None)
            ):
                raise ValueError("passing shard has an inconsistent retry history")
        elif result.children:
            if (
                attempt.status != "TIMEOUT"
                or attempt.returncode is not None
                or attempt.retry_admitted is not False
                or attempt.retry_reason is not None
            ):
                raise ValueError("fresh refinement requires a terminal timeout")
        elif (
            attempt.status != "PASS"
            or type(attempt.returncode) is not int
            or attempt.returncode != 0
            or attempt.retry_admitted is not False
            or attempt.retry_reason is not None
        ):
            raise ValueError("passing shard requires a terminal zero-exit pass")


def _require_successful_lineage(
    report: ShardExecutionReport, walked: tuple[ShardResult, ...]
) -> None:
    """Check the canonical evidence and its relationship to the admitted work."""
    try:
        report.canonical_evidence()
    except ValidationError:
        raise ValueError("execution report has invalid canonical evidence") from None
    context = ShardExecutionContext(
        runner_toolchain_identity=report.runner_toolchain_identity,
        dependency_identity=report.dependency_identity,
        environment_identity=report.environment_identity,
        execution_contract_version=report.execution_contract_version,
    )
    if report.execution_context_identity != context.context_identity:
        raise ValueError("execution report differs from its recorded context")
    if (
        tuple(member for root in report.results for member in root.members)
        != report.selected_test_nodes
    ):
        raise ValueError("verification roots disagree with admitted member order")
    for root in report.results:
        if (
            root.parent_work_identity is not None
            or root.refinement_depth != 0
            or root.described_work_identity != root.work_identity
        ):
            raise ValueError("verification root has inconsistent work lineage")

    work_ids: set[str] = set()
    shard_ids: set[str] = set()
    for result in walked:
        if not result.shard_id.strip() or result.shard_id in shard_ids:
            raise ValueError("verification shards must have distinct nonblank identifiers")
        shard_ids.add(result.shard_id)
        if result.work_identity in work_ids:
            raise ValueError("verification work must have a distinct identity")
        work_ids.add(result.work_identity)
        for attempt in result.attempts:
            if attempt.attempt_identity != physical_attempt_identity(
                plan=report,
                context_identity=report.execution_context_identity,
                shard=result,
                attempt=attempt.attempt,
            ):
                raise ValueError("verification attempt identity disagrees with its work")
        if type(result.isolated_process) is not bool:
            raise ValueError("verification work requires a boolean process isolation setting")
        if not result.members or type(result.refinement_depth) is not int:
            raise ValueError("verification work requires members and an integer depth")
        if not result.children:
            continue
        _require_passing_attempts(result)
        if len(result.children) != 2 or result.members != tuple(
            member for child in result.children for member in child.members
        ):
            raise ValueError("refined results disagree with their parent membership")
        for child in result.children:
            if (
                child.parent_work_identity != result.work_identity
                or child.described_work_identity != result.described_work_identity
                or child.refinement_depth != result.refinement_depth + 1
                or child.isolated_process != result.isolated_process
            ):
                raise ValueError("refined work is inconsistent with its parent")


def build_execution_coverage(
    selected: Mapping[str, StructuredPytestMember],
    report: ShardExecutionReport,
) -> VerificationExecutionCoverage:
    walked = _walk_results(report.results)
    attempted = tuple(
        sorted({member for result in walked if result.attempts for member in result.members})
    )
    # A resumed refinement restores the split. Only resumed leaves reused results.
    leaves = tuple(result for result in walked if not result.children)
    for leaf in leaves:
        if leaf.passed:
            _require_passing_attempts(leaf)
    resumed = tuple(sorted({member for leaf in leaves if leaf.resumed for member in leaf.members}))
    completed_raw = tuple(member for leaf in leaves if leaf.passed for member in leaf.members)
    counts: dict[str, int] = {}
    for member in completed_raw:
        counts[member] = counts.get(member, 0) + 1
    selected_set, completed_set = set(selected), set(completed_raw)
    observed_set = {
        member
        for result in walked
        if result.attempts or result.resumed
        for member in result.members
    }
    missing = tuple(sorted(selected_set - completed_set))
    extras = tuple(sorted(observed_set - selected_set))
    duplicates = tuple(sorted(member for member, count in counts.items() if count > 1))
    # A partial report can be accurate. Check its summary against the actual passing
    # leaves before projecting any terminal membership onto the admitted selection.
    completed = tuple(sorted(completed_raw))
    complete = not duplicates and selected_set == completed_set
    if (
        report.actual_executed_members != completed
        or report.actual_executed_membership_identity
        != executed_verification_membership_identity(completed)
        or report.membership_complete is not complete
    ):
        raise ValueError("execution report membership disagrees with terminal results")
    success = report.passed and not missing and not extras and not duplicates
    if success:
        _require_successful_lineage(report, walked)
        # A selector string alone cannot establish the original producer member.
        for result in walked:
            if len(result.members) != len(result.pytest_members) or any(
                selected.get(selector) != member
                for selector, member in zip(result.members, result.pytest_members, strict=True)
            ):
                raise ValueError("execution result differs from the admitted pytest projection")
    return VerificationExecutionCoverage(
        attempted=attempted,
        resumed=resumed,
        completed=completed,
        missing=missing,
        duplicates=duplicates,
        extras=extras,
        lineage=tuple(_lineage_row(result) for result in walked),
        terminal_success=success,
    )
