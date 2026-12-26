from __future__ import annotations

from dataclasses import replace
from typing import cast

import pytest

pytest.importorskip("hashmarks")

from hashmarks.verification_selection import (
    verification_member,
    verification_membership,
)
from tests.hashmarks_test_support import (
    TEST_HASHMARKS_ARTIFACT_IDENTITY,
    TEST_HASHMARKS_PRODUCER_IMPLEMENTATION_IDENTITY,
    TEST_HASHMARKS_VERSION,
)

from oh_goon.core.models.pytest_selection import StructuredPytestMember
from oh_goon.integrations.hashmarks import (
    VerifiedHashmarksVerificationSelection,
)
from oh_goon.repository_tooling.hashmarks_verification_execution import (
    VerificationExecutionGroupingPolicy,
    build_verification_execution_plan,
    build_verification_execution_receipt,
)
from oh_goon.runtime.execution._shard_refinement import refine_children
from oh_goon.runtime.execution.shard_models import (
    ExecutionStatus,
    ShardAttemptEvidence,
    ShardExecutionContext,
    ShardExecutionPlan,
    ShardExecutionReport,
    ShardResult,
    ShardRetryPolicy,
    ShardWork,
    build_execution_report,
    execution_policy_identity,
    physical_attempt_identity,
)

pytestmark = pytest.mark.dependency_complete
_TIMEOUT_RETRY = ShardRetryPolicy(
    max_attempts=2, retry_timeouts=True, reason="bounded retry", delays_seconds=(0,)
)


def _sha(char: str) -> str:
    return "sha256:" + char * 64


def _selection(count: int = 5) -> VerifiedHashmarksVerificationSelection:
    native = verification_membership(
        [
            verification_member("tests/test_x.py", test_symbol=f"test_{index}")
            for index in range(count)
        ]
    )
    raw_members = native["members"]
    assert isinstance(raw_members, list)
    members = []
    for row in raw_members:
        assert isinstance(row, dict)
        members.append(
            StructuredPytestMember(
                path=str(row["path"]),
                test_symbol=str(row["test_symbol"])
                if row["test_symbol"] is not None
                else None,
                member_id=str(row["member_id"]),
            )
        )
    return VerifiedHashmarksVerificationSelection(
        producer_version=TEST_HASHMARKS_VERSION,
        producer_artifact_identity=TEST_HASHMARKS_ARTIFACT_IDENTITY,
        producer_implementation_identity=TEST_HASHMARKS_PRODUCER_IMPLEMENTATION_IDENTITY,
        repository_identity="git-tree:abc",
        source_identity=_sha("d"),
        repository_provenance_identity=_sha("e"),
        membership_identity=str(native["membership_identity"]),
        producer_contract_identity=_sha("f"),
        codemap_generation=9,
        identity_generation=4,
        evidence_hashes=(("verification", _sha("a")),),
        members=tuple(members),
    )


def _context() -> ShardExecutionContext:
    return ShardExecutionContext(_sha("1"), _sha("2"), _sha("3"))


def _attempt(
    plan: ShardExecutionPlan, work: ShardWork, number: int = 1, *, retry: bool = False
) -> ShardAttemptEvidence:
    return ShardAttemptEvidence(
        attempt_identity=physical_attempt_identity(
            plan=plan,
            context_identity=_context().context_identity,
            shard=work,
            attempt=number,
        ),
        physical_work_identity=work.work_identity,
        attempt=number,
        status="PASS" if not retry else "TIMEOUT",
        returncode=0 if not retry else None,
        duration_ms=1,
        stdout_tail="",
        stderr_tail="",
        retry_admitted=retry,
        retry_reason="bounded retry" if retry else None,
    )


def test_oh_goon_owns_batch_grouping_not_hashmarks() -> None:
    selection = _selection(5)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(2),
    )
    assert [shard.members for shard in plan.shards] == [
        selection.selected_test_nodes[:2],
        selection.selected_test_nodes[2:4],
        selection.selected_test_nodes[4:],
    ]
    assert plan.selected_membership_identity == selection.membership_identity
    assert plan.source_schema == "hashmarks.downstream-verification-contract.v2"


