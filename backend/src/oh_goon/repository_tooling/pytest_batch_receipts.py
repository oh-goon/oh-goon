"""Pytest plugin that persists one atomic receipt per admitted batch member.

The batch runner records execution outcomes separately from reusable passes.
A file or test selector earns a reusable receipt only after each collected
item passes setup, call and teardown. Earlier completed members survive
interruption. The runner's ``--resume`` option controls reuse across runs.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from oh_goon.repository_tooling.pytest_execution_membership import ExecutionMembershipStore
from oh_goon.repository_tooling.pytest_member_selection import (
    collected_item,
    read_native_collection,
    register_resume_marker,
)
from oh_goon.repository_tooling.test_batch_receipts import MemberReceiptStore

_STORE: MemberReceiptStore | None = None
_EXECUTION_STORE: ExecutionMembershipStore | None = None
_ATTEMPT_IDENTITY: str | None = None
_BATCH_IDENTITY: str | None = None
_EXECUTION_PLAN_IDENTITY: str | None = None
_EXPECTED_MEMBERS: tuple[str, ...] = ()
_ADMISSION_ROOT = Path.cwd()
_EXPECTED_COUNTS: dict[str, int] = {}
_STATE: dict[str, PytestMemberObservation] = {}
_NODE_TO_MEMBER: dict[str, str] = {}


def pytest_configure(config: Any) -> None:
    global _STORE, _EXECUTION_STORE, _ATTEMPT_IDENTITY
    global _BATCH_IDENTITY, _EXECUTION_PLAN_IDENTITY, _EXPECTED_MEMBERS, _ADMISSION_ROOT
    _STORE = _EXECUTION_STORE = None
    _EXPECTED_MEMBERS = ()
    register_resume_marker(config)
    directory = os.environ.get("OH_GOON_PYTEST_RECEIPT_DIRECTORY")
    suite_identity = os.environ.get("OH_GOON_PYTEST_RECEIPT_SUITE_IDENTITY")
    batch = os.environ.get("OH_GOON_PYTEST_RECEIPT_BATCH_IDENTITY")
    execution_plan = os.environ.get("OH_GOON_PYTEST_RECEIPT_EXECUTION_PLAN_IDENTITY")
    execution_run = os.environ.get("OH_GOON_PYTEST_RECEIPT_RUN_IDENTITY")
    attempt_identity = os.environ.get("OH_GOON_PYTEST_RECEIPT_ATTEMPT_IDENTITY")
    raw_members = os.environ.get("OH_GOON_PYTEST_RECEIPT_MEMBERS")
    root = os.environ.get("OH_GOON_PYTEST_RECEIPT_ROOT")
    if not directory or not suite_identity or not batch or not raw_members:
        return
    try:
        members = json.loads(raw_members)
    except json.JSONDecodeError:
        return
    if not isinstance(members, list) or not all(isinstance(item, str) for item in members):
        return
    _STORE = MemberReceiptStore(Path(directory), suite_identity=suite_identity)
    _BATCH_IDENTITY = batch
    _EXECUTION_PLAN_IDENTITY = execution_plan
    # Standalone plugin sessions may not have an execution journal.
    _ATTEMPT_IDENTITY = attempt_identity or uuid.uuid4().hex
    _EXPECTED_MEMBERS = tuple(members)
    if execution_plan and execution_run and attempt_identity:
        _EXECUTION_STORE = ExecutionMembershipStore(
            Path(directory),
            suite_identity=suite_identity,
            execution_plan_identity=execution_plan,
            run_identity=execution_run,
        )
    _ADMISSION_ROOT = Path(root).resolve() if root else Path.cwd().resolve()


def _resolved_member_path(value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (_ADMISSION_ROOT / path).resolve()


def _member_for_item(item: Any, member_paths: dict[str, Path]) -> str | None:
    try:
        item_path = Path(item.path).resolve()
    except (AttributeError, OSError, TypeError):
        return None
    _prefix, separator, item_selector = item.nodeid.partition("::")
    fallback: str | None = None
    for member in _EXPECTED_MEMBERS:
        member_path_text, member_separator, member_selector = member.partition("::")
        member_path = member_paths.get(member_path_text)
        if member_path is None:
            try:
                member_path = _resolved_member_path(member_path_text)
            except OSError:
                continue
            member_paths[member_path_text] = member_path
        if member_path != item_path:
            continue
        if not member_separator:
            if fallback is None:
                fallback = member
            continue
        if not separator:
            continue
        if item_selector == member_selector:
            return member
        if (
            fallback is None
            and "[" not in member_selector
            and item_selector.startswith(member_selector + "[")
        ):
            fallback = member
    return fallback


def pytest_collection_finish(session: Any) -> None:
    _EXPECTED_COUNTS.clear()
    _STATE.clear()
    _NODE_TO_MEMBER.clear()
    collection_path = os.environ.get("OH_GOON_PYTEST_RECEIPT_COLLECTION")
    if collection_path:
        import pytest

        packet = read_native_collection(Path(collection_path))
        actual = {collected_item(item, _ADMISSION_ROOT)["selector"] for item in session.items}
        file_members = {member for member in _EXPECTED_MEMBERS if "::" not in member}
        node_members = {member for member in _EXPECTED_MEMBERS if "::" in member}
        expected = {
            row["selector"]
            for row in packet["selected"]
            if row["file"] in file_members or row["selector"] in node_members
        }
        if len(actual) != len(session.items) or actual != expected:
            raise pytest.UsageError("Native pytest collection changed after batch admission")
    member_paths: dict[str, Path] = {}
    for item in session.items:
        member = _member_for_item(item, member_paths)
        if member is None:
            if _EXECUTION_STORE is not None and _ATTEMPT_IDENTITY is not None:
                _EXECUTION_STORE.record_extra(item.nodeid, attempt_identity=_ATTEMPT_IDENTITY)
            continue
        _NODE_TO_MEMBER[item.nodeid] = member
        _EXPECTED_COUNTS[member] = _EXPECTED_COUNTS.get(member, 0) + 1
        if member not in _STATE:
            _STATE[member] = PytestMemberObservation()


def pytest_runtest_logstart(nodeid: str, location: Any) -> None:
    del location
    if _STORE is None or _ATTEMPT_IDENTITY is None or _BATCH_IDENTITY is None:
        return
    member = _NODE_TO_MEMBER.get(nodeid)
    if member is None:
        return
    _STORE.begin(member, attempt_identity=_ATTEMPT_IDENTITY)
    if _EXECUTION_STORE is None:
        return
    _EXECUTION_STORE.record_started(
        member,
        attempt_identity=_ATTEMPT_IDENTITY,
        observed_batch_identity=_BATCH_IDENTITY,
    )


class PytestMemberObservation:
    """One file or selector's native phases, independent of other executions."""

    def __init__(self) -> None:
        self._pending: dict[str, str | None] = {}
        self._completed: dict[str, str] = {}

    def observe(self, report: Any) -> bool:
        """Consume one native report, refusing incomplete or repeated phases."""
        node = report.nodeid
        if report.when == "setup":
            if node in self._pending or node in self._completed:
                return False
            self._pending[node] = None
        elif node not in self._pending:
            return False
        elif report.when == "call":
            if self._pending[node] is not None:
                return False
        elif report.when != "teardown":
            return False

        xfail = getattr(report, "wasxfail", None) is not None
        if report.failed:
            self._pending[node] = "FAILED"
        elif report.skipped or xfail:
            if self._pending[node] != "FAILED":
                self._pending[node] = (
                    "XFAILED"
                    if report.skipped and xfail
                    else "SKIPPED"
                    if report.skipped
                    else "XPASSED"
                )
        elif report.when == "call":
            self._pending[node] = "PASSED"

        if report.when == "teardown":
            outcome = self._pending.pop(node)
            if outcome is None:
                return False
            self._completed[node] = outcome
        return True

    @property
    def completed(self) -> int:
        return len(self._completed)

    @property
    def status(self) -> str:
        if "FAILED" in self._completed.values():
            return "FAILED"
        if any(outcome != "PASSED" for outcome in self._completed.values()):
            return "NON_PASSED"
        return "PASSED"

    @property
    def pytest_outcomes(self) -> list[dict[str, str]]:
        return [{"nodeid": node, "outcome": outcome} for node, outcome in self._completed.items()]


