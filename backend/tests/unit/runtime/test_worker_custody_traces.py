"""Compare frozen, independently generated predictions to actual custody observations."""

from __future__ import annotations

import csv
import sqlite3
from collections.abc import Callable, Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple, cast

import pytest
from pydantic import JsonValue

from oh_goon.core.enforcer_lace_trust import ReceiptAuthenticator
from oh_goon.core.errors import ExecutionBusy, FleetPlanInvalid, OwnershipLost
from oh_goon.core.models.run_admission import (
    DirectFleetExecutionAdmission,
    FleetRunAdmissionIntent,
    fleet_repository_scope,
)
from oh_goon.core.models.run_resources import RunResourceEnvelopeObservation
from oh_goon.core.vocabulary import FleetRunTerminalIntent, OperationAction
from oh_goon.integrations.run_resource_envelope import VerifiedWorkerResourceClosure
from oh_goon.runtime.database import LocalDatabase
from oh_goon.runtime.durable_revision import read_durable_revision
from oh_goon.runtime.enforcer_lace_journal import CausalJournalError
from oh_goon.runtime.execution import ExecutionCoordinator, ExecutionLease, ExecutionTicket
from oh_goon.runtime.execution.lease_environment import SystemLeaseEnvironment
from oh_goon.runtime.journal import Journal
from tests.factories.capabilities import capability_snapshot
from tests.factories.run_concurrency import run_concurrency_scope
from tests.unit.core.test_enforcer_lace_trust import authenticator
from tests.unit.runtime.test_b12d2c3b5_atomic_restart_transfer import seeded, transfer
from tests.unit.runtime.test_execution_lease import FakeLeaseEnvironment

ROOT = Path(__file__).resolve().parents[4]
# Freeze the independent predictions before observing the SQLite owners.
PREDICTIONS_SHA256 = "2e3d902cf1df019b8528680302bf2dd33afa6c0c910458e34833507f760a2e06"


class Frame(NamedTuple):
    scenario: str
    event: str
    outcome: str
    run: str
    phase: str
    owner: str
    token: str
    durable: str = "-"
    journal: str = "-"
    head: str = "-"
    callback: str = "no"
    slots: str = "-"
    epoch: str = "-"
    cancelled: str = "-"


def compare(expected: list[Frame], observed: Iterator[Frame]) -> None:
    for index, (want, got) in enumerate(zip_longest(expected, observed), 1):
        if want is None or got is None:
            raise AssertionError(
                f"row {index}: {'extra' if want is None else 'missing'} observation"
            )
        for field in Frame._fields:
            if getattr(want, field) != getattr(got, field):
                raise AssertionError(
                    f"row {index} {want.scenario}/{want.event} {field}: "
                    f"expected {getattr(want, field)}, observed {getattr(got, field)}"
                )


class Rollback(Exception):
    """Abort the transaction after the terminal Journal write."""


@dataclass
class Attempt:
    outcome: str = "ok"
    callback: str = "no"

    def enter(self, _conn: sqlite3.Connection) -> None:
        self.callback = "yes" if self.callback == "no" else "repeated"


@contextmanager
def observe(refusal: type[Exception] = OwnershipLost) -> Iterator[Attempt]:
    attempt = Attempt()
    try:
        yield attempt
    except refusal:
        attempt.outcome = "denied"
    except Rollback:
        attempt.outcome = "aborted"


def cancellation(conn: sqlite3.Connection, run: str) -> str:
    row = conn.execute(
        "SELECT cancel_requested_at IS NOT NULL FROM execution_lease WHERE fleet_run_id=?",
        (run,),
    ).fetchone()
    if row is None:
        return "-"
    return "yes" if row[0] else "no"


def custody(
    lease: ExecutionLease | None,
    owners: dict[tuple[str, int, str | None], str],
    tokens: dict[str, str],
) -> tuple[str, str, str]:
    # Only emit symbolic identities. A foreign value must not alias an absent row.
    if lease is None:
        return "-", "-", "-"
    assert lease.custody is not None
    c = lease.custody
    actor = owners.get((c.owner_session_id, c.owner_pid, c.owner_identity), "foreign")
    return c.phase, actor, tokens.get(lease.token, "foreign")


