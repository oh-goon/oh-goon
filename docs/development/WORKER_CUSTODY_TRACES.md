# Worker custody trace comparison

This test compares ordered observations of the [Fleet custody contract](FORMAL_VERIFICATION_HANDOFF.md#worker-custody-pilot)
with predictions fixed before the SQLite runs. A matching final row alone can
hide an unauthorized callback, a rolled-back Journal mutation or a second
attempt to settle the same Run.

## Independent predictions

[WorkerCustodyTrace.lean](../../backend/tests/fixtures/worker_custody/WorkerCustodyTrace.lean)
imports the reviewed Lean model. It evaluates `claim`, `owns` and `recover`
on synthetic identities. It supplements those decisions with explicit
expectations for callback entry, cancellation, terminal state, revision
offsets and retained slots. Those additional expectations come from the
[lifecycle requirements](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md)
and [bounded custody model](FORMAL_VERIFICATION_HANDOFF.md#bounded-custody-interleavings).
They are outside the Lean theorem. The predictor receives neither Python
decisions nor observed traces.

The [opt-in Lean check](../../backend/tests/unit/runtime/test_worker_custody_proof.py)
checks the original proof and compares fresh output byte for byte with the
[frozen predictions](../../backend/tests/fixtures/worker_custody/worker_custody.csv).
The CSV remains outside the proof sandbox. The [ordinary test](../../backend/tests/unit/runtime/test_worker_custody_traces.py)
checks the CSV digest and runs a separate, fixed sequence of native actions.
Review any change to the scenarios, predictions and pin together. A mismatch
requires investigation before updating a prediction. Never generate the
reference from the Python implementation.

## Observation boundaries

| Scenario | Actions and observable state |
| --- | --- |
| Worker | Reject an inexact ticket, claim the original, refuse replay and stale submission settlement, cancel, abort after writing the terminal fact, then finish successfully. |
| Cancellation first | Cancel while queued, refuse the worker claim, then use the original controller’s finish-only authority. |
| Signed restart | Refuse a live predecessor and stale epoch. Transfer once, check the signed lineage and epoch, refuse replay, a delayed claim and ordinary execution, then admit a recovery-only callback. |
| Capacity | Hold two direct reservations. Logical completion retains the first slot and leaves the sibling active. A passive closure observation cannot release capacity or make room for a third admission. |

Each row names the scenario and event. The comparison stops at the first
different field or missing or extra row. The owner label binds the database
session, PID and process birth together. Tokens are reported by relation to
the original and successor identities. The callback field records entry
even on rollback and distinguishes repeated entry. A dash means the field
does not apply at this boundary.

The durable revision counts committed SQLite writes relative to the starting
snapshot. The Journal offset counts facts separately. A worker claim advances
the former without appending a Run event. The serial traces read the lease,
cancellation flag, durable revision and Journal in the same read transaction.
They inspect every retained lease so a change of Run cannot look like release.
The signed fixture uses its own authenticated event sequence and control epoch.
The capacity case exercises storage reservations without a Run Journal.

## Replay and first difference

The capacity fixture reads the controller's process birth from Linux procfs.
It checks the sibling's ticket and cancellation flag after each action.
From `backend/` in the locked development environment, run

```sh
uv run --offline --frozen --no-sync pytest tests/unit/runtime/test_worker_custody_traces.py
```

For fresh predictions, also run the [pinned Lean replay](FORMAL_VERIFICATION_HANDOFF.md#reproduce-the-pilot).
Ordinary pytest does not require Lean. A missing or skipped toolchain leaves
the fresh prediction check incomplete.

At [the native baseline](https://github.com/oh-goon/oh-goon/commit/dbe670980062261a0f4a025ef0231e4c94e209a1),
the 24 observations matched. The smallest differing prefix in the
[revoked callback control](FORMAL_VERIFICATION_HANDOFF.md#minimized-callback-regression)
was admission → wrong token → claim → replay → revoked finish. Removing
only the exact stored lease comparison in a disposable copy produced

```text
row 5 worker/revoked-finish callback: expected no, observed yes
```

Both sides reported refusal and the same durable state. Restoring the check
removed the difference. Separately changing only the predicted callback
field caused the isolated Lean replay to reject the stale CSV.

## Limits

The serial scenarios use simulated process observations. The signed restart
uses the existing historical SQLite schema and a test signer. The direct
reservation scenario does not establish physical closure. Keep the
[real worker race](../../backend/tests/unit/runtime/test_execution_worker_claim.py)
and [native restart qualification](../../backend/tests/integration/services/test_native_two_run_restart.py)
separate. The [sibling observation comparison](STEP_OBSERVATIONS.md)
checks information flow with its own four predictions and paired subprocesses.
These samples do not establish full refinement or grant execution authority.