def test_execution_plan_references_admitted_repository_provenance_without_recomputing() -> (
    None
):
    selection = _selection(2)
    admitted_repository_provenance = selection.repository_provenance_identity
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )

    assert plan.repository_evidence_identity == admitted_repository_provenance
    assert (
        plan.verification_selection_evidence_identity == admitted_repository_provenance
    )
    assert plan.producer_repository_generation == selection.codemap_generation
    assert plan.producer_identity_generation == selection.identity_generation
    assert plan.producer_evidence_hashes == selection.evidence_hashes
    assert plan.selected_membership_identity == selection.membership_identity
    assert plan.verification_revision_identity == selection.source_identity
    assert plan.producer_artifact_identity == selection.producer_artifact_identity
    assert (
        plan.producer_implementation_identity
        == selection.producer_implementation_identity
    )
    assert plan.producer_contract_identity == selection.producer_contract_identity


@pytest.fixture(scope="module")
def retry_report() -> tuple[
    VerifiedHashmarksVerificationSelection, ShardExecutionReport
]:
    selection = _selection(2)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    results = tuple(
        ShardResult(
            shard_id=shard.shard_id,
            described_work_identity=shard.work_identity,
            work_identity=shard.work_identity,
            status="PASS",
            attempts=(
                _attempt(plan, shard, 1, retry=True),
                _attempt(plan, shard, 2),
            )
            if index == 0
            else (_attempt(plan, shard),),
            members=shard.members,
            pytest_members=shard.pytest_members,
        )
        for index, shard in enumerate(plan.shards)
    )
    report = build_execution_report(
        plan=plan,
        context=_context(),
        workers=2,
        shard_timeout_seconds=90,
        suite_timeout_seconds=600,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=2,
            shard_timeout_seconds=90,
            suite_timeout_seconds=600,
            minimum_execution_window_seconds=0.05,
            retry_policy=_TIMEOUT_RETRY,
            timeout_refinement=True,
            resume=True,
        ),
        results=results,
        duration_ms=10,
    )
    return selection, report


def test_terminal_receipt_proves_exact_original_hashmarks_coverage_with_retry_lineage(
    retry_report: tuple[VerifiedHashmarksVerificationSelection, ShardExecutionReport],
) -> None:
    selection, report = retry_report
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.schema == "oh-goon.hashmarks-verification-execution-receipt.v4"
    assert (
        receipt.repository_provenance_identity
        == selection.repository_provenance_identity
    )
    assert receipt.terminal_success is True
    assert receipt.terminal_membership_identity == selection.membership_identity
    assert receipt.selected == selection.selected_test_nodes
    assert receipt.attempted == tuple(sorted(selection.selected_test_nodes))
    assert receipt.resumed == ()
    assert receipt.completed == tuple(sorted(selection.selected_test_nodes))
    assert receipt.missing == ()
    assert receipt.duplicates == ()
    assert receipt.extras == ()
    assert receipt.retry_bisection_lineage[0]["attempts"][0]["retry_admitted"] is True  # type: ignore[index]


def test_receipt_rejects_substituted_selection_or_execution_evidence(
    retry_report: tuple[VerifiedHashmarksVerificationSelection, ShardExecutionReport],
) -> None:
    selection, report = retry_report
    assert build_verification_execution_receipt(selection, report).terminal_success
    other = _sha("8")
    first, second = report.results
    (member,) = first.pytest_members
    for changed in (
        replace(report, schema="other"),
        replace(report, execution_contract_version="other"),
        replace(report, source_schema="other"),
        replace(report, verification_revision_identity=other),
        replace(report, repository_content_identity="git-tree:other"),
        replace(report, generation_identity=other),
        replace(report, repository_evidence_identity=other),
        replace(report, verification_selection_evidence_identity=other),
        replace(report, producer_version="other"),
        replace(report, producer_artifact_identity=other),
        replace(report, producer_implementation_identity=other),
        replace(report, producer_contract_identity=other),
        replace(report, producer_repository_generation=10),
        replace(report, producer_identity_generation=None),
        replace(report, producer_evidence_hashes=()),
        replace(report, selected_membership_identity=other),
        replace(report, selected_test_nodes=("tests/other.py",)),
        replace(report, unproven_owner_members=()),
        replace(report, actual_executed_members=("tests/other.py",)),
        replace(report, actual_executed_membership_identity=other),
        replace(report, membership_complete=False),
        replace(report, results=(second, first)),
        replace(report, results=(replace(first, shard_id=second.shard_id), second)),
        replace(report, execution_context_identity=other),
        replace(report, runner_toolchain_identity=other),
        replace(report, plan_identity=other),
        replace(
            report, results=(replace(first, described_work_identity=other), second)
        ),
        replace(report, results=(replace(first, pytest_members=()), second)),
        replace(
            report,
            results=(
                replace(first, pytest_members=(replace(member, member_id=other),)),
                second,
            ),
        ),
    ):
        with pytest.raises(ValueError):
            build_verification_execution_receipt(selection, changed)


