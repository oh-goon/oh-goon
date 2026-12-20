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
starting Lean. A change to this pin requires review of the definitions and
obligations. This detects drift within a trusted test checkout. A party able
to replace the test itself can also change the pin.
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

The Lean modules are test inputs outside the wheel, consumed only by the
[opt-in runtime test](../../backend/tests/unit/runtime/test_worker_custody_proof.py).
The proof has no runtime imports. The ordinary change check selects the test
through its direct fixture references and records deferred native qualification.
Only an explicit Lean replay supplies proof evidence. The test uses Linux x86-64, Bubblewrap and the
[official Lean 4.37.1 distribution](https://github.com/leanprover/lean4/releases/tag/v4.37.1).
Check the archive against the published SHA-256 before extracting it outside
the checkout. With the archive and extracted directory together, set
`TOOLS` to their absolute parent directory.

```sh
(cd "$TOOLS" && printf '%s  %s\n' \
  dd354d8f12414de3ca9c53290c70c38f4272bd6d6c9b659da24fd3438873bea1 \
  lean-4.37.1-linux.tar.zst | sha256sum --check) &&
OH_GOON_LEAN_ROOT="$TOOLS/lean-4.37.1-linux" \
  uv run --offline --frozen --no-sync pytest -m certification \
  tests/unit/runtime/test_worker_custody_proof.py
```

The test checks compiler commit `6be762c4573d467cf3159beda61a8e74cc269a36`,
compiles the specification before the proof, then checks `WorkerCustody.verified : WorkerCustody.Contract` in a
fresh invocation. Lean treats warnings as errors and checks that the combined
theorem has **no transitive axioms**. Bubblewrap clears the host environment and mounts
only the source copies, toolchain inputs and supporting system files.
The build uses a private network namespace and disposable module storage. This is a
reviewed-source pilot. Independent checking of hostile builds remains open.
A skipped or missing toolchain supplies no proof.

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

## Stateful lease and recovery sequences

The [optional Hypothesis test](../../backend/tests/unit/runtime/test_worker_custody_stateful.py)
creates a fresh database for each generated sequence. The controller, worker
and recovery caller share simulated process observations and use separate
database sessions. The real [coordinator](../../backend/src/oh_goon/runtime/execution/coordinator.py),
[lease store](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py) and
[Journal](../../backend/src/oh_goon/runtime/journal.py) make the decisions.

- Vary the admission token, owner session, phase and process birth. Try
  duplicate claims and cancellation before or after a successful claim.
- Abort a settlement after writing its Journal events. Check rollback and
  retry cancellation with the same session. A second finish must be refused.
- Exercise lease transfer after simulated death, with a live predecessor,
  with a stale token and with an aborted transaction. After transfer, only
  the original recovery session may perform recovery work. A fresh database
  session in the same simulated process cannot reuse the recovery ticket.
  Neither the previous worker nor the recovery caller may execute.
- Compare the retained lease, durable revision and Journal events across
  refusals and rollbacks. Observe callback entry separately from commit.

This pilot exercises the storage transfer primitive with a synthetic
predecessor. The [signed restart tests](../../backend/tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py)
own issuer and epoch validation. The [real two-process race](../../backend/tests/unit/runtime/test_execution_worker_claim.py)
remains independent. A finite sample cannot establish complete model conformance.

### Reproduce the generated sequences

From `backend/` after the locked backend install, set `SCRATCH` to an
absolute temporary directory outside the checkout. The first invocation can
fetch the pinned [Hypothesis](https://hypothesis.readthedocs.io/en/latest/stateful.html)
tool through uv. Add `--offline` to subsequent invocations with a warm cache.
The default install and committed lock are unchanged.

```sh
HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hypothesis" \
  uv run --frozen --no-sync --with hypothesis==6.177.1 python -m pytest \
  -m certification --hypothesis-seed=21704 \
  tests/unit/runtime/test_worker_custody_stateful.py
```

The recorded replay used Python 3.14.8, Hypothesis 6.177.1 and sortedcontainers
2.4.0 with `max_examples=50`, `stateful_step_count=10`, `deadline=None`
and `database=None`. A skipped probe leaves the generated sequences unverified.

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
uv run --offline --frozen --no-sync pytest \
  tests/unit/runtime/test_execution_worker_claim.py::test_worker_claim_transfers_custody_once_without_changing_admitted_work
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

## Work packages

These dependencies describe the order of the proposed research. A focused regression test for an existing contract can land independently. Keep Lean, Hypothesis and TLA+ optional while evaluating which gaps they close and how much they cost to run.

| ID | Deliverable and acceptance | Prerequisites |
|---|---|---|
| WP00 | Pin accessible revision; inventory actual owners, checks, tests, existing proofs, open work and gaps; record exact source references and baseline results | none |
| [WP01](#wp01-threat-model-and-scope) | Threat model and scope for ordinary and strict execution, trusted components, attacker powers and exclusions | WP00 |
| WP02 | Crosswalk existing normative requirements to invariant IDs, owner, evidence, negative control and qualification status; no duplicate normative registry | WP01 |
| WP03 | Extend existing architecture checks for uncovered ownership and dependency violations; demonstrate allowed and forbidden cases | WP02 |
| WP04 | Pilot Hypothesis properties and stateful tests against real owners; retain minimized failures and deterministic reproduction | WP02 |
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

## Invariant inventory seed

WP02 must crosswalk these topics to existing requirements rather than declare them new runtime semantics.

- ARCH: single execution path, unique semantic owner, allowed dependencies/public APIs, read-only Game Tape and frontend observation paths, Hashmarks boundary.
- EXEC: immutable admission, exclusive ticket claim, stale/replayed ticket rejection, ordered Steps, cancellation, terminal truth, exact candidate identity.
- CAP: resource-scoped permissions, attenuation, no self-granted authority, revocation, expiration, capacity conservation.
- INFO: cross-Run, repository, agent, Step, credential and private/public isolation; authorized disclosure and observation policy.
- REC: crash consistency, atomicity, linearizability of claims, causal ordering, uncertain effect quarantine, no blind replay, cleanup and concurrent recovery.
- FORM: safety, conditional liveness, termination, determinism of pure transformations, idempotence only where specified, trace refinement, proof fidelity and non-vacuity.
- VER: negative controls, independent oracle, candidate/policy/tool/environment identity, no stale evidence or gate bypass.
- SUP: dependency provenance, artifact integrity, reproducibility, trusted toolchain.
- PERF: bounded verification cost, no redundant reads or analyses, reproducible two-core comparisons.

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

## WP02 security authority crosswalk (partial)

These are existing contract obligations, not new runtime policy or established proof results.

| Candidate invariant | Normative/current owner reference | Required positive and negative evidence |
|---|---|---|
| SAFE-REV | [Safety](../SAFETY.md): revision-bound safety cut and admission CAS | Current revision admits; intervening durable mutation invalidates stale proof |
| SAFE-EFFECT | [Safety](../SAFETY.md): generic effect attempt and recovery | Claimed effect progresses; uncertain EFFECT_STARTED cannot automatically replay or roll back |
| SAFE-ATOMIC | [Safety](../SAFETY.md): lifecycle and session finish | Successful owned commit; injected transaction failure/lost response cannot split lease and terminal truth |
| CAP-POLICY | [Policy](../POLICY.md): immutable PolicySnapshot | Correct precedence and deterministic identity; adapter cannot independently change defaults |
| CAP-STEP | [Frozen tool authority](FROZEN_TOOL_AUTHORITY.md): per-Step subset | Authorized Step receives its tools; sibling cannot inherit run-wide inventory or another Step's secrets |
| CAP-NEED | [Frozen tool authority](FROZEN_TOOL_AUTHORITY.md): discovery is not permission | Declared permitted need executes; discovered but unauthorized executable is refused |
| INFO-HARNESS | [Agent runtime owners](AGENT_RUNTIME_OWNERS.md): fresh admission and untrusted prior context | Authorized bounded handoff works; native session/readiness or model text cannot grant effect authority |
| INFO-SOURCE | [Agent runtime owners](AGENT_RUNTIME_OWNERS.md): source closure privacy | Public fixture captured; private answer subtree and live dotenv refused/omitted as specified before acquisition |
| INFO-RECEIPT | [Enforcer receipts](ENFORCER_RECEIPTS.md): privacy-safe projection | Permitted variable names and identities retained; raw imported values and resolved addresses absent |
| ARCH-RECEIPT | [Enforcer receipts](ENFORCER_RECEIPTS.md): Journal authority | Same frozen facts project deterministically; receipt cannot authorize execution or overwrite canonical outcome |

The [Step permission pilot](#step-permission-pilot) checks the per-occurrence
grant boundary. WP07 separately compares permitted observations when a sibling's
protected input changes. State the timing and disclosure assumptions explicitly.

Use the [WP00 inventory](#wp00-source-and-evidence-inventory) to find implementation owners and baseline checks. This crosswalk does not establish exactly-once external effects.

## FORMAL001 — exact claim refinement obligations

Source inspection at the reviewed baseline: coordinator blob a8a41058683f6fa9fa3d70d1f16e27c689a47c3d; SQLite lease blob 23ade9ca5d5665b41e01ace2b2ccef3f1db0905f (links in WP00 inventory).

The admission token remains stable on claim. Authority is the exact current lease and custodian, not token equality. Model Run, token, phase, session, PID, birth identity, cancellation, queued status and selected resource admission. The coordinator rejects recovery-only tickets and requires queued Journal state and matching concurrency in the original writer cut. The store checks exact lease equality, fresh PID/session, positive liveness, resource claim where applicable, then reobserves claimant identity before the SQL CAS. Successful claim changes custody to WORKER_OWNED; rowcount must equal one.

| Control | Expected claim result |
|---|---|
| Exact unclaimed admission, fresh live worker, matching resource evidence | Accepted |
| Same original admission presented after successful claim | Rejected |
| Same token with stale custodian/session/birth | Rejected |
| Different Run or missing lease | Rejected |
| Cancellation before claim writer cut | Rejected |
| Nonqueued Journal state or mismatched concurrency | Rejected |
| Same PID or same database session as predecessor | Rejected |
| Final pre-CAS observation detects a changed PID, changed birth identity or failed liveness check | Rejected |
| Missing/mismatched required concurrent resource witness | Rejected |
| Worker envelope without concurrent admission | Rejected |
| Two competing claims against same original admission | At most one succeeds |
| Two distinct independently authorized admissions | May both progress under selected capacity |

Lean pilot: prove that a successful claim changes phase and exact custodian, that replay of the original lease cannot succeed, and that accepted claims preserve Run/token identity. Include a constructive successful claim witness. The [TLC pilot](#bounded-custody-interleavings) interleaves claim, cancellation and competing claims in writer order. The [Hypothesis pilot](#stateful-lease-and-recovery-sequences) exercises invalid identity and phase fields separately from real process races. Negative controls: remove phase/exact predecessor check, cancellation fence or identity reobservation independently; demonstrate the relevant oracle rejects each defect. Do not assume a missing SQL predicate necessarily permits a defect if another guard in the same writer cut still prevents it; classify redundant/equivalent mutations separately.

The model must explicitly assume the native transaction semantics and trustworthy process/resource observations; it cannot prove the SQLite implementation or kernel from an abstract atomic transition. Recovery-only and finish-only submission settlement are distinct from executable worker custody. No exactly-once external effect guarantee. The [worker custody pilot](#worker-custody-pilot) checks the scoped claim properties above.

## MODEL001 — recovery and settlement refinement

Source: the pinned SQLite lease owner and coordinator listed above. Ordinary worker claim preserves token; recovery transfer instead creates a successor token and RECOVERY_OWNED custody. Do not reuse the claim theorem for recovery. The recovery transfer requires the original database, caller-owned writer transaction, exact Run/predecessor token, positive predecessor death (PID reuse or unknown liveness is insufficient here), fresh live replacement, no cancellation and successful CAS. The supplied predecessor epoch is validated as positive and returned in lineage; this method alone does not establish equality to an authoritative epoch. The [restart transfer owner](../../backend/src/oh_goon/runtime/enforcer_lace_restart_transfer.py) checks the predecessor epoch and token against the causal Journal and advances the epoch in the same transaction. Start with the [existing atomic transfer cases](../../backend/tests/unit/runtime/test_b12d2c3b5_atomic_restart_transfer.py) for wrong epochs, stale predecessors and rollback.

| Control | Required outcome |
|---|---|
| Original unclaimed controller settles submission failure | Finish-only; no executable custody |
| Controller tries submission settlement after worker claim | Reject |
| Exact worker performs terminal settlement | Atomic canonical mutation and lease settlement |
| Concurrent worker finishes logically | RESOURCE_RESERVED persists until native closure |
| Resource closure is absent or mismatched | No slot release |
| Recovery predecessor still live or liveness unknown | Reject transfer |
| Recovery predecessor PID reused by live process | Reject transfer in this specific transfer path |
| Wrong database or stale predecessor token | Reject transfer |
| Two recovery attempts race on same predecessor | At most one successful CAS |
| Recovery successor attempts ordinary execution mutation | Reject |
| Recovery custody cancelled before recovery mutation | Reject |
| Lost response after committed settlement | Reconcile durable facts; do not blindly repeat effect |

The [TLC model](#bounded-custody-interleavings) distinguishes execution, recovery and finish-only settlement from resource retention. Lean should prove preservation of Run identity, revocation of predecessor authority, and non-executability of recovery custody in the declared abstraction. Native tests must cover actual writer transactions and verified closure. A reused PID can justify reclaiming a generic stale lease. Recovery transfer requires positive evidence that the predecessor died. Evaluate these cases separately. The [pilot](#worker-custody-pilot) identifies the modeled subset and corresponding native tests. Other rows remain proposed controls.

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

The pinned claim implementation observes process identity before the transaction and again after the admitted-Journal callback, immediately before CAS. Preserve these as distinct observations in the abstract model. Do not equate an initial positive observation with a permanent process guarantee.

| Proposed control | Required native observation |
|---|---|
| Initial valid claimant, PID changes during admitted callback | Claim rejected; no custody transition |
| Initial valid claimant, final birth identity differs or is unavailable | Claim rejected; no custody transition |
| Initial valid claimant, final liveness check returns false with unchanged PID and birth identity | Claim rejected; no custody transition |
| Callback rejects admission | Transaction fails; no successful custody transition |
| All observations stable and admission valid | Worker custody accepted; original token retained |
| Original submission owner attempts settlement after claim | Rejected by exact custody check |

Check existing coordinator, lease and recovery tests before adding cases. Use the coordinator for Journal semantics and the lease store for custody. The [system lease environment](../../backend/src/oh_goon/runtime/execution/lease_environment.py) reports a Boolean liveness result. If it cannot read the process state, it falls back to the OS lookup and treats permission errors conservatively. An unavailable birth identity is a separate observation.

For deterministic tests, vary one fake process observation at a time against real SQLite. Check that the callback ran, rejected claims rolled back its writes and the original lease remained intact. Verify that a valid claim commits and revokes the submission owner's authority. These tests cover the transaction. Qualifying actual OS observations requires a separate native process test. The model assumes atomic CAS and makes no guarantee about liveness after the last observation.
