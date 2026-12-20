from __future__ import annotations

from dataclasses import replace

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
from oh_goon.runtime.execution.shard_models import (
    ShardAttemptEvidence,
    ShardExecutionContext,
    ShardExecutionReport,
    ShardResult,
    ShardRetryPolicy,
    build_execution_report,
    execution_policy_identity,
)

pytestmark = pytest.mark.dependency_complete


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
    work_identity: str, number: int = 1, *, retry: bool = False
) -> ShardAttemptEvidence:
    return ShardAttemptEvidence(
        attempt_identity=_sha(hex(number)[-1]),
        physical_work_identity=work_identity,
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
                _attempt(shard.work_identity, 1, retry=True),
                _attempt(shard.work_identity, 2),
            )
            if index == 0
            else (_attempt(shard.work_identity),),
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
            retry_policy=ShardRetryPolicy(
                max_attempts=2,
                retry_timeouts=True,
                reason="bounded retry",
                delays_seconds=(0,),
            ),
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


def test_bisection_children_preserve_terminal_membership_without_duplicate_coverage() -> (
    None
):
    selection = _selection(2)
    plan = build_verification_execution_plan(
        selection,
        command_prefix=("pytest",),
        grouping_policy=VerificationExecutionGroupingPolicy(2),
    )
    parent = plan.shards[0]
    children = tuple(
        ShardResult(
            shard_id=f"{parent.shard_id}-child-{index}",
            described_work_identity=parent.work_identity,
            work_identity=_sha(str(index + 4)),
            status="PASS",
            attempts=(_attempt(_sha(str(index + 4))),),
            parent_work_identity=parent.work_identity,
            refinement_depth=1,
            members=(member,),
            pytest_members=(parent.pytest_members[index],),
        )
        for index, member in enumerate(parent.members)
    )
    result = ShardResult(
        shard_id=parent.shard_id,
        described_work_identity=parent.work_identity,
        work_identity=parent.work_identity,
        status="REFINED_PASS",
        attempts=(_attempt(parent.work_identity, retry=True),),
        members=parent.members,
        pytest_members=parent.pytest_members,
        children=children,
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
        duration_ms=10,
    )
    receipt = build_verification_execution_receipt(selection, report)
    assert receipt.terminal_success is True
    assert receipt.missing == receipt.duplicates == receipt.extras == ()
    assert len(receipt.retry_bisection_lineage) == 3

    # Resuming the split does not mean every child reused a completed result.
    reused = replace(children[0], status="RESUMED_PASS", attempts=(), resumed=True)
    mixed = replace(result, attempts=(), resumed=True, children=(reused, children[1]))
    continuation = build_verification_execution_receipt(
        selection, replace(report, results=(mixed,))
    )
    assert continuation.terminal_success
    assert continuation.resumed == reused.members
    assert continuation.attempted == children[1].members

    # A complete leaf set cannot repair a contradictory parent.
    changed = replace(
        result, members=children[0].members, pytest_members=children[0].pytest_members
    )
    with pytest.raises(ValueError):
        build_verification_execution_receipt(
            selection, replace(report, results=(changed,))
        )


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
        attempts=(_attempt(plan.shards[0].work_identity),),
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
        replace(resumed, attempts=(_attempt(shard.work_identity),)),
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
        attempts=(_attempt(shard.work_identity),),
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
        attempts=(_attempt(shard.work_identity, retry=True),),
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
            attempts=(_attempt(_sha(str(index + 6))),),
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