def _record_execution_terminal(member: str, status: str) -> None:
    if _EXECUTION_STORE is None or _ATTEMPT_IDENTITY is None or _BATCH_IDENTITY is None:
        return
    _EXECUTION_STORE.record_terminal(
        member,
        attempt_identity=_ATTEMPT_IDENTITY,
        observed_batch_identity=_BATCH_IDENTITY,
        status=status,
        pytest_outcomes=_STATE[member].pytest_outcomes,
    )


def pytest_runtest_logreport(report: Any) -> None:
    if _STORE is None or _BATCH_IDENTITY is None or _ATTEMPT_IDENTITY is None:
        return
    member = _NODE_TO_MEMBER.get(report.nodeid)
    if member is None or member not in _EXPECTED_COUNTS:
        return
    # A report can arrive without a local logstart (e.g. forwarded reports).
    _STORE.begin(member, attempt_identity=_ATTEMPT_IDENTITY)
    state = _STATE[member]
    if not (report.passed or report.failed or report.skipped) or not state.observe(report):
        # A later report cannot turn ambiguous evidence into a reusable pass.
        del _NODE_TO_MEMBER[report.nodeid]
        return
    if report.when != "teardown":
        return
    del _NODE_TO_MEMBER[report.nodeid]
    if state.completed != _EXPECTED_COUNTS[member]:
        return
    status = state.status
    _record_execution_terminal(member, status)
    if status == "PASSED":
        _STORE.record(
            member,
            outcome="PYTEST_MEMBER_PASSED",
            execution_plan_identity=_EXECUTION_PLAN_IDENTITY,
            observed_batch_identity=_BATCH_IDENTITY,
        )