def test_passing_leaf_requires_a_complete_retry_chain_for_its_own_work(
    retry_report: tuple[VerifiedHashmarksVerificationSelection, ShardExecutionReport],
) -> None:
    selection, report = retry_report
    assert build_verification_execution_receipt(selection, report).terminal_success
    first, second = report.results
    retry, passed = first.attempts
    for changed in (
        replace(first, attempts=()),
        replace(first, resumed=True),
        replace(first, attempts=(retry, replace(passed, attempt=3))),
        replace(first, attempts=(retry, replace(passed, attempt_identity=_sha("7")))),
        replace(first, attempts=(replace(retry, retry_reason=" "), passed)),
        replace(first, attempts=(replace(retry, retry_admitted=False), passed)),
        replace(first, attempts=(replace(retry, status="PASS", returncode=0), passed)),
        replace(first, attempts=(retry, replace(passed, status="FAIL", returncode=1))),
        replace(first, attempts=(retry, replace(passed, returncode=1))),
        replace(first, attempts=(retry, replace(passed, retry_admitted=True))),
        replace(first, attempts=second.attempts),
    ):
        with pytest.raises(ValueError):
            build_verification_execution_receipt(
                selection, replace(report, results=(changed, second))
            )


def _refined_report(
    selection: VerifiedHashmarksVerificationSelection,
    reused: frozenset[str] = frozenset(),
    *,
    restore_root: bool = False,
    retry: bool = False,
) -> ShardExecutionReport:
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(len(selection.members)),
    )

    def result(work: ShardWork) -> ShardResult:
        # A previously completed group can be reused whole after a fresh or restored split.
        completed_group = work.refinement_depth > 0 and reused.issuperset(work.members)
        children = (
            tuple(result(child) for child in refine_children(work))
            if len(work.members) > 1 and not completed_group
            else ()
        )
        # Vary the root independently. Below it, restore paths to reused leaves.
        resumed = (
            restore_root
            if work.refinement_depth == 0
            else not reused.isdisjoint(work.members)
        )
        leaf_status: ExecutionStatus = "RESUMED_PASS" if resumed else "PASS"
        attempts: tuple[ShardAttemptEvidence, ...] = ()
        if not resumed:
            if retry:
                attempts = (_attempt(plan, work, retry=True),)
            final = _attempt(plan, work, len(attempts) + 1)
            if children:
                final = replace(final, status="TIMEOUT", returncode=None)
            attempts += (final,)
        return ShardResult(
            shard_id=work.shard_id,
            described_work_identity=work.described_work_identity or work.work_identity,
            work_identity=work.work_identity,
            status="REFINED_PASS" if children else leaf_status,
            attempts=attempts,
            resumed=resumed,
            isolated_process=work.isolated_process,
            parent_work_identity=work.parent_work_identity,
            refinement_depth=work.refinement_depth,
            members=work.members,
            pytest_members=work.pytest_members,
            children=children,
        )

    return build_execution_report(
        plan=plan,
        context=_context(),
        workers=1,
        shard_timeout_seconds=90,
        suite_timeout_seconds=600,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=1,
            shard_timeout_seconds=90,
            suite_timeout_seconds=600,
            minimum_execution_window_seconds=0.05,
            retry_policy=_TIMEOUT_RETRY if retry else ShardRetryPolicy(),
            timeout_refinement=True,
            resume=True,
        ),
        results=(result(plan.shards[0]),),
        duration_ms=10,
    )


