# Formal verification and boundary qualification — coding-team handoff

The [Lean custody proof](#worker-custody-pilot) covers serialized claims.
The [TLA+ concurrency pilot](#bounded-custody-interleavings) checks bounded
interleavings across Runs. The [stateful test](#stateful-lease-and-recovery-sequences)
exercises generated sequences against the native SQLite owners. The original inventory used
`24375f8162fdf8d217b744068133dbde48f30d74`.
Inspiration: [Alien verification](https://github.com/alienlang/alien/blob/main/docs/verification-and-security.md). No Alien runtime dependency or source port is required.

## Authority and scope

Read [contributor rules](../../AGENTS.md), [backend rules](../../backend/AGENTS.md), [canonical lifecycle](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md), [Hashmarks SSOT](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md), [native authority](NATIVE_TOOL_AUTHORITY.md), [anti-drift](DOCUMENTATION_ANTI_DRIFT.md), [test quality](TEST_QUALITY.md), [privacy](../PRIVACY.md), [network authority](TEMPLATE_NETWORK_AUTHORITY.md), [supervisor](EXECUTION_SUPERVISOR.md) and [Game Tape](GAME_TAPE.md). The canonical lifecycle and Hashmarks SSOT govern their respective requirements. This plan and the [evidence-driven orchestration proposal](EVIDENCE_DRIVEN_ORCHESTRATION_REQUIREMENTS.md) describe possible work under those contracts.

Preserve resolve once, transport once, execute once, report once. No new executor, scheduler, permission authority, Journal, repository analyzer, runtime state machine, compatibility shim or proof substitute. Formal models are development-only specifications of OH-Goon obligations, never execution authority or substitutes for native Git, SQLite, OS or tool semantics. Hashmarks supplies repository facts; OH-Goon owns policy and execution; EvalShot owns independent comparative evaluation; agentsCookbook owns portable review methods. No new UI or APP certification prerequisite is implied.

## Worker custody pilot

At [d027c837](https://github.com/oh-goon/oh-goon/commit/d027c8377a21fc36672e3f7d6c88ae9e14992fbe),
the [lifecycle contract](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md)
requires one winner for a valid worker race. The
[Lean specification](../../backend/tests/fixtures/worker_custody/WorkerCustody.lean)
counts committed claims on **one existing Fleet lease** in SQLite writer order.
The [proof](../../backend/tests/fixtures/worker_custody/WorkerCustodyProof.lean)
establishes at most one winner for every finite list of attempts. If any
attempt is eligible on the original row, **exactly one** wins. This conditional
progress property assumes the attempts reach the writer. Refusals leave
custody unchanged. After the first success even a different ticket cannot
win another claim. Constructive examples cover serial and concurrent claims
and a successful worker-to-recovery transfer.

### Contract and native baseline

Review the `Contract` statements and their definitions independently of the
proof. The [replay test](../../backend/tests/unit/runtime/test_worker_custody_proof.py)
pins the reviewed specification by SHA-256 and checks the captured bytes before
starting Lean. Review the definitions and obligations before changing that pin.
Run the test from a trusted checkout. For a separately supplied proof, give
the test only the [candidate source directory](#checking-a-separate-custody-proof).
Running the candidate's tests would let it choose the pin and verifier.
The specification models opaque identities by equality. It assumes
well-formed lease rows, the original database, an atomic single-row update,
transaction rollback on refusal and trustworthy native observations. Missing
leases and malformed inputs are rejected upstream. Worker observations are
separate samples before and after the admission callback. A missing birth
identity or failed liveness check yields no live sample. The proof makes no
claim about continued liveness after the second observation.

| Obligation | Existing authority and evidence | Modeled boundary |
| --- | --- | --- |
| Exact claim and revocation, ELR-001–006 | [Coordinator](../../backend/src/oh_goon/runtime/execution/coordinator.py), [SQLite lease](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py), [worker tests](../../backend/tests/unit/runtime/test_execution_worker_claim.py) | The admitted Run, token and reservation remain fixed. PID and session change. Only the exact new custodian can exercise worker rights. The real two-process race checks progress. |
| Cancellation and submission settlement, §§13 and 91 | [Lease cases](../../backend/tests/unit/runtime/test_execution_lease.py) and worker tests | A cancellation visible at claim prevents transfer. A successful claim revokes the controller’s finish-only authority. The model excludes later cancellation delivery and external effects. |
| Resource witness and retirement | [Resource verifier](../../backend/src/oh_goon/integrations/run_resource_envelope.py), [reservation tests](../../backend/tests/unit/runtime/test_concurrent_execution_reservations.py) | Native verification supplies the witness. The proof checks its Run, reservation and observed process. Serial claims exclude a worker envelope. Independent Runs may progress concurrently. Native closure and slot release stay outside the proof. |
| Signed restart, ELR-030–033 | [Restart transfer](../../backend/src/oh_goon/runtime/enforcer_lace_restart_transfer.py), [atomic transfer tests](../../backend/tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py) | The causal Journal checks the expected epoch and token. Transfer requires positive predecessor death, a live replacement and the original issuer and reconciliation checks. Given a fresh successor token, the epoch advances and the successor can neither claim, execute nor settle a submission. |

The [strict Fleet restart owner](../../backend/src/oh_goon/services/fleet_run_lifecycle.py)
requires the original provisioned Bubblewrap placement and checks the issuer
before and after transfer. The model assumes those native checks, signature
verification and intent reconciliation succeed before commit. It abstracts
the recovery session prefix into session identity.
Transfer does not resolve prior effects. The proof covers neither the Python
implementation nor the OS. A [separate comparison](WORKER_CUSTODY_TRACES.md)
checks fixed predictions against selected SQLite traces. Unbounded
concurrency verification and hosted proof replay remain open.
The [WP00 inventory](#wp00-source-and-evidence-inventory) maps the native checks. Campaign continuation uses its existing owners and is outside
this model.

### Reproduce the pilot

From `backend/`, run the existing native baseline. The scoped baseline passed
94 cases, including the two-process race and five SQLite callback controls.

```sh
uv run --offline --frozen --no-sync pytest \
  tests/unit/runtime/test_execution_lease.py \
  tests/unit/runtime/test_execution_worker_claim.py \
  tests/unit/runtime/test_concurrent_execution_reservations.py \
  tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py
```

The [custody test](../../backend/tests/unit/runtime/test_worker_custody_proof.py)
uses fixture sources outside the wheel. The ordinary tests check input admission.
Only an explicit Lean replay supplies proof evidence. The test uses Linux x86-64, Bubblewrap and the
[official Lean 4.37.1 distribution](https://github.com/leanprover/lean4/releases/tag/v4.37.1).
Check the archive against the published SHA-256 before extracting it outside
the checkout. With the archive and extracted directory together, set
`TOOLS` to their absolute parent directory.

```sh
(cd "$TOOLS" && printf '%s  %s\n' \
  dd354d8f12414de3ca9c53290c70c38f4272bd6d6c9b659da24fd3438873bea1 \
  lean-4.37.1-linux.tar.zst | sha256sum --check) &&
env -u OH_GOON_CUSTODY_CANDIDATE OH_GOON_LEAN_ROOT="$TOOLS/lean-4.37.1-linux" \
  uv run --offline --frozen --no-sync pytest \
  tests/unit/runtime/test_worker_custody_proof.py
```

### Checking a separate custody proof

From the trusted checkout's `backend/`, set `CANDIDATE` to an absolute directory
containing the reviewed candidate's `WorkerCustody.lean` and `WorkerCustodyProof.lean`.
Keep the verified toolchain and trusted checkout fixed throughout the run.

```sh
OH_GOON_CUSTODY_CANDIDATE="${CANDIDATE:?select a custody source directory}" \
OH_GOON_LEAN_ROOT="$TOOLS/lean-4.37.1-linux" \
  uv run --offline --frozen --no-sync pytest \
  tests/unit/runtime/test_worker_custody_proof.py
```

Only the positive custody test selects that directory. It captures two regular
files of at most 256 KiB each through one directory handle. The trusted test owns
the specification pin, required theorem, positive witness, trace program and
expected CSV. It ignores any candidate checker, prebuilt modules or Lake project.
The invalid submission controls select their own disposable directories through
the same input path. They never modify the caller's files.

The [replay helper](../../backend/tests/factories/lean_replay.py) checks compiler
commit `6be762c4573d467cf3159beda61a8e74cc269a36` and the checker executable
digest. Each invocation gets a separate Bubblewrap environment with a private
network namespace, cleared environment and standard input from `/dev/null`. Each compiler
writes to its own disposable directory. Later invocations see only the required
source and read-only compiled dependencies alongside the toolchain and system files.

1. Compile the pinned definitions. Before loading the proof, run the trace
   and compare every byte with the trusted [predictions](WORKER_CUSTODY_TRACES.md).
   The worker scenario must include a successful claim and transfer to the
   new owner. A model that refuses every attempt fails this check.
2. Compile the proof with warnings treated as errors. Reject unexpected
   compiler output. A trusted module applies `WorkerCustody.verified` at type
   `WorkerCustody.Contract` and checks that the **entire applied theorem**
   has no transitive axioms, including those introduced by implicit arguments.
3. Run [Lean 4.37.1’s bundled checker](https://github.com/leanprover/lean4/blob/v4.37.1/src/LeanChecker.lean)
   with `--fresh --verbose`. Require both a zero exit status and confirmation
   of the selected module. For dependent Step contracts the checks run in
   order and the final module imports the previous check, so a single fresh
   replay covers the full set.

The trusted process keeps a receipt in memory for the exact captured sources,
ordered challenges, trace source, expected CSV, compiler commit, checker digest and flags.
A change to any of these inputs invalidates the result even if the trace would
be identical. This supplies no portable attestation for a Git revision or for
the installed libraries. A missing toolchain or skipped replay remains INCOMPLETE.

The controls reject an indirect placeholder, a custom axiom, a supplied
assumption, a weaker statement, a missing theorem, unexpected compiler output
and a failed checker. A separate control admits a deliberately blocked model
under its own test pin so the positive witness must fail independently of the
digest check. The replay assumes reviewed sources. A fresh Lean kernel still
uses Lean's own implementation. For hostile submissions, the independent
challenge review, comparator and external kernels described in
[proof integrity](#proof-integrity001--trusted-specification-and-proof-checking)
remain INCOMPLETE.

The initial replay rejected seven separate changes to disposable copies.
These disabled the phase, cancellation, final observation or verified witness
check, granted worker rights on recovery, made a valid claim impossible, or
substituted an unapproved axiom for the proof. These controls test the model
and checker only. They are separate from mutations of production code.

An additional control weakens exact ticket equality in `owns` to equality
of Run IDs. A replay refuses the changed specification. Even when the test
explicitly selects that altered model in a disposable copy, the revocation
proof fails because the current worker could present a stale ticket for the
same Run.

## Bounded custody interleavings

The [TLA+ model](../../backend/tests/fixtures/worker_custody/FleetCustody.tla)
and [TLC configuration](../../backend/tests/fixtures/worker_custody/FleetCustody.cfg)
cover two initial states at [the custody baseline](https://github.com/oh-goon/oh-goon/commit/2101faaf2ef676e10dd0f5dd7a83f674ce7271b0).
Each action is one serialized decision or external event. Both contenders
have observed the same original ticket. Each distinct contender can win once.
The model retains the winners and the observation of worker death across
transfers. This lets TLC detect both competing winners and a takeover that
bypasses the [native death check](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py).

| Starting state | Permitted behavior | Native boundary |
| --- | --- | --- |
| Two independently admitted direct Runs A and B | Each has a reserved slot and two contenders identified by Run and worker. Logical settlement retains the slot until the controller observes matching native closure and publishes release. | [Reservations](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py) and [concurrent admission tests](../../backend/tests/unit/services/test_concurrent_run_admission.py) |
| One provisioned strict Run S | After positive worker death, two recoverers compete on the same original token and epoch. At most one gets cleanup-only custody at epoch 2. A prior cancellation prevents transfer. | [Signed restart](../../backend/src/oh_goon/runtime/enforcer_lace_restart_transfer.py) and [generic reclamation fence](../../backend/tests/unit/runtime/test_b12d2c3b7_scheduler_reclaim_fence.py) |

Cancellation before the claim blocks it. Cancellation of a live worker
leaves it able to settle. The generic writer cannot cancel dead signed or
cleanup-only custody. An unclaimed controller can settle a failed submission.
If the settlement response is lost, the live caller compares the durable
result with the intended result before finalization. A mismatch causes
refusal. Neither path commits a second time. See the [native response-loss
cases](../../backend/tests/unit/runtime/test_fleet_worker_settlement.py).

**Fairness and bounds.** TLC checks five safety invariants, deadlock and
`Progress`. Weak fairness applies to the combined internal action. If internal
work stays enabled, some internal action must eventually run. There is no
fairness assumption for cancellation, process death or arrival of closure evidence.
The model eventually stays quiescent under these assumptions. Quiescence
includes a retained slot awaiting evidence, a cancelled dead predecessor
awaiting reconciliation, or transfer to cleanup-only custody. It does not
imply success, fair scheduling of a specific worker or eventual slot release.
The bounds exclude new admissions, repeated wins by one identity, multiple
restart generations and execution inside a Step. Native identity checks,
closure evidence and the exact readback comparison are trusted inputs.

### TLC replay and controls

On Linux x86-64, select an external directory containing `tla2tools.jar`
from [TLA+ tools v1.8.0](https://github.com/tlaplus/tlaplus/releases/tag/v1.8.0)
and a reviewed JRE with `jre/bin/java`. The recorded run used
[Temurin 21.0.13.1+2](https://github.com/adoptium/temurin21-binaries/releases/tag/jdk-21.0.13.1%2B2)
from `OpenJDK21U-jre_x64_linux_hotspot_21.0.13.1_2.tar.gz`, SHA-256
`18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0`.
Verify the JRE before extraction. It is an operator-trusted input.
The [opt-in test](../../backend/tests/unit/runtime/test_worker_custody_tlc.py)
checks the JAR, model and configuration digests and runs each case with a
fresh graph in a private Bubblewrap namespace. There is no tool download
or runtime dependency. From `backend/` with `TOOLS` set to the absolute directory, run

```sh
OH_GOON_TLC_ROOT="$TOOLS" uv run --offline --frozen --no-sync pytest \
  -m certification tests/unit/runtime/test_worker_custody_tlc.py
```

With one worker, breadth-first traversal, fingerprint polynomial 0 and seed 1,
TLC generated **9,939 states**, found **4,394 distinct states** and exhausted
the queue at depth 13. Temporal checking completed without error. TLC reported
an optimistic fingerprint collision estimate of `1.3e-12`. These results apply
only to the specified finite model. A skipped or interrupted run is incomplete.

Three separate reachability checks produced traces showing both workers
active together, a successful strict takeover and a lost reply reconciled
for A while B cancelled after claim and refused a mismatched reply. Six
deliberately faulty overrides each produced the expected invariant violation.
The table retains the shortest observed traces, omitting unchanged fields.

| Override | Counterexample from the initial state | Violated invariant |
| --- | --- | --- |
| `StaleClaim` | S queued → worker 1 claims → worker 2 also wins | `Exclusive` |
| `IgnoreCancel` | S queued → cancellation recorded → worker 1 claims | `CancellationFence` |
| `LiveRecovery` | S queued → worker 1 claims → recoverer 1 takes custody at epoch 2 without observing worker death | `RecoveryOnly` |
| `StaleRecovery` | S claimed by worker 1 → death → recoverer 1 wins → recoverer 2 also wins | `Exclusive` |
| `EarlyRelease` | A queued → worker 1 claims → terminal commit retains the slot → slot released while closure is false. B remains queued. | `RetainUntilClosed` |
| `BlindReplay` | S queued → failed submission settles once, reply lost → exact readback increments the commit count to two | `SingleSettlement` |

## WP04 generated verification and custody tests

The existing accounting examples checked the selected members and the
order of each split. A report could still claim success with a detached
child. The original state machine could roll back cancellation but never
completed a started Run or replaced a recovery owner. These two pilots
exercise the existing owners. Both use the opt-in `certification` marker.
Ordinary development retains the small receipt regression without loading
Hypothesis.

### Verification receipt property

The [property](../../scripts/tests/test_hashmarks_verification_execution.py)
generates two to eight synthetic pytest members, retry decisions and sets of
reused results. It varies restoration of the root split independently of
child reuse. It builds a real verification plan, uses the
[runtime split](../../backend/src/oh_goon/runtime/execution/_shard_refinement.py)
and submits synthetic attempt outcomes through the execution report and
[receipt](../../backend/src/oh_goon/repository_tooling/hashmarks_verification_execution.py)
builders. The expected membership and projections come from the admitted
selection. Each valid tree must account for every member exactly once.
Detaching a child, changing its depth or root, reusing an identity or
assigning a timeout to another shard must fail even when the passing
leaves still cover the entire selection.

Against [the original receipt owner](https://github.com/oh-goon/oh-goon/commit/9461fc5394ce27ab9caf28eb350903fcdab40641),
seed `21704` reduced the failure to `reuse=[False, False]`,
`restore_root=False`, `retry=False`, `fault='parent'`. One parent times out and both children
pass. Naming the sibling as the first child's parent still produced
terminal success. The ordinary bisection test retains this case alongside
the valid split, restored splits with fresh leaves and a fresh timeout
whose children reuse earlier results. The
[receipt checks](HASHMARKS_EXECUTION_LAYER.md#current-admitted-contract) validate
recorded relationships. This property neither launches pytest children
nor independently authenticates the work identities.

### Stateful lease and recovery sequences

The [optional Hypothesis test](../../backend/tests/unit/runtime/test_worker_custody_stateful.py)
creates a fresh database for each generated sequence. The controller, worker
and recovery caller share simulated process observations and use separate
database sessions. The real [coordinator](../../backend/src/oh_goon/runtime/execution/coordinator.py),
[lease store](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py) and
[Journal](../../backend/src/oh_goon/runtime/journal.py) make the decisions.

- Vary the admission token, owner session, phase and process birth. Try
  duplicate claims and cancellation before or after a successful claim.
- Start an admitted Run with no targets. Predict the ordered Journal events
  and terminal status. Completion succeeds unless cancellation committed
  first. Abort a settlement after writing its events, retry with the same
  session and refuse a second finish. Count each callback invocation
  because repeated terminalization can return the same durable decision.
- Transfer the worker lease and then transfer recovery custody again.
  Check each predecessor, token rotation and the successor's limited authority.
  Exercise live predecessors, stale tokens and aborted transfers. Restore
  simulated liveness to check that retired sessions cannot enter a mutation
  or settlement callback.
  A fresh database session in the same process cannot reuse the recovery ticket.
- Compare the retained lease, durable revision and Journal events across
  refusals and rollbacks. Observe callback entry separately from commit.

This pilot exercises the storage transfer primitive with simulated death.
The [signed restart tests](../../backend/tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py)
own issuer and epoch validation. The [two-process claim](../../backend/tests/unit/runtime/test_execution_worker_claim.py)
and [native cancellation race](../../backend/tests/integration/services/test_run_worker_races.py)
remain independent. A finite sample cannot establish complete model conformance.

The first replay missed a change that ignored committed cancellation on
completion. Generating short prefixes through the same public operations
reaches these later states within the existing step budget. Two independent
changes in disposable copies failed with seed `21704` after a passing baseline.

| Injected change | Minimized sequence and observation |
| --- | --- |
| Ignore the cancelling state when selecting the terminal event | `admit(prefix='cancelling')` claims, starts and requests cancellation. `settle(rollback=False)` attempts an invalid completion instead of recording cancellation. |
| Report the wrong predecessor session only when replacing recovery custody | `admit(prefix='recovering')` claims and transfers once. `recover(outcome='transfer')` reports a predecessor that disagrees with the retained lease. |

With the same seed, invoking the worker settlement callback twice in one
transaction reduced to `admit(prefix='running')` and `settle(rollback=False)`.
The callback count caught the extra entry even though both invocations
returned the same completed state.

### Reproduce the generated sequences

From the repository root after the locked backend install, set `SCRATCH` to an
absolute temporary directory outside the checkout. The first invocation can
fetch the pinned [Hypothesis](https://hypothesis.readthedocs.io/en/latest/stateful.html)
tool through uv. Add `--offline` to subsequent invocations with a warm cache.
The default install and committed lock are unchanged.

```sh
HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hypothesis" \
  uv run --frozen --no-sync --project backend --with hypothesis==6.177.1 \
  python -m pytest -c backend/pyproject.toml -m certification -rs \
  --hypothesis-seed=21704 backend/tests/unit/runtime/test_worker_custody_stateful.py \
  scripts/tests/test_hashmarks_verification_execution.py
```

Both tests passed with Python 3.14.8, Hypothesis 6.177.1 and sortedcontainers
2.4.0. Each uses `max_examples=50`, `deadline=None` and `database=None`.
The state machine uses `stateful_step_count=10` and generates a starting prefix.
A skipped probe leaves its generated cases unverified.

### Minimized callback regression

Both the generated test and the ordinary worker claim test passed on the
[original runtime](https://github.com/oh-goon/oh-goon/commit/29aeb8ab95c123aa0cb446ab6ca9aeff1eb5a02d).
In a disposable copy, remove only the persisted lease equality check in
`SQLiteExecutionLeaseStore._require_fleet_custody_in`. Keep token lookup,
live process checks and settlement validation intact. Rerunning the same
seed reduced the failure to three actions.

1. `admit()` reserves one Run and retains the controller’s submission-only session.
2. `claim()` transfers custody to a worker while keeping the admission token.
3. `revoked_submission()` attempts to finish through the retained controller session.

The altered owner entered the revoked callback. Settlement then raised
`OwnershipLost` and rolled back. Checking only the exception and durable
state missed the early effect. The ordinary regression checks that the
callback never starts and runs without Hypothesis.

```sh
uv run --offline --frozen --no-sync --project backend pytest \
  backend/tests/unit/runtime/test_execution_worker_claim.py::test_worker_claim_transfers_custody_once_without_changing_admitted_work
```

### Minimized recovery session regression

In a separate disposable copy, keep the persisted lease equality check and
omit the session comparison only for recovery custody. The initial generated
test missed this change. With the same seed, the revised test reduced the
failure to `admit()` → `claim()` → `recover(outcome="transfer")`. After the
successful transfer the test presents the valid recovery ticket from a fresh
database session with the same live PID and birth identity. Activation must
raise `OwnershipLost` and leave the lease, revision and Journal unchanged.

The final suite detected both independently injected faults. The ordinary
test covers the revoked callback, and the optional test covers both faults.
Neither change was equivalent. No unrelated failure occurred in these
controls. The original runtime passed both scenarios.

Replaying these two controls separately against the WP04 generator still
detected both faults with seed `21704`. The callback case reduced to
`admit(prefix='running')` followed by `revoked_submission()`. The recovery
case reduced to `admit(prefix='recovering')` because that prefix already
tests activation from a fresh database session.

## Step permission pilot

The [Lean model](../../backend/tests/fixtures/step_permissions/StepPermissions.lean)
separates the frozen inventory from the permission of each admitted Run and
Step occurrence. A resource carries its Run, kind and opaque identity. A
request cannot change the policy. Direct use requires both need and permission.
An admitted shell can receive fixed runtime tools. That rule cannot import
a secret or authorize another shell.

The [proof](../../backend/tests/fixtures/step_permissions/StepPermissionsProof.lean)
establishes `StepPermissions.verified : StepPermissions.Contract` by induction
on finite requests. Every recipient must have execution rights, the resource
must belong to the same Run, and the request must be live at the time of use.
Each forwarding hop requires an explicit binding at both ends for the same
resource. Self-forwarding gives no additional rights. A shared resource can
reach a third authorized recipient. Separate examples show that both Steps
can use their private tools and inputs while sibling requests fail.

The proof assumes the execution owner binds the Run, Step occurrence and role
to the actual recipient. It also trusts admission, resource identity, policy,
the fixed support list and lifecycle observations. The interval includes its
start and excludes expiry and the instant of revocation. Forwarding and these
time bounds describe the model's obligations. The native selectors have no
per-tool expiry clock or general delegation API. The proof makes no claim
about withdrawing a value already delivered to a running process.

### Native Step checks

[Tool requirements](../../backend/src/oh_goon/core/fleet_plan_tool_requirements.py)
identify primary executables, children, typed companions and shell support.
[Run preparation](../../backend/src/oh_goon/integrations/_fleet_plan_run_resources.py)
binds each occurrence to its subset before
[attempt creation](../../backend/src/oh_goon/integrations/fleet_plan_run.py).
The [Step tests](../../backend/tests/unit/integrations/test_step_permissions.py)
exercise the resulting execution identities and imported values.

| Occurrence | Shell and child | Synthetic input | Sibling access checked |
| --- | --- | --- | --- |
| Left | `bash`, `printenv` | `STEP_LEFT` | `sh`, `awk`, `STEP_RIGHT` |
| Right | `sh`, `awk` | `STEP_RIGHT` | `bash`, `printenv`, `STEP_LEFT` |

Both children use fixed shell support. Environment values change on the host
after preparation. Each child returns only the digest of its original synthetic
value. Each checks that the sibling input is absent and its executables lack
execute permission. The ordinary test separately checks the tool receipt
against the frozen executable digest and requires rejection of the sibling
tool and input before launch.

Run from `backend/` with the [pinned Lean setup](#reproduce-the-pilot).
The native case needs Linux Bubblewrap with FD binds and user namespaces.
A skipped probe leaves that profile unverified.

```sh
uv run --offline --frozen --no-sync pytest -m 'not certification' \
  tests/unit/integrations/test_step_permissions.py
OH_GOON_LEAN_ROOT="$TOOLS/lean-4.37.1-linux" \
  uv run --offline --frozen --no-sync pytest -m certification \
  tests/unit/integrations/test_step_permission_proof.py \
  tests/unit/integrations/test_step_permissions.py
```

In isolated copies, replacing the Step tool subset in `_bind_step` with
the whole frozen inventory broke both native checks. Widening the imported
map broke the ordinary check while environment projection still kept the
sibling input out of the child. Removing the permission check in
`explicitGrant` made the sibling tool request succeed and failed the proof.
For model controls compile a disposable specification and proof together
so the unchanged digest pin cannot mask a semantic failure.

The subprocess result covers the prepared local Bubblewrap launch with
pinned mount sources and sealed runtime descriptors. Cgroups, signed resource
intent, other backends, physical isolation across hosts and information flow
through outputs, timing or authorized disclosure require separate evidence.
The [paired observation pilot](STEP_OBSERVATIONS.md) compares what each
recipient sees when only one protected import changes.

## Work packages

These dependencies describe the order of the proposed research. A focused regression test for an existing contract can land independently. Keep Lean, Hypothesis and TLA+ optional while evaluating which gaps they close and how much they cost to run.

| ID | Deliverable and acceptance | Prerequisites |
|---|---|---|
| WP00 | Pin accessible revision; inventory actual owners, checks, tests, existing proofs, open work and gaps; record exact source references and baseline results | none |
| [WP01](#wp01-threat-model-and-scope) | Threat model and scope for ordinary and strict execution, trusted components, attacker powers and exclusions | WP00 |
| [WP02](#wp02-requirements-and-evidence) | Connect the existing requirements to invariant IDs, owners, evidence, negative controls and qualification limits | WP01 |
| [WP03](#wp03-architecture-enforcement) | Extend existing architecture checks for uncovered ownership and dependency violations and demonstrate allowed and forbidden cases | WP02 |
| [WP04](#wp04-generated-verification-and-custody-tests) | Pilot Hypothesis properties and stateful tests against real owners and retain minimized failures with deterministic reproduction | WP02 |
| WP05 | Targeted mutation controls on passing baseline; demonstrate specific defect detection, not unrelated failures | WP03, WP04 |
| WP06 | Lean 4 ownership, capability attenuation, admission, revocation and receipt integrity proofs; audit axioms and positive reachability | WP02 |
| WP07 | Lean noninterference with explicit observations, resource identity and authorized disclosure; prove integrity separately | WP06 |
| WP08 | TLA+/TLC bounded custody, cancellation, recovery, resource and progress models; report bounds, fairness, counterexamples and completeness | WP02 |
| WP09 | Independent model-to-native trace conformance, including invalid transitions and positive progress; do not reuse production decision logic as oracle | WP04, WP06–08 |
| WP10 | Evaluate static taint and semantic checks against synthetic source-to-sink fixtures; record false positives and dynamic-language limitations | WP02 |
| WP11 | Native isolation, crash/fault injection, resource exhaustion and recovery qualification; retain actual OS and SQLite evidence | WP02 |
| WP12 | Tool/dependency provenance, pinned artifacts, vulnerability and reproducibility checks; reuse native locks and existing release owners | WP01 |
| WP13 | Anti-bypass controls, candidate-bound evidence, independent policy review, stale receipt rejection and proof-assumption audit | WP03–12 |
| WP14 | Measure cost and effectiveness, remove duplication, integrate appropriate focused checks through existing frontdoors | WP13 |
| WP15 | Independent scope-based final qualification, traceability and residual-risk review | all applicable packages |

## Tool selection and evidence

Start with Ruff, mypy, pytest and the existing architecture checks. Hypothesis, targeted mutations, Lean and TLA+ are priority pilots. Evaluate CrossHair, CodeQL, Semgrep, Atheris, Z3, Alloy, Import Linter, OSV/pip-audit, CycloneDX, Sigstore/in-toto and strace/eBPF only for demonstrated gaps. Avoid duplicate analysis and mandatory runtime dependencies. Use native uv lock and existing tool ownership; pin external proof tools with reviewed provenance. Do not silently install or broaden network authority.

Lean: check required theorems with pinned kernel; reject sorry/admit and unauthorized axioms (audit transitive assumptions); document definitions, assumptions, observations and exclusions; show valid transitions reachable and deliberately broken models rejected. Noninterference compares permitted observations across executions differing in unauthorized secrets, subject to explicit disclosure and scheduling assumptions. Abstract proof is not Python or OS proof.
TLC: report exact model/config, bounds, fairness, explored states and termination; bounded success is not unbounded proof. Hypothesis: report settings, seeds/reproduction and actual tested owner. Mutations: start from passing fixture, isolate one defect, retain surviving/equivalent mutations and distinguish unrelated failures.
Native: test real worker claims, cancellation, crash/reopen, ambiguous commits, symlink/descriptor/credential/network boundaries, disk-full, resource exhaustion, lost witnesses and stale recovery; require positive legitimate behavior as well as denial. Strict isolation evidence is scoped to actual host/backend; ordinary trusted execution is not strict qualification.

For each invariant retain requirement reference, owner, source/candidate identity, tool and policy versions, environment, scope, assumptions, command, observed outcome, bounded artifact references, positive and negative controls, limitations and reviewer. Reuse existing evidence owners; do not introduce runtime prose gates or a second result store. PASS requires completed applicable evidence; FAIL retains counterexample; missing/skipped/timed-out required evidence is INCOMPLETE; justified exclusions are not PASS. Distinguish static, behavioral, abstract proof, conformance, physical and adversarial evidence; none substitutes for another.

## Delivery and post-review

Before substantial implementation inspect current source, overlapping PRs and existing tests; establish exact baseline and acceptance. Open focused ready-for-review PRs, use existing owner locations and native commands, preserve public contracts and remove obsolete internal duplication rather than maintain compatibility shims. Use focused local verification and two CPU cores for comparable benchmarks; avoid heavy hosted CI. Record elapsed time, memory, coverage of critical invariants, mutation detection, false positives, flakiness and negative results. No arbitrary coverage target or new APP prerequisite. Missing tools must not be reported as pass.

Review each exact candidate for authority duplication, proof vacuity, model drift, dynamic Python behavior, legitimate workflow progress, information leakage in evidence, unauthorized axioms, test weakening, stale receipts and independent oracle integrity. Policy changes require explicit independent review; protect verification configuration from candidate self-authorization. Repeat correction and relevant native verification after changes. Merge only with applicable checks and review satisfied; record remaining blockers rather than invent evidence.

WP15 completion: all critical requirements within declared scope have owner and applicable evidence, required negative controls detected, no unresolved critical counterexamples, explicit trusted base and residual risks, no duplicate authority, and independent final candidate review. Unqualified scopes remain explicitly incomplete.

## WP00 source and evidence inventory

The inventory covers the boundaries below at
[29aeb8ab](https://github.com/oh-goon/oh-goon/commit/29aeb8ab95c123aa0cb446ab6ca9aeff1eb5a02d).
It records where to test a change and which observations the baseline supports.
Use the [normal change checks](../CI_CD_CONTRACT.md) for affected behavior.
The baseline groups overlap and do not form a required suite.

### Where to check a change

| Boundary | Implementation | Existing checks and limits |
| --- | --- | --- |
| Policy and admission | [policy_snapshot](../../backend/src/oh_goon/engine/project.py) resolves values and sources. [PolicySnapshot](../../backend/src/oh_goon/core/models/policy.py) derives identity. [RuntimeSafetyService](../../backend/src/oh_goon/services/runtime_safety.py) and [FleetAdmissionPlanner](../../backend/src/oh_goon/services/fleet_admission.py) bind work to the observed state. | [Engine provenance](../../backend/tests/integration/engine/test_engine_policy_provenance.py), [policy identity](../../backend/tests/unit/core/test_policy_provenance.py) and [revision-bound admission](../../backend/tests/unit/runtime/test_revision_bound_admission.py) cover a valid cut and refusal after an intervening write. |
| Worker custody and capacity | The [coordinator](../../backend/src/oh_goon/runtime/execution/coordinator.py) and [lease store](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py) own the writer transaction. The [supervisor](../../backend/src/oh_goon/runtime/execution/run_supervisor.py) owns child lifetime. [Worker resources](../../backend/src/oh_goon/integrations/run_resource_envelope.py) establish closure. | The [native custody baseline](#contract-and-native-baseline) includes the real two-process race. [Supervisor cases](../../backend/tests/unit/runtime/test_run_supervisor.py) exercise two active workers, refusal of a third and diagnostic privacy. [Restart controls](../../backend/tests/unit/integrations/test_run_concurrency_resources.py) simulate manager and kernel observations. |
| Effects and recovery | [RepositoryEffectExecution](../../backend/src/oh_goon/services/repository_effect_execution.py) uses the [attempt store](../../backend/src/oh_goon/runtime/effect_attempts.py). [RepositoryEffectRecovery](../../backend/src/oh_goon/services/effect_recovery.py) reconciles interrupted work. | [Effect boundaries](../../backend/tests/unit/runtime/test_effect_boundary.py), [atomic recovery](../../backend/tests/unit/runtime/test_m200_atomic_effect_recovery.py) and [worker exit scope](../../backend/tests/unit/runtime/test_worker_exit_recovery_scope.py) cover ambiguous effects, rollback and unrelated Runs. External effects can remain uncertain. |
| Step permissions | [Tool requirements](../../backend/src/oh_goon/core/fleet_plan_tool_requirements.py) and [environment bindings](../../backend/src/oh_goon/integrations/fleet_plan_environment.py) define each Step's inputs. [Run preparation](../../backend/src/oh_goon/integrations/_fleet_plan_run_resources.py) freezes the inventory. [Materialization](../../backend/src/oh_goon/integrations/executable_materialization_authority.py) rechecks executable bytes. | [Attempt authority](../../backend/tests/unit/integrations/test_fleet_plan_attempt_authority.py), [snapshot evidence](../../backend/tests/unit/integrations/test_fleet_plan_execution_snapshots.py) and [executable checks](../../backend/tests/unit/integrations/test_executable_materialization_authority.py) distinguish capture, permission and what was launched. |
| Native isolation | [Process requests](../../backend/src/oh_goon/integrations/fleet_plan_process_isolation.py) carry the attempt into [Bubblewrap](../../backend/src/oh_goon/integrations/fleet_plan_bubblewrap_isolation.py) or a separately selected backend. | [Local and remote launch checks](../../backend/tests/unit/integrations/test_fleet_plan_isolation_conformance.py) compare local arguments and staged provider payloads. [Standard Bubblewrap checks](../../backend/tests/unit/integrations/test_standard_bubblewrap_isolation.py) exercise a real namespace. Neither establishes remote VM or privileged teardown behavior. |
| Agent inputs and handoff | [Source policy](../../backend/src/oh_goon/core/source_tree_policy.py), [capture_agent_sources](../../backend/src/oh_goon/services/agent_authoring_sources.py) and [capture verification](../../backend/src/oh_goon/core/models/agent_source.py) govern delivery. [Harness inputs](../../backend/src/oh_goon/core/agent_harness_contract.py) enter the [native Step](../../backend/src/oh_goon/integrations/fleet_plan_native_steps.py). | [Frozen inputs](../../backend/tests/unit/services/test_ag02_frozen_agent_source_capture.py), [dotenv selection](../../backend/tests/unit/services/test_agent_review_resolution.py), [capabilities](../../backend/tests/unit/core/test_agent_harness_contract.py) and [cross-harness handoff](../../backend/tests/integration/services/test_native_agent_run.py) cover refusal and fresh admission. The handoff baseline used scripted providers. |
| API and child ownership | [Local access](../../backend/src/oh_goon/api/local_access.py) checks the request. [Schedule execution](../../backend/src/oh_goon/services/schedule_execution.py) checks child binding. [Run control](../../backend/src/oh_goon/services/fleet_run_control_plane.py) checks retained artifact ownership. | [API checks](../../backend/tests/integration/api/test_api_local_access.py), [child environment](../../backend/tests/unit/engine/test_commands.py), [Schedule binding](../../backend/tests/unit/services/test_schedule_runtime.py) and [artifact selection](../../backend/tests/unit/services/test_fleet_run_artifact_export.py) exercise different decisions. An authenticated request still requires the correct object. |
| Game Tape and commands | [Run review state](../../frontend/src/app/pages/runReviewState.ts) binds the loaded Run. [Game Tape](../../frontend/src/features/game-tape/components/GameTape.tsx) navigates. [Run detail](../../frontend/src/features/history/components/RunDetail.tsx) sends explicit actions through [mutation transport](../../frontend/src/app/api/mutationTransport.ts). | [Review state](../../frontend/src/app/pages/runReviewState.test.ts), [Game Tape](../../frontend/src/features/game-tape/components/GameTape.test.tsx), [recovery](../../frontend/src/features/game-tape/runRecovery.test.ts), [Run detail](../../frontend/src/features/history/components/RunDetail.test.tsx), [handoff](../../frontend/src/app/fleetRun/runMutationHandoff.test.ts) and [mutation control](../../frontend/src/domain/concurrency/MutationController.test.ts) cover stale responses, navigation and writes at component level. |
| Enforcer receipts | [enforcer_run_receipt](../../backend/src/oh_goon/services/enforcer_run_receipt.py) projects the Journal into the [v19 model](../../backend/src/oh_goon/core/models/enforcer_receipt.py). | [Round-trip and privacy checks](../../backend/tests/unit/services/test_enforcer_run_receipt.py) cover placement, source and public facts. [Receipt scope](ENFORCER_RECEIPTS.md) excludes payloads and grants no execution rights. |
| Repository evidence and execution | [Hashmarks admission](../../backend/src/oh_goon/integrations/hashmarks/__init__.py) supplies membership and provenance. [Execution reports](../../backend/src/oh_goon/runtime/execution/shard_models.py) account for completed members. [Verification receipts](../../backend/src/oh_goon/repository_tooling/hashmarks_verification_execution.py) report coverage. | [Receipt tests](../../scripts/tests/test_hashmarks_verification_execution.py) cover retries, bisection, resume and incomplete membership. [Merge proof](../../backend/src/oh_goon/repository_tooling/verification_gate_control.py) has its own [candidate and policy controls](../../scripts/tests/test_verification_gate_control.py). A receipt unit test cannot qualify a hosted candidate. |
| Release | [Version authoring](../../backend/src/oh_goon/repository_tooling/release/stamp_release_version.py), [exact Plan success](../../backend/src/oh_goon/services/plan_success_evidence.py) and [artifact validation](../../backend/src/oh_goon/repository_tooling/release/check_release_artifact.py) own separate decisions. | [Rollback](../../scripts/tests/test_m89_release_version_native_authority.py), [source binding](../../backend/tests/unit/services/test_m212_exact_run_app_success.py) and [archive checks](../../scripts/tests/test_release_artifact_archive.py) cover native version changes, wrong-source evidence and invalid payloads. Publication needs separate verification. |
| Architecture | [Single execution path](../../backend/src/oh_goon/repository_tooling/architecture/x0_single_execution_contract.py) and [observation projections](../../backend/src/oh_goon/repository_tooling/architecture/observability_projection_contract.py) check structural ownership. | [Worker custody mutations](../../scripts/tests/test_run_worker_custody_architecture.py) distinguish qualified literal imports from shadowed calls. [Projection tests](../../scripts/tests/test_observability_projection_contract.py) check route semantics. Static checks do not prove arbitrary dynamic dispatch. |

### Baseline and remaining limits

On Linux x86-64, focused native pytest runs passed the following groups
at the pinned revision. These counts describe the samples taken before the
corrections below. They are not coverage targets.

- 108 cases covered the 94-case custody baseline, worker supervision, API
  access, child process credentials, Schedule binding and artifact ownership.
- 44 cases covered policy provenance, frozen Step inputs, materialization,
  source privacy and the scripted harness handoff.
- 46 cases covered crash recovery, local isolation, restart evidence and
  Enforcer receipts.
- 35 cases covered version and archive checks, verification receipts and
  trusted merge controls. Six additional cases checked exact APP success.
- The six frontend files above passed 48 Vitest cases. Browser journeys and
  live inference require their own environments.

[Lean #295](https://github.com/oh-goon/oh-goon/pull/295) and
[TLC #296](https://github.com/oh-goon/oh-goon/pull/296) recorded the
[proof](#worker-custody-pilot) and [finite exploration](#bounded-custody-interleavings).
The checked-in specification, model and configuration match the replay pins.
The inventory environment had no selected Lean or TLC toolchain. Hypothesis
was absent from the locked backend environment. The pilot results retain
their original scope.

The [stateful test](#stateful-lease-and-recovery-sequences) landed after
the inventory in [#298](https://github.com/oh-goon/oh-goon/pull/298).
The separate offline replay passed with Hypothesis 6.177.1 and seed 21704.
It exercises the native lease store with simulated process identities.
Campaign restart
[#293](https://github.com/oh-goon/oh-goon/pull/293), handoff
[#294](https://github.com/oh-goon/oh-goon/pull/294) and provider delivery
[#297](https://github.com/oh-goon/oh-goon/pull/297) were outside this baseline.
Recheck those owners on the selected revision before extending a pilot.

### Gaps confirmed against the baseline

- The attempt checks the prepared host tool, capabilities and environment
  imports before allocating scratch. Binding an ordinary argument to a
  published output remains valid. The local and remote launch tests
  check distinct imports and exclude sibling values.
- With a valid terminal journal entry, the restart tests missed two separate
  faults. One accepted unknown worker liveness. The other ignored a cgroup
  that returned during the journal read. Both now have focused controls.
- Enforcer keeps output identity and leaves retained text with the original
  Run. Independent controls cover Plan binding, DNS changes, the download
  and comparison paths, and privacy of rejected inputs.
- Verification receipts check source, producer, member identity and
  completion summaries. Refined children must partition the parent.
  Only resumed leaves count as reused results. Fresh passes require matching
  attempt evidence. An accurate partial result remains reportable.

Four local Bubblewrap 0.11.1 launches exercised two Steps with distinct
child tools and synthetic imports. Changing only the second input left
the first process's reported token and executable tool set unchanged.
The shared mount layout included non-executable placeholders for sibling
tools. This observation covers the local command and environment only.
The [later trace comparison](WORKER_CUSTODY_TRACES.md) covers four custody
scenarios. Repeated recovery generations and physical isolation across
hosts remain open.

## WP01 threat model and scope

Start with **whose code will run, what it can reach and who will see the
result**. Include setup, dependency hooks, test collection and cleanup.
For example, a familiar test command can execute code from a new checkout
before the first test runs. Treat a checkout you would not run under your
own account as untrusted throughout that path. If the required boundary
cannot be established, leave the workload unexecuted.

This review uses [c2d5452c](https://github.com/oh-goon/oh-goon/commit/c2d5452c815c54f30c9472551cf95151dc4b3244),
including the [WP00 inventory](#wp00-source-and-evidence-inventory),
[worker traces](WORKER_CUSTODY_TRACES.md) and [Step permission pilot](#step-permission-pilot).
It scopes claims under the
[execution decision](../architecture/ADR_EXECUTION_FIRST_PROPORTIONAL_SECURITY.md).
The same admission, worker, Step, Journal and recovery owners apply across
local, scheduled, shared and Agent Runs. A schedule or successful past Run
cannot raise the next Run's trust level.

### Execution boundary

| Selection | What the operator must trust | What the selection can establish |
| --- | --- | --- |
| Ordinary verification, including omitted `execution` | Repository, commands, build hooks and native tools with the caller's OS permissions | Admission, a claimed worker, deadlines, cancellation and recorded outcomes. Direct host commands can reach host files and networks even with `egress.mode: none`. |
| [Standard Bubblewrap](AGENT_RUNTIME_OWNERS.md#current-execution-path) for a selected native Agent or candidate command | Host kernel, launcher, mounted inputs, writable scope and any broker | Namespace, mount and network restrictions for that process. A managed model request can still leave via the host broker. Other host preparation and commands keep their own boundaries. |
| Strict `purpose: cicd`, `trust_repository_code: true` or omitted | Repository and trusted host preparation, including native uv builds | Requires at least a shared host kernel boundary. Bubblewrap can match the capability demand. Actual effects also require deployment and kernel custody. |
| Strict `purpose: cicd`, `trust_repository_code: false` | Keep repository and package code outside the trusted host. Trust the selected isolation implementation and deployment. | Requires at least an application kernel. Build hooks must run inside the isolated attempt. Shared-kernel Bubblewrap cannot satisfy this demand. |
| Explicit `HOSTILE_GENERATED_CODE` in the [isolation model](../../backend/src/oh_goon/core/models/fleet_plan_isolation.py) | VM monitor, host and provider control plane | Requires a VM. Neither value of the Plan's trust boolean selects this distinct threat model. |

Strict execution also requires private filesystem and process boundaries,
enforced network policy, exact command arguments, identified runtime bytes,
disposable attempts and fixed authority after start. Each requested resource
cap needs matching enforcement. Omission leaves capacity to the executor.
The separate [TL-1 host backend](../../backend/src/oh_goon/integrations/fleet_plan_trusted_local_isolation.py)
requires original, scoped manual consent and unrestricted host networking.
It is unregistered and supplies no sandbox guarantee.

**Current strict limit.** Ordinary local admission refuses CI/CD. The
[authenticated effect path](EXECUTION_SUPERVISOR.md#frozen-work-and-remaining-qualification)
accepts only original local LACE authority with Bubblewrap. Its cgroup
owner refuses native effects because independent kernel custody is missing.
The experimental
[OpenSandbox adapter](../../backend/src/oh_goon/integrations/fleet_plan_opensandbox_isolation.py)
requires an identified CLI and image, signed endpoint, protocol, runtime and
configuration evidence, Kata or Firecracker, and deny-all egress. It cannot
enforce a requested PID cap or replace that local authority. A matching
backend, successful transport check or refusal test leaves end-to-end strict
execution **INCOMPLETE** under HUG-183. Never retry under a weaker profile.

### Principals, assets and failure cases

| Principal or event | Powers to account for | Property at risk and controlling decision |
| --- | --- | --- |
| Unauthenticated local client or stale browser tab | Can reach loopback, know identifiers and submit an old selection | Protect API reads and mutations. Health is public. Require the [local capability](../PRIVACY.md#local-access-and-network-boundaries) for domain requests. A holder can act as the local operator. Check the current parent Run, repository and object on each applicable action. |
| Untrusted source, dependency or sibling Step | Can supply paths, symlinks, executable content, large output and changing inputs, and race filesystem use | Protect workspace, tools, credentials and other Runs. Bind the admitted source and [workspace identity](ARCHITECTURE_DECISIONS.md#git-is-optional-repository-native-metadata-not-source-authority), recheck at use and grant only the Step occurrence's inputs. Capturing a tool or content digest confers no right to use it. Physical confinement depends on the selected backend. |
| Mistaken Agent, hostile instructions or misleading provider | Can influence prompts, propose commands and patches, omit failures or claim success | Protect current goals, grader truth and effect authority. Keep grader answers outside Agent evidence. Treat repository text, Skills, model output and prior observations as data. The [Step owner](AGENT_RUNTIME_OWNERS.md) enforces allowed actions and verifies results independently. |
| Competing worker, cancellation, crash or lost response | Can race claim and finish, leave descendants, interrupt writes or obscure external effects | Protect exclusive custody, capacity and durable truth. Check the observed revision at admission and original ticket at claim. Reject stale owners. [Reconcile](../SAFETY.md) uncertain effects without blind replay. Terminal state alone cannot release a reservation that needs physical closure. |
| Candidate change or stale verification evidence | Can change source, tests and proposed policy or present an earlier success | Protect membership, result accounting and publication. Use the reviewed base controls, admitted Hashmarks evidence and exact candidate. Require completed members and independent [release evidence](../CI_CD_CONTRACT.md) for the applicable decision. |

### Disclosure and lifetime

- **Before admission**, distinguish a public identifier from a grant. Protect
  the browser origin, tab storage, launch URL, process memory and private
  launch file while the server accepts the capability. The local launcher
  supplies it to the backend service. Workload commands strip its environment
  variable. Step imports, [model credentials](../../backend/src/oh_goon/core/models/agent_providers.py)
  and [OpenSandbox executor credentials](../../backend/src/oh_goon/runtime/_executor_configuration.py)
  share the [control-plane exclusions](../../backend/src/oh_goon/core/control_plane_environment.py).
  A copied value under another name or in a file is outside that protection.
- **During an attempt**, review arguments, environment, inherited descriptors,
  process output, scratch, symlinks, caches and Git metadata against the actual
  recipient. Consider DNS, proxies, remotes, indexes, build hooks and brokers
  separately from [Step egress](TEMPLATE_NETWORK_AUTHORITY.md). A permitted
  destination can observe what is sent. Bounded output can still be sensitive.
- **At inference**, the selected provider can receive task, source, Skill,
  repository evidence, tool output and feedback. Keep the existing
  [harness adapters](AGENT_HARNESS_COMPATIBILITY.md) and their separate
  qualification scopes. A fresh handoff carries selected untrusted history
  into a new Run. [Provider-held history](../AGENT_PROVIDERS.md#provider-held-history-authorization)
  can span the credential's project when enabled. Saved Pi sessions and
  signed-in Codex have separate state and recipients. Diagnostic redaction
  leaves intentional prompt delivery and reply output intact.
- **On provider failure**, a [transport observation](../AGENT_PROVIDERS.md#inspect-an-inference-failure)
  alone cannot authorize replay or a recipient change. An explicitly
  [approved alternate](../AGENT_PROVIDERS.md#approve-alternate-providers-for-a-supervised-repair)
  can receive the task, selected Skill, captured repository evidence and
  applicable feedback in a freshly admitted Run. Uncertain delivery blocks
  the switch.
- **After completion or interruption**, check lease and owner evidence before
  reuse or cleanup. Recovery authority permits only its scoped actions.
  [Journal, content store and backups](../PRIVACY.md#durable-backend-state)
  can outlive scratch and contain source or output. Inspect logs, errors,
  patches, exports, Game Tape and CI artifacts independently. The
  [Enforcer receipt](ENFORCER_RECEIPTS.md#explicitly-excluded) omits payloads
  but fingerprints, names and timing can correlate activity across Runs.

For example, vary one Step's synthetic credential while keeping the admitted
tools and other Step inputs fixed. Its intended recipient may observe the
change. A sibling without that import or a declared data dependency must
receive the same inputs. Compare those inputs separately from Run identifiers,
fingerprints and timing. A matching receipt alone cannot establish what a
child process received.

### Trusted computing base and limits

For local integrity, assume the operator, OS account, browser origin, host
kernel, filesystem and SQLite locking and durability work as specified.
Trust the loaded Oh-Goon control plane, its dependencies and the native tools
for their assigned decisions. Repository evidence relies on the loaded
[Hashmarks implementation](HASHMARKS_RELEASE_CONSUMPTION.md). Hosted results
also rely on the reviewed workflow, runner, toolchain and GitHub enforcement.
A selected strict deployment adds its provisioner, signers, executor and
isolation stack. External recipients control their own retention. Trust in
them for confidentiality gives their responses no authority over local work.

Compromised trust roots, hostile same-account peers, physical access, covert
timing and shared-resource channels, guaranteed availability, secure erasure
and rollback of external effects are outside these claims. The bounded
models do not establish native process quiescence or general information
flow. Missing evidence for a requested guarantee stays `INCOMPLETE`.

Use [focused checks](#where-to-check-a-change) with synthetic data. The
[bound selector](../../backend/tests/unit/integrations/test_fleet_plan_isolation_backends.py)
checks profile compatibility and the
[authenticated worker](../../backend/tests/unit/services/test_fleet_worker_authority.py)
checks placement at the local effect boundary. The
[provider transport tests](../../backend/tests/dependency_complete/test_agent_provider_http.py)
distinguish intended delivery from diagnostics. Run live provider, privileged
host, model and release qualification only for the corresponding claim.

## WP02 requirements and evidence

Use an invariant ID below to locate the decision that enforces a requirement
and the observation that would contradict it. The [WP00 inventory](#where-to-check-a-change)
links the implementation files. [WP01](#wp01-threat-model-and-scope) limits the
claim to the selected execution profile and disclosure recipients.

- **EL** refers to the [canonical execution lifecycle](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md).
  Its [failure matrix](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md#101-mandatory-execution-failure-matrix)
  and [deterministic tests](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md#103-mandatory-deterministic-execution-tests)
  distinguish failure before claim, during execution and after durable settlement.
- **HM** refers to the [Hashmarks SSOT](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md).
  AC numbers refer to its [acceptance criteria](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md#17-acceptance-criteria).
  The [test matrix](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md#18-required-test-matrix)
  and [producer and adapter challenges](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md#25-producer-and-adapter-conformance-retained-from-lifecycle-rev2)
  retain the full scope.

**PASS** applies only to the named observation and control in the
[review sample](#wp02-review-sample). **Recorded** points to a separately
witnessed pilot or hosted result on its original revision. **INCOMPLETE**
identifies a claim that still needs evidence. A successful refusal proves
the refusal alone. These labels add no runtime decisions or required suites.

### Architecture and execution

| Invariant and requirement | Decision owner | Positive evidence | Negative control | Qualification |
| --- | --- | --- | --- | --- |
| ARCH-PATH · EL §§7–10, 42–46, 85, 103 A–B | FleetRunLifecycle, RunExecutionSupervisor and the X0 architecture checks | [Worker process](../../backend/tests/integration/services/test_run_worker_process.py) consumes the protected admission. [Simulated Schedule dispatch](../../backend/tests/unit/services/test_schedule_runtime.py) requests distinct child IDs. A [restarted Schedule](../../backend/tests/integration/services/test_shared_plan_real_workflows.py) completes two Runs with frozen source, one per selected target. | [Custody architecture](../../scripts/tests/test_run_worker_custody_architecture.py) accepts the canonical owner through an alias and rejects an alternate execution path. [Worker authority](../../backend/tests/unit/services/test_fleet_worker_authority.py) rejects substituted placement. | PASS for these paths. INCOMPLETE for convergence across every ingress and a live strict effect under [HUG-183](EXECUTION_SUPERVISOR.md#frozen-work-and-remaining-qualification). |
| ARCH-HM · HM §§3–4, 10, AC-01–02, 13, 16–19, 24–25 | Public [integration exports](../../backend/src/oh_goon/integrations/hashmarks/__init__.py) and application startup | [Public API](../../backend/tests/unit/integrations/test_hashmarks_public_api.py) exposes the producer capabilities. | [Boundary checks](../../scripts/tests/test_hashmarks_harness_boundary_contract.py) reject private consumers, a hollow census and execution imports. [Missing producer](../../backend/tests/unit/entrypoints/test_application_hashmarks_requirement.py) stops startup before database work. | PASS for the exercised structures and startup. INCOMPLETE for the full semantic sweep. |
| ARCH-OBS · EL §§51–52, 86G/H/Q/S, HM AC-22, [Game Tape](GAME_TAPE.md#invariants) | Game Tape projection and original mutation routes | [Projection cases](../../backend/tests/unit/core/test_game_tape_projection.py) retain Plan order and Journal sequence at equal times. | An interrupted Run cannot invent results for unreported Steps. [Route controls](../../scripts/tests/test_observability_projection_contract.py) allow a harmless rename and reject a switch from GET to POST. | PASS for projection and static route controls. Browser behavior has separate [component evidence](#where-to-check-a-change). |
| SAFE-REV · EL §10, [revision semantics](../SAFETY.md#revision-semantics-and-scheduling) | RuntimeSafetyService and FleetAdmissionPlanner | [Admission tests](../../backend/tests/unit/runtime/test_revision_bound_admission.py) distinguish a real write from an empty transaction. | A durable change invalidates an earlier safety observation before admission. | PASS for the SQLite revision boundary. |
| EXEC-BOOT · ELR-010–014, §§13, 36–39, 103 H/N | RunExecutionSupervisor and the application worker | A [fresh process](../../backend/tests/integration/services/test_run_worker_process.py) consumes the original handoff and opens its database session. | Changed identity or closed transport prevents execution. [Spawn failure](../../backend/tests/unit/runtime/test_run_supervisor.py) retires submission. [Database loss](../../backend/tests/integration/services/test_run_worker_recovery.py) cannot create replacement state. | PASS on the exercised Linux process path. |
| EXEC-CLAIM · ELR-001–006, §§13, 90–91, 103 C–D | Coordinator and SQLite lease store | [Two real claimants](../../backend/tests/unit/runtime/test_execution_worker_claim.py) produce one executable winner. | Replay, stale custody, cancellation and a changed process observation fail before transfer. | PASS for the [FORMAL001](#formal001--exact-claim-refinement-obligations) claim cases. Process observations are sampled. |
| EXEC-DRAIN · EL §§25–31, 90–93, 103 I–K | Runtime supervisor and executor pool | [Runtime drain](../../backend/tests/integration/services/test_run_worker_drain.py) lets admitted work finish. [Executor drain](../../backend/tests/unit/runtime/test_executor_pool.py) preserves a bound Run. | New admission is refused. Deadline expiry proceeds through cancellation, grace, containment and reconciliation. Trust revocation invalidates placement even after trust is restored. | PASS for the exercised orderings. INCOMPLETE for general progress or descendant closure on other hosts. |

### Effects, recovery and resources

| Invariant and requirement | Decision owner | Positive evidence | Negative control | Qualification |
| --- | --- | --- | --- | --- |
| SAFE-ATOMIC · ELR-020–021, §§49–50, 92, 103 M | FleetRunLifecycle and worker settlement | [Terminal readback](../../backend/tests/unit/runtime/test_fleet_worker_settlement.py) accepts the same committed fact after a lost response. | A different fact fails. [Abnormal exit after commit](../../backend/tests/integration/services/test_run_worker_process.py) leaves the terminal result intact. | PASS for exact settlement and readback. |
| SAFE-EFFECT · EL §§19–24, 103 L, 108, [recovery rules](../SAFETY.md#recovery-rules) | RepositoryEffectExecution and RepositoryEffectRecovery | [Effect cases](../../backend/tests/unit/runtime/test_effect_boundary.py) allow retry after claim but before effect start. Report and attempt retirement roll back together. | A [dead worker](../../backend/tests/integration/services/test_run_worker_recovery.py) with uncertain effects leaves them unresolved without automatic replay. | PASS for observed crash boundaries. No guarantee of rollback or exactly-once external effects. |
| REC-TRANSFER · ELR-030–033, §§17–21, 103 E–G | Signed restart transfer and original SQLite writer | [Independent contenders](../../backend/tests/integration/test_b12d2c3b6_native_restart_witness.py) race for one predecessor. One succeeds and signed lineage survives reopen. | [Competing generic recovery](../../backend/tests/integration/test_b12d2c3b7_scheduler_recovery_races.py) cannot take signed custody. A live worker survives loss of its parent without redispatch. | PASS for the [MODEL001](#model001--recovery-and-settlement-refinement) cases with a test signer. INCOMPLETE for production issuer custody. |
| REC-CLEANUP · EL §§30–32, 97 | Supervisor and original resource owners | [Supervisor checks](../../backend/tests/unit/runtime/test_run_supervisor.py) retire the child and report its result. | Cleanup or diagnostic failure cannot replace the original result. Unproved resource closure retains capacity. | PASS for result separation and refusal. INCOMPLETE for privileged teardown. |
| CAP-CAPACITY · EL §§33, 47, 97 | SQLite reservations and Run resource verifier | [Two slots](../../backend/tests/unit/runtime/test_concurrent_execution_reservations.py) admit distinct Runs. A sibling stays active after the other's failed publication. | A third admission fails. A passive envelope cannot issue a claim. [Missing closure evidence](../../backend/tests/unit/integrations/test_run_concurrency_resources.py) cannot release the slot. | PASS for transactional accounting and simulated manager evidence. Physical enforcement is deployment-specific. |
| CAP-POLICY · EL §§81–82, [policy](../POLICY.md) | Engine policy resolution and PolicySnapshot | [Engine report](../../backend/tests/integration/engine/test_engine_policy_provenance.py) records the effective value and its selected or derived source. | [Identity controls](../../backend/tests/unit/core/test_policy_provenance.py) change only a value, only its source or only the timestamp. Only the first two change the ID. | PASS for provenance and deterministic identity. |
| CAP-NEED · [tool authority](FROZEN_TOOL_AUTHORITY.md) | Canonical Goon tool projection and workload permission ceiling | [Make and package cases](../../backend/tests/unit/integrations/test_package_script_execution_authority.py) derive the required child tools. | A forwarded command requiring an ungranted tool reports the missing permission. | PASS for projection and [materialization](../../backend/tests/unit/integrations/test_executable_materialization_authority.py), including refusal of a retargeted package binary. |
| CAP-STEP · [tool authority](FROZEN_TOOL_AUTHORITY.md), EL §39 | Step binding and attempt materialization | [Step permissions](../../backend/tests/unit/integrations/test_step_permissions.py) bind the admitted executable digest and input for this occurrence. | Binding a sibling's executable or input from that inventory is refused. | PASS for ordinary binding. [Recorded in #303](https://github.com/oh-goon/oh-goon/pull/303) for the [model and local Bubblewrap sample](#step-permission-pilot). General attenuation, expiration and revocation across backends remain INCOMPLETE. |

### Information and observation

| Invariant and requirement | Decision owner | Positive evidence | Negative control | Qualification |
| --- | --- | --- | --- | --- |
| INFO-ACCESS · [local access](../PRIVACY.md#local-access-and-network-boundaries), EL §§38–39 | Local access middleware and artifact export | [Public liveness and authenticated requests](../../backend/tests/integration/api/test_api_local_access.py) have distinct behavior. [Export](../../backend/tests/unit/services/test_fleet_run_artifact_export.py) resolves the recorded producer and repository. | Missing capability, ambiguous repository selection, unsettled producer or changed retained bytes prevent access at the relevant boundary. | PASS for request and object checks. Same-account isolation is excluded. |
| INFO-SOURCE · HM §§5–6, [source capture](AGENT_RUNTIME_OWNERS.md) | Agent authoring source closure | [Frozen capture](../../backend/tests/unit/services/test_ag02_frozen_agent_source_capture.py) admits public inputs. [Resolution](../../backend/tests/unit/services/test_agent_review_resolution.py) includes the authored dotenv example. | Grader material stays outside capture. A live dotenv file is refused before opening. | PASS for the exercised source and cache boundaries. |
| INFO-HARNESS · EL §§40–42, [native handoff](AGENT_RUNTIME_OWNERS.md#run-custody-and-native-sessions) | Agent Step delivery and new Run admission | [Cross-harness handoff](../../backend/tests/integration/services/test_native_agent_run.py) carries observations into a fresh Run and keeps the original check. | [Recapture](../../backend/tests/unit/services/test_agent_repair_source_capture.py) refuses a changed prior handoff identity, a different task or cancelled work. | PASS for scripted protocols. INCOMPLETE for arbitrary installed versions and live inference. |
| INFO-RECIPIENT · EL §39, [approved recipients](../PRIVACY.md#provider-held-conversation-context) | Provider selection, failover preflight and Step output | [Profile resolution](../../backend/tests/unit/runtime/test_agent_providers.py) uses the checked snapshot. [Protected output](../../backend/tests/unit/services/test_fleet_plan_execution_runtime.py) reaches the intended native protocol. | Reserved credential names, unauthorized history and [unapproved forwarding](../../backend/tests/unit/services/test_fleet_plan_provider_failover.py) fail. Protected text stays out of the public stream. | PASS for synthetic credentials and channels. External retention and general information flow remain outside this evidence. |
| INFO-RECEIPT · [excluded fields](ENFORCER_RECEIPTS.md#explicitly-excluded) | Enforcer v19 projection | [Receipt cases](../../backend/tests/unit/services/test_enforcer_run_receipt.py) retain import names and output identity. Changing a DNS answer changes the fingerprint. | Raw addresses and retained stream text stay out of the receipt. | PASS for the receipt projection. Names and fingerprints can still reveal changes. |
| INFO-SIBLING · EL §39, [observation and release policy](STEP_OBSERVATIONS.md#observation-and-release-policy) | Step environment binding and the observation model | [Paired preparations](../../backend/tests/unit/integrations/test_step_permissions.py) deliver the changed right input to the right Step while keeping the left input fixed. | Each sibling input must be absent in both runs. Even an empty extra binding changes the predicted visibility. | PASS for four import predictions. [Recorded in #305](https://github.com/oh-goon/oh-goon/pull/305) for [paired Linux launches](STEP_OBSERVATIONS.md#paired-observations-on-linux). Timing, arbitrary outputs and cross-provider flows remain INCOMPLETE. |
| ARCH-RECEIPT · EL §86H, [Journal authority](ENFORCER_RECEIPTS.md#why-this-belongs-to-enforcer) | Journal and `enforcer_run_receipt` | The same recorded facts produce deterministic YAML in the [receipt cases](../../backend/tests/unit/services/test_enforcer_run_receipt.py). | A substituted Plan or mismatched placement is refused. | PASS for readback. A receipt grants no permission to execute. |

### Verification, supply and cost

| Invariant and requirement | Decision owner | Positive evidence | Negative control | Qualification |
| --- | --- | --- | --- | --- |
| VER-IDENTITY · HM §§11–13, AC-05–06, 08–11, 23, EL §§79–83, 87 | Hashmarks verification selection and Oh-Goon admission | [Native membership](../../backend/tests/unit/integrations/test_hashmarks_verification_selection.py) survives transport and permitted reordering. | A different repository, stale selection, missing or duplicate member, same-version producer substitution or embedded execution authority fails. | PASS for admission. Producer selection cannot certify execution. |
| VER-CHANGE · HM-CHANGE-001, 004–008, AC-03–04, 12, 21 | [Development adapter](../../backend/src/oh_goon/integrations/hashmarks/development_verification.py) and native collection | [Changed verifier](../../backend/tests/unit/integrations/test_hashmarks_development_verification.py) retains its own nomination alongside two consumers. | A stale nomination fails. A copied fixture without a runnable target keeps its two consumers. [Related tests alone](../../scripts/tests/test_development_verification.py) cannot discharge an independently changed test. | PASS for bounded positive nominations. Consumer completeness remains unknown. The adapter uses per-member packets within one composite read. |
| VER-CORRELATION · HM §§13, 24–25, AC-08–10, 22–23 | Hashmarks source correlation and Oh-Goon diagnostic observations | [Diagnostic cases](../../backend/tests/unit/integrations/test_hashmarks_repository_intelligence.py) classify a path within the reported change scope and preserve evidence identity. | Without a reported path, locality remains unknown even if that file exists. Observer evidence grants no effects. | PASS for these observations. INCOMPLETE for general diagnostic causality. |
| VER-RESULT · OH-HM-004, EL §§75–80, HM AC-05–06, 09 | Execution shards and [verification receipts](../../backend/src/oh_goon/repository_tooling/hashmarks_verification_execution.py) | [Accounting cases](../../scripts/tests/test_hashmarks_verification_execution.py) preserve exact membership through grouping, split, retry and resume. | Missing, duplicate, extra and timed-out members cannot count as complete coverage. The [generated property](#verification-receipt-property) rejects contradictory lineage even with complete leaves. | PASS for tested terminal partitions. A resumed result is distinct from a new attempt. |
| VER-GATE · EL §§83, 98, 102, [CI contract](../CI_CD_CONTRACT.md#repository-checks-on-github) | Reviewed base controller and native collectors | [Gate controls](../../scripts/tests/test_verification_gate_control.py) bind the effective candidate, policy, producer bytes and actual executed members. | A candidate cannot approve itself or replace its own missing tests with related passes. | PASS for controls. [Recorded failure](https://github.com/oh-goon/oh-goon/actions/runs/50655671531) and [later accepted proof](https://github.com/oh-goon/oh-goon/actions/runs/50658399221) belong to different candidates. Each new PR needs its own proof. |
| SUP-DEPENDENCY · HM-DEP-001–004, AC-07, 20–21, [release consumption](HASHMARKS_RELEASE_CONSUMPTION.md) | Native uv lock and Hashmarks dependency boundary | [Metadata evidence](../../backend/tests/unit/integrations/test_hashmarks_changed_dependency_consumers.py) joins a distribution to a differently named import. | [Lock observation](../../backend/tests/unit/integrations/test_hashmarks_dependency_observation.py) detects equal-size edits and preserves unknown evidence despite current bytes. | PASS for the sampled Python cases. INCOMPLETE for equivalent coverage in other ecosystems. |
| SUP-RELEASE · [release reproducibility](RELEASE_REPRODUCIBILITY.md), [release contract](../CI_CD_CONTRACT.md) | Version authoring, Plan success verifier and artifact validator | [Exact Run](../../backend/tests/unit/services/test_m212_exact_run_app_success.py) and [managed wheel](../../scripts/tests/test_release_runtime_behavior.py) checks accept matching inputs. | Reject prior success, stale bytes and [invalid archive entries](../../scripts/tests/test_release_artifact_archive.py). [Failed version authoring](../../scripts/tests/test_m89_release_version_native_authority.py) restores owned state. | PASS for fixtures. INCOMPLETE for publication and independently reproduced artifacts. |
| PERF-BOUNDS · EL §§81, 96–97, HM-CHANGE-008 | Evidence read scope, source transport and [development admission](HASHMARKS_EXECUTION_LAYER.md#relevant-development-admission) | [Dependency preparation](../../backend/tests/unit/integrations/test_hashmarks_changed_dependency_consumers.py) reuses the captured inventory. The changed-test fix keeps the existing two-target search. | [Source controls](../../backend/tests/unit/integrations/test_hashmarks_source_facts.py) bound growth and prevent a truncated view from claiming completeness. | PASS for these work bounds. The [paired sample](#wp02-review-sample) covers a small project. Repository-wide speed and CI latency percentiles remain INCOMPLETE. |

### Formal claims and independent evidence

| Invariant and requirement | Owner and positive evidence | Negative control | Qualification |
| --- | --- | --- | --- |
| FORM-CLAIM · EL §§89–91, ELR-001–006 | [Lean custody contract](#worker-custody-pilot) includes a successful witness and uniqueness in writer order. | The original ticket loses eligibility after transfer. [Step permission controls](#step-permission-pilot) exercise sibling denial separately. | Recorded for the specified models. Native writer semantics and process observations are assumptions. |
| FORM-PROGRESS · EL §§89–92 | [TLC](#bounded-custody-interleavings) reaches concurrent work, takeover and response reconciliation under its stated weak fairness assumption. | The recorded variants admit competing claims, unsupported takeover or duplicate settlement. | Recorded for 4,394 distinct states. Quiescence can include a retained slot. Unbounded liveness and guaranteed release remain INCOMPLETE. |
| FORM-TRACE · EL §§89–94, 103 | [Independent predictions](WORKER_CUSTODY_TRACES.md) match four ordered [SQLite traces](../../backend/tests/unit/runtime/test_worker_custody_traces.py). | Hidden callback entry fails comparison even when final state could agree. [Generated sequences](#stateful-lease-and-recovery-sequences) also check cancellation and repeated SQLite transfers. | PASS for fixed native traces. Recorded for the optional generator. Repeated signed recovery and full refinement remain INCOMPLETE. |
| PROOF-INTEGRITY001 · [proof checking](#proof-integrity001--trusted-specification-and-proof-checking) | The [custody replay](#checking-a-separate-custody-proof) checks a constructive witness, the named theorem and its transitive axioms under trusted policy, then replays the imports in a fresh Lean kernel. | Changed definitions, missing or weakened proofs, stale results and failed checkers are refused. | Reviewed sources only. Hostile submissions, independent kernels and portable attestation remain INCOMPLETE. |

### WP02 review sample

The source baseline is [adf355e7](https://github.com/oh-goon/oh-goon/commit/adf355e78bcff7a9134e6f4d20209348d0b4834a).
The five groups below were sampled during development through `31590c01ee3cdc88481d795e738fe205050e6dbd`.
The reservation mismatch case ran in the last group, after the execution group.
The local review ran on Linux x86-64 with uv 0.13.3, Python 3.14.8,
SQLite 3.53.1, pytest 9.0.2 and the locked Hashmarks 0.37.0 release.
Separate reviews covered execution, capabilities and repository verification.
Independent acceptance of a candidate remains with the existing merge gate.

For a change, use the linked owner file or case with
`uv run --offline --frozen --no-sync --project backend pytest -c backend/pyproject.toml -o addopts= -q -m 'not certification and not slow and not daily'`.
These are historical samples of selected cases. Running every linked file
on a newer revision can select different cases. Each group used CPU affinity
0–1. Some groups ran concurrently, so these observations cannot establish a
speedup. Peak RSS is the maximum reported by
GNU time for a process in the group. It excludes aggregate memory use.

| Selected group | Passed | Elapsed | Peak RSS (KiB) |
| --- | ---: | ---: | ---: |
| Execution, settlement, resource and recovery cases | 249 | 270.73 s | 309,540 |
| Policy, Step, Agent, API, artifact and receipt cases | 148 | 126.59 s | 604,372 |
| Hashmarks and exact APP Run binding | 79 | 17.54 s | 221,536 |
| Architecture, verification, release tooling and gate controls | 207 | 347.43 s | 201,240 |
| Reservation mismatch, package materialization and diagnostic correlation | 10 | 2.63 s | 170,596 |

After integrating [041ecb4b](https://github.com/oh-goon/oh-goon/commit/041ecb4b6fe6112f11f9396c00bca9719c355a3a),
the ordinary Step observation and worker trace files passed three cases
on the combined checkout. The certification-only Bubblewrap case was deselected.
After integrating [b1f38ef7](https://github.com/oh-goon/oh-goon/commit/b1f38ef76485c7af4af362336603b8c37ff955bc),
the post-review ran `test_saved_shared_schedule_ticks_frozen_source_once_per_selected_target_after_restart`
with the standard local runtime. It observed no Run before the due time,
two successful targets after restart and the same result on fresh API readback.
Lean, TLC and Hypothesis replays were outside this sample. HM AC-14, AC-15
and AC-25 require a broader review of removed paths, documentation and semantics.
Their full cross-repository qualification remains INCOMPLETE.

Keep the [normal development loop](../CI_CD_CONTRACT.md#fast-feedback-and-complete-release-verification)
and the existing optional pilot commands.

The initial changed-verifier fixture returned just the two consumers.
After correction, both remain and the changed file has its own file-level
nomination from Hashmarks in the same read. Reusing the earlier nomination
after editing that file fails. A separate disposable checkout exercised
native admission and execution. All three ordinary cases passed. Changing
only the shared file's assertion then failed exactly that case while both
consumers passed. The unrelated file stayed out of the plan and the daily
case stayed deselected. The independent merge gate was unchanged.
In a second checkout, two Python tests copied a TypeScript data fixture
with a test-shaped name. Both consumers ran and passed. Hashmarks reported
the fixture's own nomination as unavailable and no frontend test was selected.

A separate two-CPU timing sample compared the baseline and WP02 adapter on
a temporary Python project with a changed source and a changed verifier.
Each version ran four groups of five calls after one warm-up per group.
The median was 102.08 ms before and 100.62 ms after with no competing
consumers. With two consumers the median moved from 146.87 ms to 147.58 ms
and the changed verifier was included. This measures nomination only, with
warm local caches and other work on the host. It cannot predict CI latency.

Five isolated mutations of the owners under test were detected against passing fixtures. Omitting either the
values or their provenance from policy identity used to escape the test.
The new controls detect each omission separately. On the custody path they
also detect accepting a worker envelope for a serial Run, treating PID reuse
as death for signed takeover and entering a cancelled recovery callback.
These are targeted controls. They give no suite-wide mutation score.

## WP03 architecture enforcement

The [WP02 crosswalk](#wp02-requirements-and-evidence) identifies the owner
of each decision. These controls extend the existing `make architecture`
checks. The review includes the [campaign control API](../AGENT_PROVIDERS.md)
introduced in [#308](https://github.com/oh-goon/oh-goon/pull/308).
Each test starts with permitted source or pairs the refusal with a permitted
case. The checks apply to authored structure. Native execution and recovery
still need the evidence in [FORMAL001](#formal001--exact-claim-refinement-obligations)
and [MODEL001](#model001--recovery-and-settlement-refinement).

| Boundary | Allowed example | Rejected example |
| --- | --- | --- |
| [Backend layers and tooling](../../scripts/tests/test_architecture_contract_adversarial.py) | A runtime module imports core. The developer CLI imports the bootstrap protocol. | Core imports runtime through a parent package. A permitted CLI import adds a second, unrelated tooling module. |
| ARCH-PATH · [Run worker](../../scripts/tests/test_run_worker_custody_architecture.py) | An alias reaches the original worker builder. The parent can submit and retain its recovery delegate. | A different module supplies a same-named function, a nested body contains the only required call, or a second control plane disables its worker. Worker bootstrap cannot rebuild the application. |
| ARCH-HM · [Public capabilities](../../scripts/tests/test_hashmarks_harness_boundary_contract.py) | A consumer imports an exported capability under an alias and uses its attributes. | A consumer imports an implementation module with the same name as an export. An adapter requests producer execution machinery. |
| ARCH-HM · [Qualification](../../scripts/tests/test_repository_understanding_qualification_boundary_contract.py) | The grader reads admitted evidence. Adapters use core vocabulary. | An adapter imports grading helpers or a qualification owner imports live repository intelligence. |
| ARCH-OBS · [Scout](../../scripts/tests/test_scout_architecture_adversarial.py) | A reader imports the Journal through the runtime package. An unrelated module can share a name prefix. | An execution owner depends on Scout or a Scout reader imports executor control alongside the Journal. |
| ARCH-OBS · [Execution timeline](../../scripts/tests/test_observability_projection_contract.py) | The handler may read campaign state. A separate POST can change it. Imported type aliases and unrelated enums are allowed. | A conflicting registration on the same router, a substituted Run or status type, or a direct Run or campaign command on the GET handler's control plane violates the read boundary. |

The [live API test](../../backend/tests/integration/api/test_api_run_lifecycle.py)
checks that rejected and successful timeline queries leave the durable
revision unchanged. It covers the exercised requests. It cannot rule out
effects in every possible helper.

The [shared source snapshot](../../backend/src/oh_goon/repository_tooling/architecture/common.py)
reuses import observations within one invocation. Python supplies relative
package spelling. Hashmarks supplies call origins and typed references.
Conditional import evidence can identify a possible forbidden dependency
but cannot establish a required call. The checks cover qualified literal
loaders and distinguish unresolved import syntax where the Hashmarks
boundary requires it. Qualified calls through a direct re-export can expose
execution authority. The checks do not prove reachability, transitive
re-exports, computed imports or arbitrary runtime dispatch. Relative
`__import__` calls that depend on runtime globals stay unresolved.

## FORMAL001 — exact claim refinement obligations

The reviewed [coordinator](../../backend/src/oh_goon/runtime/execution/coordinator.py)
and [SQLite lease store](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py)
have Git blob IDs `a8a41058683f6fa9fa3d70d1f16e27c689a47c3d` and
`23ade9ca5d5665b41e01ace2b2ccef3f1db0905f`. The admission token stays stable.
Only the exact current lease and custodian have executable authority.
The claim changes one row to `WORKER_OWNED` in the same writer transaction
that checks the queued Journal entry and reservation.

| Control and evidence | Observed result and limit |
| --- | --- |
| [Worker claim](../../backend/tests/unit/runtime/test_execution_worker_claim.py) with the original unclaimed admission | A fresh live worker in a new database session keeps the Run and token. Two competing native processes produce one winner. A stale custodian, wrong Run, absent or changed identity, reused session or replay cannot claim. |
| Journal and reservation in that same transaction | Cancellation, a nonqueued Run or an injected reservation that disagrees with the queued Run prevents claim. Supplying a worker resource envelope to a serial admission leaves the ticket usable without it. |
| [Claim observations](#formal001--observation-cut-fidelity-review) | A change before the final compare-and-swap rolls back callback writes. Later loss of liveness needs separate observation. |
| [Concurrent reservations](../../backend/tests/unit/runtime/test_concurrent_execution_reservations.py) | Distinct admissions can hold both slots. Even a matching passive envelope cannot replace a verified resource claim. A successful two-worker physical launch requires its [own environment](EXECUTION_SUPERVISOR.md#opt-in-native-capacity). |

The [Lean claim](#worker-custody-pilot) assumes serial writer order and
trustworthy observations. Its constructive witness demonstrates a valid claim.
[TLC](#bounded-custody-interleavings) checks bounded interleavings and
[generated sequences](#stateful-lease-and-recovery-sequences) exercise the
native store. If an omitted predicate is redundant with another guard in
the same transaction, record that equivalence separately from a detected fault.

## MODEL001 — recovery and settlement refinement

[Signed restart](../../backend/src/oh_goon/runtime/enforcer_lace_restart_transfer.py)
issues a new token and `RECOVERY_OWNED` custody. The caller must hold the
original database writer transaction. The store checks a positive epoch,
predecessor token and death, a fresh live successor and no cancellation.
The restart owner checks the authoritative token and epoch against the
causal Journal and advances the epoch atomically.

| Control and evidence | Observed result and limit |
| --- | --- |
| [Submission and claim](../../backend/tests/unit/runtime/test_execution_worker_claim.py) | Only the unclaimed controller can settle a failed submission. It cannot execute and loses settlement authority at claim. |
| [Exact worker settlement](../../backend/tests/unit/runtime/test_fleet_worker_settlement.py) | Terminal truth survives lost replies. Only a matching durable decision is accepted. A changed fact fails without repeating the effect. |
| [Retained reservation](../../backend/tests/unit/integrations/test_run_concurrency_resources.py) | Logical completion can leave `RESOURCE_RESERVED`. Missing or mismatched closure evidence cannot free capacity. |
| [Generic stale lease](../../backend/tests/unit/runtime/test_execution_lease.py) versus [signed takeover](../../backend/tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py) | A live PID with a different process birth can justify generic reclamation. Signed transfer requires positive death. A live or unobservable predecessor, reused live PID, stale token, wrong epoch or cancellation leaves the lease and signed history unchanged. |
| [Process races and interruption](../../backend/tests/integration/test_b12d2c3b6_native_restart_witness.py) | One competing recoverer succeeds. A crash before commit rolls back. After commit the old owner cannot replay. These cases use a historical schema and test signer. |
| [Recovery callback](../../backend/tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py) | The successor may reconcile and cannot execute ordinary work. An injected cancellation after transfer blocks callback entry. The fixture injects this inconsistent row because ordinary cancellation refuses recovery custody. |

The [bounded model](#bounded-custody-interleavings) covers one generation
of transfer. A successor does not resolve prior external effects by claiming
custody. [Database identity loss](../../backend/tests/integration/services/test_run_worker_recovery.py)
is exercised for worker reopening. Wrong-database takeover under a deployed
issuer and repeated signed recovery generations remain INCOMPLETE. The
[generated sequences](#stateful-lease-and-recovery-sequences) exercise
repeated transfers only at the SQLite boundary.

## PROOF-INTEGRITY001 — trusted specification and proof checking

Reference: [Lean proof validation](https://lean-lang.org/doc/reference/latest/ValidatingProofs/). Pin the toolchain and use its matching documentation. Treat unreviewed agent-generated proof code as potentially hostile executable build input, not harmless mathematics.

1. Independently review and freeze theorem statements and transitive definitions against normative owners. Keep the required theorem roster and acceptance policy outside candidate-controlled authority.
2. Build required modules with no errors or unapproved warnings. Inspect transitive axioms; allow only reviewed standard logical axioms (propext, Classical.choice, Quot.sound) where needed. Reject sorryAx, custom assumptions, native-computation axioms and legacy Lean.trustCompiler for externally checked proofs.
3. Evaluate lean4checker --fresh for kernel replay. It is not a hostile artifact parser or sandbox. For untrusted submissions evaluate comparator with --paranoid, independently authored trusted challenge, sandboxed solution build and independent kernels; verify prerequisites before claiming qualification. Challenge placeholders are not accepted solution proofs.
4. Isolate proof builds from credentials, private source, writable trusted policy and unauthorized network. Bind receipts to candidate, challenge, toolchain, required theorem roster and actual checker configuration.
5. Negative controls: indirect sorry, custom axiom, weakened statement, altered transitive definition, omitted theorem, impossible valid transition, stale receipt and failed checker. Require valid constructive witness and positive checker result; retain each counterexample and classify equivalent mutations.
6. Keep mathematical validity, semantic specification review and native conformance separate. Missing checker or unsupported toolchain is INCOMPLETE for any scope requiring it. Do not claim that external kernels establish OS isolation or correctness of the trusted challenge.

No new tool is installed by this specification. Benchmark focused checking on two CPUs before adopting additional gates; no automatic APP certification prerequisite.

## Reproduced experimental evidence

The [historical source listings](formal-verification-experiments/README.md) preserve five standalone Python experiments from commit `6531052524760dd264f73e6e5137a90eab5d83a4`. The table records the reported local results from 2026-12-17. These bounded experiments provide no native conformance or certification evidence.

| File | Reproduced cases and negative results | SHA-256 |
|---|---|---|
| custody_model.py | 1024 combinations, 1 accepted, 1023 rejected; each of 10 omitted guards admits 1 invalid combination; replay rejected even with either of two overlapping guards removed | 6752e9f23ba6667e3cdf446be13557f3c267ddb0c0720642f6f43ea1f961cb35 |
| custody_state_model.py | 10368 combinations, 2 accepted, 10366 rejected; 8 mutation witnesses; 144 ordered claim pairs | dcdf739b21859ddab17c6951c9c821e458a81d9b90e7a5f2a00119d1dd32ac91 |
| step_isolation_model.py | 2048 grants, 956 nonempty; 864 observation pairs, zero leaks; scope/inventory/permission mutants each 956 counterexamples; observation mutant 608 leaks | 657e2e9becfd1e862a37a03fb5cc925215a14d1f0daa9e50b5f7054742dc29dc |
| temporal_isolation_model.py | 21844 cases, 9309 noninterference pairs; disclosure 3226, expiry 176, read 15030, revocation 1232 mutant mismatches | 0bb410b6e0c9aef438a3531889056dfb1be55583f93b66e009b3f059687d29aa |
| transitive_isolation_model.py | 78124 cases, 19531 noninterference pairs; direct/hop-only/strip-label mutants 6333/1744/1744 leaking pairs and 12666/3488/6976 oracle mismatches | bf926f2f06857710c99afc1dba27ec9cde44611e41fe709f25ad146c4b0968f8 |

### Reproduce the five experiments

1. [Initialize the checkout](../DEVELOPMENT.md) with `make init` if needed.
2. Copy each Python block from the [archive](formal-verification-experiments/README.md) into a disposable directory outside the checkout. Name each file after its heading. Keep the final newline and omit the Markdown fences.
3. Compare each file's SHA-256 with the table above. Run only the matching files with assertions enabled. From the repository root, substitute each file's absolute path in the following command.

```sh
uv run --offline --frozen --no-sync --project backend python -I -S /absolute/path/to/custody_model.py
```

Use two available CPU cores for timing comparisons. The earlier 6,912-case report has no recovered source and remains unverified.

Limitations: Boolean oracle is equivalent to conjunction; typed custody omits journal/resource conditions and only models sequential orders, not real SQLite races. Static scope uses five synthetic resources. Temporal model assumes two-tick expiration and six-event bound; prior disclosure cannot be undone. Transitive model uses three Steps, synthetic labels and six-event bound; no implicit flows, derived data, arbitrary LLM transformations, cross-Run persistence, timing, filesystem or network channels. Mutations are abstract, not production vulnerabilities. Remaining work includes implicit and derived flow, native trace conformance and proof integrity. Do not combine counts into a security score.

### Archive ownership

The [original admission failure](https://github.com/oh-goon/oh-goon/actions/runs/50088980294) identified five Python files under documentation with no qualified verifier. Keep the historical listings as documentation. Place native conformance tests under their backend owner and select them through existing verification membership.

## Separation review — implementation admission


| Responsibility | Existing owner | Explicit non-responsibility |
|---|---|---|
| Normative product semantics | Existing OH-Goon domain/runtime owners and their contracts | No proof-model-driven runtime policy |
| Repository facts, impact, flat verification membership | Hashmarks public integration | No grading, scheduling or proof-result authority |
| Execution and candidate-bound evidence admission | Existing OH-Goon execution and verification owners | No new proof scheduler or second receipt store |
| Abstract mathematical specification | Development-only reviewed Lean/TLA+ pilot | No native SQLite/OS replacement or runtime import |
| Native conformance | Existing backend owner tests, native pytest and actual host probes | No self-certification by abstract model |
| Independent comparative evaluation | EvalShot where comparative scoring is actually needed | No mandatory runtime dependency or duplicate native test runner |
| Portable review methodology | agentsCookbook | No OH-Goon-specific product policy |
| Historical evidence | This handoff and source archive | No executable verification membership |

Before opening implementation PRs, inspect the current owner and overlapping work, identify the normative requirement and existing native test, then choose the smallest missing evidence. First pilot: exclusive custody at the existing SQLite lease owner. Extend its existing test module only for a demonstrated missing native case. Independently authored abstract models may predict outcomes but must not be imported by production or determine native permission. Lean/TLA+ project placement and toolchain admission require a separate reviewed decision under the existing repository ownership rules; do not assume arbitrary executable files under docs are admissible.

Dependency direction: normative requirement -> independently reviewed model and native test expectations; native implementation -> observed trace; comparison -> existing verification evidence admission. No feedback edge grants runtime authority to model, grader or repository evidence. No proof tool installation, CI gate change, new repository or new runtime dependency is authorized by this handoff alone. Archive PASS does not imply formal or native security PASS.

## FORMAL001 — observation-cut fidelity review

The [lease store tests](../../backend/tests/unit/runtime/test_execution_lease.py)
change one observation during the admitted-Journal callback. They use actual
SQLite writes and simulated processes. The coordinator's
[claim cases](../../backend/tests/unit/runtime/test_execution_worker_claim.py)
exercise the Journal decision in the same writer transaction.

| Observation at the final check | Result in the reviewed cases |
| --- | --- |
| PID changes, birth changes or becomes unavailable, or liveness fails with the same birth | Claim fails and the callback's write rolls back. The original lease remains intact. |
| Journal refuses the queued state or disagrees with the reservation | No claim or durable revision change. |
| Identity stays stable and admission is valid | The callback commits, the worker keeps the original token and the controller can no longer settle submission failure. |

The [system lease environment](../../backend/src/oh_goon/runtime/execution/lease_environment.py)
uses an OS lookup if process state is unreadable. Permission errors are
conservative. An unavailable birth identity is a separate observation.
The [two-process race](../../backend/tests/unit/runtime/test_execution_worker_claim.py)
checks actual contenders. Neither observation proves continued liveness
after the last check.