def serial(path: Path, *, cancel_first: bool) -> Iterator[Frame]:
    run = "run-a"
    db = LocalDatabase(path)
    journal = Journal(db)
    host = FakeLeaseEnvironment(pid=10)
    parent = ExecutionCoordinator(db, lease_environment=host)
    intent = FleetRunAdmissionIntent(
        capability=capability_snapshot(OperationAction.INIT),
        execution=DirectFleetExecutionAdmission(),
        repository_admissions=(),
    )
    ticket, _ = parent.reserve_fleet_with(
        run,
        expected_durable_revision=db.durable_revision(),
        mutate=lambda conn: journal.admit_run_in(
            conn, run, intent, fleet_repository_scope(None), []
        ),
    )
    submission = parent.activate_submission_failure(ticket)
    worker_db = LocalDatabase.open_worker(db.capture_worker_context())
    process = FakeLeaseEnvironment(pid=20)
    worker = ExecutionCoordinator(worker_db, lease_environment=process)
    host.alive.add(20)
    host.identities.update(process.identities)
    owners: dict[tuple[str, int, str | None], str] = {
        (db.session_id, 10, host.identities[10]): "controller",
        (worker_db.session_id, 20, process.identities[20]): "worker",
    }
    initial = ticket.export_worker_handoff()
    token = initial["lease_token"]
    assert isinstance(token, str)
    revision = db.durable_revision()
    first = journal.run_events(run).journal_revision

    def snapshot(event: str, op: Attempt) -> Frame:
        with db.transaction() as conn:
            # A Run-filtered lookup could mistake a rebound lease for a release.
            retained = parent.retained_leases_in(conn)
            assert len(retained) <= 1, f"{event}: multiple leases in a serial database"
            lease = retained[0] if retained else None
            batch = journal.read_view_from_connection(conn).run_events(run)
            journal_run = batch.run.fleet_run_id
            same_run = lease is None or lease.fleet_run_id == journal_run
            return Frame(
                "cancel" if cancel_first else "worker",
                event,
                op.outcome,
                journal_run if same_run else "foreign",
                *custody(lease, owners, {token: "original"}),
                str(read_durable_revision(conn) - revision),
                str(batch.journal_revision - first),
                batch.events[-1].event_type.value,
                op.callback,
                cancelled=cancellation(conn, run),
            )

    def cancel() -> Frame:
        with observe() as op, db.transaction(write=True) as conn:
            requested = parent.request_fleet_cancel_in(conn, run)
            assert requested
            journal.request_cancel_in(conn, run)
        return snapshot("cancel", op)

    yield snapshot("admit", Attempt())
    if cancel_first:
        yield cancel()
        with observe() as op:
            worker.claim_fleet_worker(ticket)
        yield snapshot("claim", op)
        owner = submission
    else:
        with observe() as op:
            wrong = ExecutionTicket.from_worker_handoff({**initial, "lease_token": "stale"})
            worker.claim_fleet_worker(wrong)
        yield snapshot("wrong-token", op)
        with observe() as op:
            claimed = worker.claim_fleet_worker(ticket)
        yield snapshot("claim", op)
        owner = worker.activate(claimed)
        with observe() as op:
            worker.claim_fleet_worker(ticket)
        yield snapshot("replay", op)
        with observe() as op:
            submission.finish(op.enter)
        yield snapshot("revoked-finish", op)
        yield cancel()

    def finish(abort: bool) -> Frame:
        def terminal(conn: sqlite3.Connection) -> None:
            op.enter(conn)
            journal.terminalize_run_in(conn, run, FleetRunTerminalIntent.CANCEL)
            if abort:
                raise Rollback

        with observe() as op:
            owner.finish(terminal)
        return snapshot("rollback" if abort else "finish", op)

    if not cancel_first:
        yield finish(True)
    yield finish(False)


