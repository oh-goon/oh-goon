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
from oh_goon.core.vocabulary import (
    FleetRunEventType,
    FleetRunStatus,
    FleetRunTerminalIntent,
    OperationAction,
)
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
        @initialize(prefix=st.sampled_from(("admitted", "running", "cancelling", "recovering")))
        def admit(self, prefix: str) -> None:
            self.scratch = TemporaryDirectory()
            self.db = LocalDatabase(Path(self.scratch.name) / "run.sqlite")
            self.journal = Journal(self.db)
            self.births = {1: "controller", 2: "worker"}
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
            self.retired: list[ExecutionSession] = []
            self.expected_events = [FleetRunEventType.RUN_ADMITTED]
            self.cancelled = False
            self.terminal: FleetRunStatus | None = None

            # Reach later transitions within a short run. Each prefix goes through
            # the same public operations as an independently drawn sequence.
            if prefix != "admitted":
                self.claim()
                if prefix == "recovering":
                    self.recover("transfer")
                else:
                    self.start()
                    if prefix == "cancelling":
                        self.cancel()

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

        @precondition(lambda m: m.has_worker and not m.cancelled and not m.started)
        @rule()
        def start(self) -> None:
            run = self.owner.mutate(lambda conn: self.journal.start_run_in(conn, RUN))
            assert run.status is FleetRunStatus.RUNNING
            self.expected_events.append(FleetRunEventType.RUN_STARTED)

        @property
        def started(self) -> bool:
            return FleetRunEventType.RUN_STARTED in self.expected_events

        @precondition(lambda m: not m.cancelled and m.recovery is None and m.terminal is None)
        @rule()
        def cancel(self) -> None:
            with self.db.transaction(write=True) as conn:
                requested = self.parent.request_fleet_cancel_in(conn, RUN)
                assert requested
                self.journal.request_cancel_in(conn, RUN)
            self.cancelled = True
            self.expected_events.append(FleetRunEventType.RUN_CANCEL_REQUESTED)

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

        @precondition(lambda m: m.recovery is None and m.terminal is None)
        @rule(rollback=st.booleans())
        def settle(self, rollback: bool) -> None:
            # A worker may finish its work after a cancellation was committed.
            intent = (
                FleetRunTerminalIntent.COMPLETE if self.started else FleetRunTerminalIntent.CANCEL
            )
            entries = 0

            def finish(conn: sqlite3.Connection) -> FleetRunStatus:
                # Terminalization is idempotent. Journal state alone cannot
                # distinguish one callback invocation from two.
                nonlocal entries
                entries += 1
                return self.journal.terminalize_run_in(conn, RUN, intent).status

            def abort(conn: sqlite3.Connection) -> None:
                finish(conn)
                raise _Abort

            if rollback or not (self.started or self.cancelled):
                with self.unchanged(), pytest.raises(_Abort):
                    self.owner.finish(abort)
                assert entries == 1
                assert not self.owner.finished
            if not (self.started or self.cancelled):
                return
            self.terminal = FleetRunStatus.CANCELLED if self.cancelled else FleetRunStatus.COMPLETED
            assert self.owner.finish(finish) is self.terminal
            assert entries == (2 if rollback else 1)
            self.expected_events.append(
                FleetRunEventType.RUN_CANCELLED
                if self.cancelled
                else FleetRunEventType.RUN_COMPLETED
            )
            with self.unchanged(), pytest.raises(OwnershipLost):
                self.owner.finish(lambda conn: pytest.fail("settled twice"))

        @property
        def has_worker(self) -> bool:
            return self.session is not None and self.terminal is None and self.recovery is None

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

        @precondition(lambda m: m.session is not None and m.terminal is None)
        @rule(outcome=st.sampled_from(("transfer", "live", "stale", "abort")))
        def recover(self, outcome: str) -> None:
            # Only the lease transfer is under test. Signed epoch fencing is separate.
            assert self.session is not None
            predecessor = self.recovery or self.session
            token = predecessor.original_fleet_lease_token()
            generation = len(self.retired) + 1
            pid = 2 + generation
            self.births[pid] = f"recovery-{generation}"
            successor = self.coordinator(pid)
            _, lease, _ = self.snapshot()
            assert lease is not None and lease.custody is not None
            custody = lease.custody
            assert lease.token == token and custody.owner_pid == pid - 1
            if outcome == "stale":
                token = self.retired[-1].original_fleet_lease_token() if self.retired else "stale"
            if outcome != "live":
                birth = self.births.pop(custody.owner_pid)

            def transfer() -> ExecutionTicket:
                with self.db.transaction(write=True) as conn:
                    ticket, evidence = successor.transfer_dead_fleet_to_recovery_in(
                        conn,
                        run_id=RUN,
                        predecessor_token=token,
                        predecessor_epoch=generation,
                    )
                    assert evidence["predecessor_session"] == custody.owner_session_id
                    assert evidence["predecessor_pid"] == custody.owner_pid
                    assert evidence["predecessor_birth"] == custody.owner_identity
                    assert evidence["successor_pid"] == pid
                    if outcome == "abort":
                        raise _Abort
                    return ticket

            try:
                if self.cancelled or outcome in ("live", "stale"):
                    with self.unchanged(), pytest.raises(OwnershipLost):
                        transfer()
                elif outcome == "abort":
                    with self.unchanged(), pytest.raises(_Abort):
                        transfer()
                else:
                    ticket = transfer()
                    self.recovery = successor.activate_recovery(ticket)
                    self.retired.append(predecessor)
                    assert self.recovery.original_fleet_lease_token() not in {
                        former.original_fleet_lease_token() for former in self.retired
                    }
                    # The same live process cannot move this ticket to a fresh DB session.
                    other_session = self.coordinator(pid)
                    with self.unchanged(), pytest.raises(OwnershipLost):
                        other_session.activate_recovery(ticket)
                    with self.unchanged(), pytest.raises(OwnershipLost):
                        successor.activate(replace(ticket, recovery_only=False))
            finally:
                # Retired sessions must be refused even with apparently live processes.
                if outcome != "live":
                    self.births[custody.owner_pid] = birth

        @invariant()
        def authority(self) -> None:
            _, lease, events = self.snapshot()
            assert [event.event_type for event in events] == self.expected_events
            assert self.owner.finished == (self.terminal is not None)
            if self.terminal is not None:
                assert lease is None
                assert self.journal.read_view().required_run_detail(RUN).run.status is self.terminal
            elif self.recovery is not None:
                assert self.session is not None
                assert lease is not None and lease.custody is not None
                assert lease.custody.phase == "RECOVERY_OWNED"
                assert lease.token == self.recovery.original_fleet_lease_token()
                with self.unchanged():
                    assert (
                        self.recovery.mutate_recovery(read_durable_revision)
                        == self.db.durable_revision()
                    )
                    for former in self.retired[1:]:
                        with pytest.raises(OwnershipLost):
                            former.mutate_recovery(
                                lambda conn: pytest.fail("revoked recovery entered callback")
                            )
                    for owner in (self.session, self.recovery):
                        with pytest.raises(OwnershipLost):
                            owner.mutate(
                                lambda conn: pytest.fail("revoked execution entered callback")
                            )
                        with pytest.raises(OwnershipLost):
                            owner.finish(
                                lambda conn: pytest.fail("revoked settlement entered callback")
                            )
            elif self.session is not None:
                self.session.assert_owner()
                assert self.session.cancel_requested() == self.cancelled

    run_state_machine_as_test(
        LeaseSequence,
        settings=settings(max_examples=50, stateful_step_count=10, deadline=None, database=None),
    )