def test_bisection_children_preserve_terminal_membership_without_duplicate_coverage() -> (
    None
):
    selection = _selection(2)
    report = _refined_report(selection)
    (result,) = report.results
    left, right = result.children
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.terminal_success is True
    assert receipt.missing == receipt.duplicates == receipt.extras == ()
    assert len(receipt.retry_bisection_lineage) == 3

    # Split evidence and child pass evidence can survive independently.
    for restore_root, reused, attempted in (
        (True, left.members, right.members),
        (True, (), result.members),
        (False, result.members, result.members),
    ):
        continuation = build_verification_execution_receipt(
            selection,
            _refined_report(selection, frozenset(reused), restore_root=restore_root),
        )
        assert continuation.terminal_success
        assert continuation.resumed == tuple(sorted(reused))
        assert continuation.attempted == tuple(sorted(attempted))
        assert continuation.completed == receipt.completed

    # A complete leaf set cannot repair a contradictory parent or detached child.
    whole = replace(left, members=result.members, pytest_members=result.pytest_members)
    empty = replace(right, members=(), pytest_members=())
    detached = replace(left, parent_work_identity=right.work_identity)
    (timeout,) = result.attempts
    retried = replace(timeout, retry_admitted=True, retry_reason="bounded retry")
    for changed in (
        replace(result, members=left.members, pytest_members=left.pytest_members),
        replace(result, children=(detached, right)),
        replace(result, children=(replace(left, shard_id=right.shard_id), right)),
        replace(result, children=(replace(left, isolated_process=True), right)),
        # A malformed integer flag compares equal to False.
        replace(
            result, children=(replace(left, isolated_process=cast(bool, 0)), right)
        ),
        replace(result, children=(whole,)),
        replace(result, children=(whole, empty)),
        replace(result, parent_work_identity=right.work_identity),
        replace(result, refinement_depth=1),
        replace(result, attempts=()),
        replace(result, attempts=(replace(timeout, status="PASS", returncode=0),)),
        replace(result, attempts=(retried,)),
        replace(result, resumed=True),
    ):
        with pytest.raises(ValueError):
            build_verification_execution_receipt(
                selection, replace(report, results=(changed,))
            )


@pytest.mark.certification
@pytest.mark.no_resume
def test_refinement_receipt_requires_exact_coverage_and_connected_lineage() -> None:
    hypothesis = pytest.importorskip("hypothesis")
    st = pytest.importorskip("hypothesis.strategies")

    attempt_faults = ("duplicate attempt", "wrong attempt")

    def corrupt(split: ShardResult, fault: str) -> ShardResult:
        left, right = split.children
        if left.children:
            return replace(split, children=(corrupt(left, fault), right))
        if fault == "parent":
            left = replace(left, parent_work_identity=right.work_identity)
        elif fault == "depth":
            left = replace(left, refinement_depth=split.refinement_depth)
        elif fault == "root":
            left = replace(left, described_work_identity=right.work_identity)
        elif fault == "duplicate work":
            # Use two restored leaves so no attempt mismatch can mask the duplicate.
            left = replace(left, work_identity=right.work_identity)
        else:
            *prior, timeout = split.attempts
            if fault == "duplicate attempt":
                wrong = replace(
                    timeout, attempt_identity=left.attempts[-1].attempt_identity
                )
            else:
                wrong = replace(timeout, physical_work_identity=left.work_identity)
            return replace(split, attempts=(*prior, wrong))
        return replace(split, children=(left, right))

    def check(reuse: list[bool], restore_root: bool, retry: bool, fault: str) -> None:
        selection = _selection(len(reuse))
        selected = selection.selected_test_nodes
        # Attempt controls need both a fresh parent timeout and fresh leaf evidence.
        restore_root = restore_root and fault not in attempt_faults
        reused = frozenset(
            node
            for node, restore in zip(selected, reuse, strict=True)
            if restore and fault not in attempt_faults
        )
        if fault == "duplicate work":
            reused = frozenset(selected)
        report = _refined_report(
            selection, reused, restore_root=restore_root, retry=retry
        )
        receipt = build_verification_execution_receipt(selection, report)
        assert receipt.terminal_success
        assert receipt.terminal_membership_identity == selection.membership_identity
        assert receipt.terminal_projection_identities == tuple(
            member.projection_identity for member in selection.members
        )
        assert receipt.completed == tuple(sorted(selected))
        attempted = set(selected) - reused if restore_root else set(selected)
        assert receipt.attempted == tuple(sorted(attempted))
        assert receipt.resumed == tuple(sorted(reused))
        assert receipt.missing == receipt.duplicates == receipt.extras == ()

        (root,) = report.results
        changed = replace(report, results=(corrupt(root, fault),))
        with pytest.raises(ValueError):
            build_verification_execution_receipt(selection, changed)

    generate = hypothesis.given(
        reuse=st.lists(st.booleans(), min_size=2, max_size=8),
        restore_root=st.booleans(),
        retry=st.booleans(),
        fault=st.sampled_from(
            ("parent", "depth", "root", "duplicate work", *attempt_faults)
        ),
    )
    run = hypothesis.settings(max_examples=50, deadline=None, database=None)(
        generate(check)
    )
    run()