def signed_restart(root: Path) -> Iterator[Frame]:
    conn, journal, coordinator, host = seeded(root)
    with closing(conn):
        run = "run-one"
        # Reuse the signed restart suite's disposable authority and transaction owner.
        make_signer: Callable[[], ReceiptAuthenticator] = authenticator
        signer = make_signer()
        takeover = partial(transfer, conn, journal, coordinator, signer=signer)
        before = journal.verify(run, auth=signer)
        owners: dict[tuple[str, int, str | None], str] = {
            ("old-session", 41, "old-birth"): "worker",
            ("recovery:new-session", 99, "new-birth"): "recovery",
        }
        tokens = {"lease-one": "original"}

        def snapshot(event: str, op: Attempt) -> Frame:
            # The signed fixture owns a standalone SQLite connection in autocommit mode.
            with conn:
                conn.execute("BEGIN")
                return signed_frame(event, op)

        def signed_frame(event: str, op: Attempt) -> Frame:
            lease = coordinator.retained_fleet_lease_in(conn, run)
            epoch, token = conn.execute(
                "SELECT control_epoch, lease_identity FROM lace_run_authority WHERE run_id=?",
                (run,),
            ).fetchone()
            if lease is None or lease.token != token:
                raise AssertionError(f"signed/{event}: lease and Journal token disagree")
            events = journal.verify(run, auth=signer)
            head = "initial" if events == before else "unexpected"
            if events[-1]["kind"] == "RUN_RECOVERY_CUSTODY_TRANSFERRED":
                lineage = events[-1]["payload"]["binding"]
                if (
                    events[:-1] == before
                    and lineage["predecessor_token"] == "lease-one"
                    and lineage["successor_token"] == token
                    and lineage["predecessor_epoch"] == 1
                    and lineage["next_epoch"] == epoch
                    and lineage["effect_permission"] == "NONE"
                    and lineage["step_replay_permitted"] is False
                    and lineage["predecessor_reconciliation"] == "UNRESOLVED"
                ):
                    head = "transfer"
            return Frame(
                "signed",
                event,
                op.outcome,
                lease.fleet_run_id,
                *custody(lease, owners, tokens),
                journal=str(len(events) - len(before)),
                head=head,
                callback=op.callback,
                epoch=str(epoch),
                cancelled=cancellation(conn, run),
            )

        yield snapshot("start", Attempt())
        host.predecessor_live = True
        with observe() as op:
            takeover()
        yield snapshot("live", op)
        host.predecessor_live = False
        with observe(CausalJournalError) as op:
            takeover(epoch=2)
        yield snapshot("wrong-epoch", op)
        with observe() as op:
            ticket = takeover()
            recovery = coordinator.activate_recovery(ticket)
            tokens.setdefault(recovery.original_fleet_lease_token(), "successor")
        yield snapshot("recover", op)
        with observe(CausalJournalError) as op:
            takeover()
        yield snapshot("replay", op)
        delayed = ExecutionTicket.from_worker_handoff(
            {
                "version": 1,
                "fleet_run_id": run,
                "lease_token": "lease-one",
                "predecessor": {
                    "phase": "ADMITTED_UNCLAIMED",
                    "owner_session_id": "controller",
                    "owner_pid": 10,
                    "owner_identity": "controller-birth",
                },
            }
        )
        with observe() as op:
            coordinator.claim_fleet_worker(delayed)
        yield snapshot("delayed-claim", op)
        with observe() as op:
            coordinator.activate(replace(ticket, recovery_only=False))
        yield snapshot("execute", op)
        with observe() as op:
            recovery.mutate_recovery(op.enter)
        yield snapshot("cleanup", op)


