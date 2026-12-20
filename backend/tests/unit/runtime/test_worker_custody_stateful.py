"""Generate Fleet lease sequences against the coordinator and the original SQLite store."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from oh_goon.core.errors import OwnershipLost
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    FleetRunAdmissionIntent,
    fleet_repository_scope,
)
from oh_goon.core.models.run_events import FleetRunEvent
from oh_goon.core.vocabulary import FleetRunStatus, FleetRunTerminalIntent, OperationAction
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.durable_revision import read_durable_revision
from oh_goon.runtime.execution import (
    ExecutionCoordinator,
    ExecutionLease,
    ExecutionSession,
    ExecutionTicket,
)
from oh_goon.runtime.journal import Journal
from tests.factories.capabilities import capability_snapshot

RUN = "lease-sequence"


@dataclass(frozen=True)
class _Process:
    pid: int
    births: dict[int, str]

    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=UTC)

    def process_id(self) -> int:
        return self.pid

    def process_alive(self, pid: int) -> bool:
        return pid in self.births

    def process_identity(self, pid: int) -> str | None:
        return self.births.get(pid)


class _Abort(Exception):
    """Injected after a real write but before commit."""


@pytest.mark.certification
@pytest.mark.no_resume
def test_worker_lease_sequences() -> None:
    pytest.importorskip("hypothesis")
    from hypothesis import settings
    from hypothesis import strategies as st
    from hypothesis.stateful import (
        RuleBasedStateMachine,
        initialize,
        invariant,
        precondition,
        rule,
        run_state_machine_as_test,
    )

    class LeaseSequence(RuleBasedStateMachine):
        @initialize()
        def admit(self) -> None:
            self.scratch = TemporaryDirectory()
            self.db = LocalDatabase(Path(self.scratch.name) / "run.sqlite")
            self.journal = Journal(self.db)
            self.births = {1: "controller", 2: "worker", 3: "recovery"}
            self.parent = ExecutionCoordinator(self.db, lease_environment=_Process(1, self.births))
            intent = FleetRunAdmissionIntent(
                capability=capability_snapshot(OperationAction.INIT),
                execution=DirectFleetExecutionAdmission(),
                repository_admissions=(),
            )
            self.ticket, _ = self.parent.reserve_fleet_with(
                RUN,
                expected_durable_revision=self.db.durable_revision(),
                mutate=lambda conn: self.journal.admit_run_in(
                    conn, RUN, intent, fleet_repository_scope(None), []
                ),
            )
            self.submission = self.parent.activate_submission_failure(self.ticket)
            self.worker = self.coordinator(2)
            self.session: ExecutionSession | None = None
            self.recovery: ExecutionSession | None = None
            self.cancelled = False

        def teardown(self) -> None:
            self.scratch.cleanup()

        def coordinator(self, pid: int) -> ExecutionCoordinator:
            db = LocalDatabase.open_worker(self.db.capture_worker_context())
            return ExecutionCoordinator(db, lease_environment=_Process(pid, self.births))

        def snapshot(self) -> tuple[int, ExecutionLease | None, tuple[FleetRunEvent, ...]]:
            with self.db.transaction() as conn:
                lease = self.parent.retained_fleet_lease_in(conn, RUN)
                events = self.journal.read_view_from_connection(conn).run_events(RUN).events
                return read_durable_revision(conn), lease, events

        @property
        def owner(self) -> ExecutionSession:
            return self.session or self.submission

        @contextmanager
        def unchanged(self) -> Iterator[None]:
            before = self.snapshot()
            yield
            assert self.snapshot() == before

        @rule()
        def claim(self) -> None:
            if self.session is not None or self.cancelled:
                with self.unchanged(), pytest.raises(OwnershipLost):
                    self.worker.claim_fleet_worker(self.ticket)
                return
            revision, original, events = self.snapshot()
            claimed = self.worker.claim_fleet_worker(self.ticket)
            self.session = self.worker.activate(claimed)
            after, current, history = self.snapshot()
            assert (after, history) == (revision + 1, events)
            assert original is not None and current is not None
            assert current.token == original.token
            assert current.custody is not None and current.custody.phase == "WORKER_OWNED"

        @precondition(lambda m: m.session is None and not m.cancelled)
        @rule(field=st.sampled_from(("token", "session", "birth", "phase")))
        def inexact_admission(self, field: str) -> None:
            _, lease, _ = self.snapshot()
            assert lease is not None and lease.custody is not None
            if field == "token":
                changed = replace(lease, token="stale")
            elif field == "session":
                changed = replace(lease, custody=replace(lease.custody, owner_session_id="foreign"))
            elif field == "birth":
                changed = replace(lease, custody=replace(lease.custody, owner_identity="reused"))
            else:
                changed = replace(lease, custody=replace(lease.custody, phase="WORKER_OWNED"))
            with self.unchanged(), pytest.raises(OwnershipLost):
                self.worker.claim_fleet_worker(ExecutionTicket(changed))

        @precondition(lambda m: not m.cancelled and m.recovery is None)
        @rule()
        def cancel(self) -> None:
            with self.db.transaction(write=True) as conn:
                requested = self.parent.request_fleet_cancel_in(conn, RUN)
                assert requested
                self.journal.request_cancel_in(conn, RUN)
            self.cancelled = True

        @precondition(lambda m: m.session is not None)
        @rule()
        def revoked_submission(self) -> None:
            # Even a later rollback cannot undo entering an unauthorized callback.
            entered = False

            def callback(conn: sqlite3.Connection) -> None:
                nonlocal entered
                entered = True

            with self.unchanged(), pytest.raises(OwnershipLost):
                self.submission.finish(callback)
            assert not entered, "revoked submission started its callback"

        @precondition(lambda m: m.recovery is None and not m.owner.finished)
        @rule()
        def abort_settlement(self) -> None:
            def cancel(conn: sqlite3.Connection) -> FleetRunStatus:
                return self.journal.terminalize_run_in(
                    conn, RUN, FleetRunTerminalIntent.CANCEL
                ).status

            def abort(conn: sqlite3.Connection) -> None:
                cancel(conn)
                raise _Abort

            with self.unchanged(), pytest.raises(_Abort):
                self.owner.finish(abort)
            assert not self.owner.finished
            if self.cancelled:
                # The same session must still be able to commit the original cancellation.
                status = self.owner.finish(cancel)
                assert status is FleetRunStatus.CANCELLED
                assert self.owner.finished
                assert self.journal.read_view().required_run_detail(RUN).run.status is status
                with self.unchanged(), pytest.raises(OwnershipLost):
                    self.owner.finish(lambda conn: pytest.fail("settled twice"))

        @property
        def has_worker(self) -> bool:
            return self.session is not None and not self.session.finished and self.recovery is None

        @precondition(lambda m: m.has_worker)
        @rule()
        def foreign_session(self) -> None:
            other = self.coordinator(2)
            _, lease, _ = self.snapshot()
            assert lease is not None
            with self.unchanged(), pytest.raises(OwnershipLost):
                other.activate(ExecutionTicket(lease))

        @precondition(lambda m: m.has_worker)
        @rule()
        def reused_pid(self) -> None:
            assert self.session is not None
            self.births[2] = "replacement"
            try:
                with self.unchanged(), pytest.raises(OwnershipLost):
                    self.session.mutate(lambda conn: pytest.fail("stale worker entered callback"))
            finally:
                self.births[2] = "worker"

        @precondition(lambda m: m.session is not None and not m.session.finished)
        @rule(outcome=st.sampled_from(("transfer", "live", "stale", "abort")))
        def recover(self, outcome: str) -> None:
            # Only the lease transfer is under test. Signed epoch fencing is separate.
            assert self.session is not None
            successor = self.coordinator(3)
            token = self.session.original_fleet_lease_token()
            if outcome != "live":
                self.births.pop(2, None)

            def transfer() -> ExecutionTicket:
                with self.db.transaction(write=True) as conn:
                    ticket, _ = successor.transfer_dead_fleet_to_recovery_in(
                        conn,
                        run_id=RUN,
                        predecessor_token="stale" if outcome == "stale" else token,
                        predecessor_epoch=1,
                    )
                    if outcome == "abort":
                        raise _Abort
                    return ticket

            try:
                if self.recovery is not None or self.cancelled or outcome in ("live", "stale"):
                    with self.unchanged(), pytest.raises(OwnershipLost):
                        transfer()
                elif outcome == "abort":
                    with self.unchanged(), pytest.raises(_Abort):
                        transfer()
                else:
                    ticket = transfer()
                    self.recovery = successor.activate_recovery(ticket)
                    assert self.recovery.original_fleet_lease_token() != token
                    # The same live process cannot move this ticket to a fresh DB session.
                    other_session = self.coordinator(3)
                    with self.unchanged(), pytest.raises(OwnershipLost):
                        other_session.activate_recovery(ticket)
                    with self.unchanged(), pytest.raises(OwnershipLost):
                        successor.activate(replace(ticket, recovery_only=False))
            finally:
                if self.recovery is None:
                    self.births[2] = "worker"

        @invariant()
        def authority(self) -> None:
            if self.owner.finished:
                assert self.snapshot()[1] is None
            elif self.recovery is not None:
                assert self.session is not None
                with self.unchanged():
                    assert (
                        self.recovery.mutate_recovery(read_durable_revision)
                        == self.db.durable_revision()
                    )
                    for owner in (self.session, self.recovery):
                        with pytest.raises(OwnershipLost):
                            owner.mutate(
                                lambda conn: pytest.fail("revoked execution entered callback")
                            )
            elif self.session is not None:
                self.session.assert_owner()
                assert self.session.cancel_requested() == self.cancelled

    run_state_machine_as_test(
        LeaseSequence,
        settings=settings(max_examples=50, stateful_step_count=10, deadline=None, database=None),
    )