def test_incomplete_terminal_receipt_names_missing_member_and_never_claims_hashmarks_identity() -> (
    None
):
    selection = _selection(2)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    passed = ShardResult(
        shard_id=plan.shards[0].shard_id,
        described_work_identity=plan.shards[0].work_identity,
        work_identity=plan.shards[0].work_identity,
        status="PASS",
        attempts=(_attempt(plan, plan.shards[0]),),
        members=plan.shards[0].members,
    )
    failed = ShardResult(
        shard_id=plan.shards[1].shard_id,
        described_work_identity=plan.shards[1].work_identity,
        work_identity=plan.shards[1].work_identity,
        status="FAIL",
        attempts=(),
        members=plan.shards[1].members,
    )
    report = build_execution_report(
        plan=plan,
        context=_context(),
        workers=1,
        shard_timeout_seconds=90,
        suite_timeout_seconds=600,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=1,
            shard_timeout_seconds=90,
            suite_timeout_seconds=600,
            minimum_execution_window_seconds=0.05,
            retry_policy=ShardRetryPolicy(),
            timeout_refinement=True,
            resume=True,
        ),
        results=(passed, failed),
        duration_ms=10,
    )
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.terminal_success is False
    assert receipt.terminal_membership_identity is None
    assert receipt.missing == plan.shards[1].members
    with pytest.raises(ValueError):
        build_verification_execution_receipt(
            selection, replace(report, results=(replace(passed, attempts=()), failed))
        )
    with pytest.raises(ValueError):
        build_verification_execution_receipt(
            selection, replace(report, membership_complete=True)
        )


def test_resumed_terminal_member_is_completed_without_being_attempted() -> None:
    selection = _selection(1)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    shard = plan.shards[0]
    resumed = ShardResult(
        shard_id=shard.shard_id,
        described_work_identity=shard.work_identity,
        work_identity=shard.work_identity,
        status="RESUMED_PASS",
        attempts=(),
        resumed=True,
        members=shard.members,
        pytest_members=shard.pytest_members,
    )
    report = build_execution_report(
        plan=plan,
        context=_context(),
        workers=1,
        shard_timeout_seconds=90,
        suite_timeout_seconds=600,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=1,
            shard_timeout_seconds=90,
            suite_timeout_seconds=600,
            minimum_execution_window_seconds=0.05,
            retry_policy=ShardRetryPolicy(),
            timeout_refinement=True,
            resume=True,
        ),
        results=(resumed,),
        duration_ms=1,
    )
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.terminal_success is True
    assert receipt.attempted == ()
    assert receipt.resumed == selection.selected_test_nodes
    assert receipt.completed == selection.selected_test_nodes
    for changed in (
        replace(resumed, resumed=False),
        replace(resumed, attempts=(_attempt(plan, shard),)),
        replace(resumed, work_identity="invalid", described_work_identity="invalid"),
    ):
        with pytest.raises(ValueError):
            build_verification_execution_receipt(
                selection, replace(report, results=(changed,))
            )


def test_attempted_unselected_member_is_explicit_extra_even_when_not_completed() -> (
    None
):
    selection = _selection(1)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    shard = plan.shards[0]
    extra = "tests/test_unexpected.py::test_extra"
    result = ShardResult(
        shard_id=shard.shard_id,
        described_work_identity=shard.work_identity,
        work_identity=shard.work_identity,
        status="FAIL",
        attempts=(_attempt(plan, shard),),
        members=(extra,),
    )
    report = build_execution_report(
        plan=plan,
        context=_context(),
        workers=1,
        shard_timeout_seconds=90,
        suite_timeout_seconds=600,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=1,
            shard_timeout_seconds=90,
            suite_timeout_seconds=600,
            minimum_execution_window_seconds=0.05,
            retry_policy=ShardRetryPolicy(),
            timeout_refinement=True,
            resume=True,
        ),
        results=(result,),
        duration_ms=1,
    )
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.terminal_success is False
    assert receipt.attempted == (extra,)
    assert receipt.completed == ()
    assert receipt.missing == selection.selected_test_nodes
    assert receipt.extras == (extra,)
    assert receipt.terminal_membership_identity is None


