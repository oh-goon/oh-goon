from __future__ import annotations

from types import SimpleNamespace

from oh_goon.services.repository_effect_execution import RepositoryEffectExecution


def test_interruption_commits_partial_before_settling():
    order: list[str] = []
    report = SimpleNamespace(marker="partial-report")
    partial = SimpleNamespace(report=report)

    executor = RepositoryEffectExecution.__new__(RepositoryEffectExecution)
    executor._journal = SimpleNamespace(
        commit_operation_in=lambda connection, r: order.append(f"commit:{r.marker}")
    )
    executor._settlement = SimpleNamespace(
        settle_interruption_evidence_in=lambda connection, operation_id, *, unknown_note: (
            order.append("settle"),
            SimpleNamespace(disposition="indeterminate"),
        )[1],
        interruption_evidence_matches=lambda expected: True,
    )

    class Session:
        def mutate(self, fn):
            return fn(None)

        def finish(self, fn):
            return fn(None)

    error = RuntimeError("cancelled")
    error.__dict__["partial_operation_execution"] = partial

    executor._record_interruption(
        Session(), "op-1", error=error, close_execution=False
    )

    assert order == ["commit:partial-report", "settle"]


def test_interruption_settles_when_partial_commit_fails():
    order: list[str] = []
    executor = RepositoryEffectExecution.__new__(RepositoryEffectExecution)

    def failing_commit(connection, report):
        order.append("commit-attempt")
        raise RuntimeError("projection rejected cancelled run")

    executor._journal = SimpleNamespace(commit_operation_in=failing_commit)
    executor._settlement = SimpleNamespace(
        settle_interruption_evidence_in=lambda connection, operation_id, *, unknown_note: (
            order.append("settle"),
            SimpleNamespace(disposition="indeterminate"),
        )[1],
        interruption_evidence_matches=lambda expected: True,
    )

    class Session:
        def mutate(self, fn):
            return fn(None)

        def finish(self, fn):
            return fn(None)

    error = RuntimeError("cancelled")
    error.__dict__["partial_operation_execution"] = SimpleNamespace(report=SimpleNamespace())

    executor._record_interruption(
        Session(), "op-1", error=error, close_execution=False
    )

    assert order == ["commit-attempt", "settle"]
    assert any("partial operation preservation failed" in note for note in error.__notes__)