def capacity(path: Path) -> Iterator[Frame]:
    db = LocalDatabase(path)
    host = SystemLeaseEnvironment()
    controller = ExecutionCoordinator(db, lease_environment=host)
    run = "run-a"
    scopes = {name: run_concurrency_scope(name) for name in (run, "run-b", "run-c")}
    birth = host.process_identity(host.process_id())
    assert birth is not None
    owners: dict[tuple[str, int, str | None], str] = {
        (db.session_id, host.process_id(), birth): "controller"
    }

    def reserve(run: str, op: Attempt) -> ExecutionTicket:
        scope = scopes[run]
        return controller.reserve_fleet_with(
            run,
            expected_durable_revision=db.durable_revision(),
            concurrency=scope.admission,
            deferred_worker_resource_scope=cast(dict[str, JsonValue], scope.to_payload()),
            mutate=op.enter,
        )[0]

    first = reserve(run, Attempt())
    second = reserve("run-b", Attempt())
    revision = db.durable_revision()
    handoff = first.export_worker_handoff()
    token = handoff["lease_token"]
    assert isinstance(token, str)

    def snapshot(event: str, op: Attempt) -> Frame:
        with db.transaction() as conn:
            reservation = controller.worker_resource_reservation_in(conn, run)
            assert reservation is not None and reservation.admission == scopes[run].admission
            lease = reservation.lease
            assert lease.fleet_run_id == run
            sibling = controller.active_fleet_lease_in(conn, "run-b")
            assert sibling is not None and ExecutionTicket(sibling) == second
            assert cancellation(conn, "run-b") == "no", f"{event}: sibling cancellation changed"
            return Frame(
                "capacity",
                event,
                op.outcome,
                run,
                *custody(lease, owners, {token: "original"}),
                durable=str(read_durable_revision(conn) - revision),
                callback=op.callback,
                slots=str(len(controller.retained_leases_in(conn))),
                cancelled=cancellation(conn, run),
            )

    yield snapshot("two-slots", Attempt())
    with observe() as op:
        controller.activate_submission_failure(first).finish(op.enter)
    yield snapshot("logical-finish", op)
    observation = RunResourceEnvelopeObservation(
        fleet_run_id=run,
        unit_name=scopes[run].admission.worker_unit_name,
        state="TERMINAL",
        cleanup="VERIFIED",
    )
    passive = VerifiedWorkerResourceClosure(scopes[run].admission, None, observation, object())
    with observe(FleetPlanInvalid) as op:
        controller.release_worker_reservation_with(first, passive, lambda c, _: op.enter(c))
    yield snapshot("unverified-release", op)
    with observe(ExecutionBusy) as op:
        reserve("run-c", op)
    yield snapshot("third-admission", op)


def observations(root: Path) -> Generator[Frame, None, None]:
    yield from serial(root / "worker.sqlite", cancel_first=False)
    yield from serial(root / "cancel.sqlite", cancel_first=True)
    yield from signed_restart(root)
    yield from capacity(root / "capacity.sqlite")


def predictions(source: bytes) -> list[Frame]:
    assert sha256(source).hexdigest() == PREDICTIONS_SHA256
    reader = csv.reader(source.decode("ascii").splitlines())
    assert tuple(next(reader)) == Frame._fields
    expected = []
    for row in reader:
        assert len(row) == len(Frame._fields)
        expected.append(Frame(*row))
    assert expected
    return expected


def test_native_custody_traces(tmp_path: Path) -> None:
    source = (ROOT / "backend/tests/fixtures/worker_custody/worker_custody.csv").read_bytes()
    expected = predictions(source)
    with closing(observations(tmp_path)) as actual:
        compare(expected, actual)


def test_comparison_stops_at_hidden_callback(tmp_path: Path) -> None:
    source = (ROOT / "backend/tests/fixtures/worker_custody/worker_custody.csv").read_bytes()
    expected = predictions(source)

    def altered() -> Iterator[Frame]:
        for row in serial(tmp_path / "control.sqlite", cancel_first=False):
            if row.event == "revoked-finish":
                # Keep the error and the rollback intact. Change only callback entry.
                yield row._replace(callback="yes")
                pytest.fail("the comparator continued past the first difference")
            yield row

    with pytest.raises(
        AssertionError, match="row 5 worker/revoked-finish callback: expected no, observed yes"
    ):
        compare(expected, altered())
    with pytest.raises(AssertionError, match="missing observation"):
        compare(expected, iter(expected[:-1]))
    with pytest.raises(AssertionError, match="extra observation"):
        compare(expected[:-1], iter(expected))