def test_killed_or_timed_out_attempt_is_not_terminal_completion() -> None:
    selection = _selection(1)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    shard = plan.shards[0]
    timed_out = ShardResult(
        shard_id=shard.shard_id,
        described_work_identity=shard.work_identity,
        work_identity=shard.work_identity,
        status="TIMEOUT",
        attempts=(_attempt(plan, shard, retry=True),),
        members=shard.members,
    )
    report = build_execution_report(
        plan=plan,
        context=_context(),
        workers=1,
        shard_timeout_seconds=1,
        suite_timeout_seconds=2,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=1,
            shard_timeout_seconds=1,
            suite_timeout_seconds=2,
            minimum_execution_window_seconds=0.05,
            retry_policy=ShardRetryPolicy(),
            timeout_refinement=True,
            resume=True,
        ),
        results=(timed_out,),
        duration_ms=1,
    )
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.attempted == selection.selected_test_nodes
    assert receipt.resumed == ()
    assert receipt.completed == ()
    assert receipt.missing == selection.selected_test_nodes
    assert receipt.terminal_membership_identity is None
    assert receipt.terminal_success is False


def test_two_terminal_pass_coverages_are_explicit_duplicates() -> None:
    selection = _selection(1)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    shard = plan.shards[0]
    member = shard.members[0]
    results = tuple(
        ShardResult(
            shard_id=f"{shard.shard_id}-{index}",
            described_work_identity=shard.work_identity,
            work_identity=_sha(str(index + 6)),
            status="PASS",
            attempts=(
                _attempt(plan, replace(shard, work_identity=_sha(str(index + 6)))),
            ),
            members=(member,),
        )
        for index in range(2)
    )
    report = build_execution_report(
        plan=plan,
        context=_context(),
        workers=1,
        shard_timeout_seconds=90,
        suite_timeout_seconds=600,
        minimum_execution_window_seconds=0.05,
        execution_policy_identity=execution_policy_identity(
            workers=1,
            shard_timeout_seconds=90,
            suite_timeout_seconds=600,
            minimum_execution_window_seconds=0.05,
            retry_policy=ShardRetryPolicy(),
            timeout_refinement=True,
            resume=True,
        ),
        results=results,
        duration_ms=1,
    )
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.completed == (member, member)
    assert receipt.duplicates == (member,)
    assert receipt.terminal_membership_identity is None
    assert receipt.terminal_success is False


def test_grouping_policy_is_oh_goon_identity_bound_and_conserves_admitted_order() -> (
    None
):
    selection = _selection(5)
    policy = VerificationExecutionGroupingPolicy(2)
    groups = policy.group(selection.members)
    assert tuple(member for group in groups for member in group) == selection.members
    assert [len(group) for group in groups] == [2, 2, 1]
    assert policy.policy_identity.startswith("sha256:")
    assert (
        policy.policy_identity != VerificationExecutionGroupingPolicy(3).policy_identity
    )


def test_physical_grouping_changes_plan_identity_not_hashmarks_membership_identity() -> (
    None
):
    selection = _selection(5)
    one = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(1),
    )
    three = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(3),
    )
    assert one.plan_identity != three.plan_identity
    assert (
        one.selected_membership_identity
        == three.selected_membership_identity
        == selection.membership_identity
    )
    assert (
        tuple(member for shard in one.shards for member in shard.members)
        == selection.selected_test_nodes
    )
    assert (
        tuple(member for shard in three.shards for member in shard.members)
        == selection.selected_test_nodes
    )


def test_grouping_policy_rejects_nonpositive_group_capacity() -> None:
    for value in (0, -1):
        try:
            VerificationExecutionGroupingPolicy(value)
        except ValueError as exc:
            assert "max_members_per_group" in str(exc)
        else:  # pragma: no cover - defensive
            raise AssertionError("nonpositive grouping capacity was admitted")
