# Execution supervisor convergence

Oh-Goon retains one FleetRun lifecycle and distinct, nested lifetime owners.
Run submission is owned by `RunExecutionSupervisor`; individual native commands
and repository qualification batches use the existing command owner. A test
batch's process supervision is not another product FleetRun admission route.

## Native CLI campaign submissions

The same Run worker and Step command owner supervise OpenCode and Pi
catalog submissions. The runtime probe runs the selected executable with
`--version` in the minimal filesystem without network or task input. Only
the admitted headless submission receives host networking
(`host_unrestricted`). This does not restrict traffic to a destination
allowlist. The process receives a disposable home, the public runtime,
a fixed tool policy and the captured input over stdin. Only this process
receives the selected CLI's own global settings and native account access.
The recorded isolation evidence identifies the selected CLI's read-only
settings and authentication access. OpenCode session storage is disposable.
Historical receipts retain their original writable-account designation.
A changed configuration requires a fresh selection.

A headless implementation requires the matching candidate, scope and
admitted implementation directories. Only those directories are bound
under `/workspace`. Shell tools, arbitrary external paths and additional
tool servers are excluded. Review, adjudication and proposal keep an empty
workspace and deny tools. Apply, Git, Hashmarks and verification keep their
own isolated filesystem and network policies without account access.
A model response cannot settle the Step without exit and cleanup evidence.

## Native attempt recovery

The Step owner observes structured protocol events. Eight consecutive
retries or 180 seconds without a completed tool call or turn stop a
headless streaming attempt. The original command owner terminates its
owned process group, waits for quiescence and records the physical exit.
Caller cancellation always wins. No process-name search authorizes a signal.

The admitted Step policy controls retry count and delay. A typed interruption
or temporary failure before submission can repeat a read-only role only
after verified cleanup and unchanged repository evidence. The original Step
deadline includes the retries. The Journal retains each physical attempt.
Rate limits use the separate provider policy below. An ambiguous write,
unverified cleanup, expired authority or a persisted session stops replay.

A dead Run worker is a separate failure. Scoped recovery reconciles the
original lease and effects. Missing settlement stays unresolved. Only
an approved campaign with complete evidence can advance to a successor.

## Review-only recovery

The existing supervised campaign owner commits a model switch before
admitting its exact successor. The Step owner records bounded OpenCode
refusal and retry timing facts. It never authorizes another process.
The [selection policy](../AGENT_PROVIDERS.md#retry-a-rate-limited-native-review)
requires a fresh disclosure approval for a closed campaign. A deterministic
successor ID binds that approval to one terminal decision. Journal admission
revalidates the original successful implementation and verifier, the
failure, current effects and the exact review identity. The successor
cannot select any phase except review. Its deadline grants no additional
time to the parent or permission to write.

## Detached Runs and native observation

Agents and operators must use these native lifecycle interfaces instead of
shell supervision (`setsid`, background jobs, temporary result files, or
sleep-polling):

1. **Start the service.** `oh-goon run <run.yml> --detach --no-input --json`
   returns the unit name and status and log commands when the systemd user
   manager accepts the service. The child reports Run admission and completion.
   Missing `systemd-run` or service refusal leaves no foreground fallback.
2. **Identify the Run.** For ordinary work the service receipt includes
   `observe_command` and the exact `fleet_run_id`
   (allocated before launch and handed to the child through the
   existing `--fleet-run-id` handoff). No discovery inference is
   needed. A milestone request can reuse a previous decision. Its service
   receipt identifies only the unit. Read the actual campaign ID and linked
   Runs from the child result in the unit log.
3. **Observe progress.** [Follow the timeline](../QUICKSTART.md#follow-a-detached-run)
   from the Journal. `runs logs` reads transient output and can return
   `UNAVAILABLE` (exit 3). Confirm settlement with `runs show` and
   `runs steps` for the same ID. Stopping observation does not cancel work.
4. **Recover:** an interrupted Run is reconciled with
   `oh-goon runs reconcile <run-id>`; uncertain repository effects
   quarantine and are inspected with `oh-goon dev effect-quarantines`.
   Acknowledgement (`dev acknowledge-effect`) requires evidence that the
   repository is in a known safe state and that any recovered candidate
   was verified independently — candidate acceptance and Run outcome
   remain separate facts.

Liveness and progress are separate facts. During a native agent Step,
liveness is process supervision (the harness process is alive); progress
is explicitly unknown unless the harness reports tool activity, which
arrives only as an untrusted claim (`NativeAgentObservation`). The
timeline therefore shows advancing elapsed time and deadline remaining
for active Steps, but never infers productive progress from CPU use or
process presence. Native harnesses own their configuration and
authentication; OH-Goon never reconstructs harness progress streams.

## Run submission and durable authority

[`FleetRunControlPlane`](../../backend/src/oh_goon/services/fleet_run_control_plane.py)
captures explicit worker configuration before admission, then submits the exact admitted `ExecutionTicket` through
[`RunExecutionSupervisor`](../../backend/src/oh_goon/runtime/execution/run_supervisor.py)
to one fresh native Run-worker process. The supervisor owns bounded active Run
observations and process-local failure reporting; its observer thread runs only
the existing native command owner. It accepts a prepared `RunWorkerLaunch`,
never a Fleet execution callable or a reusable worker pool. The conservative
one-active-Run limit remains the default per runtime. Explicit native capacity
is described below. Its
`ACCEPTING → QUIESCING → CLOSED` states control local submission; they are not
durable Run status.

The [SQLite execution lease](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py)
also defaults to one live execution across runtimes sharing that database. A
second runtime, different repository or another native profile does not bypass
that atomic lease. Busy refusal prevents a second admitted worker/Step; supported
preflight and source capture may already have occurred before final admission.
It is not a claim of zero preparatory processes or source transport.

### Opt-in native capacity

`ApplicationRuntime.build(run_concurrency=...)` selects the bounded two-Run
contract in the [current architecture decision](ARCHITECTURE_DECISIONS.md#explicit-capacity-for-two-independent-native-runs).
It requires an already selected native aggregate slice, full worker ceilings
and controller reserve, headless owned Pi/Bubblewrap candidates, and one
original controller/session/database. Same-subject candidates require the exact
admitted parallel task and candidate-local custody. A third request is busy; another runtime
cannot borrow a slot. DIRECT and global mutation fences still consider every
retained execution lease. There is no queue or automatic capacity promotion.

The original supervisor launches each fresh worker in a distinct native scope.
A deferred sealed scope intent describes requested authority; the child
establishes its actual native scope before opening SQLite or claiming the
ticket. A separate bounded readiness exchange lets the original parent pin the
kernel witness before acknowledging the child. This exchange grants no Run
result. The native owner verifies limits and the shared aggregate identity;
scope movement that abandons caller limits remains refused.

Logical Run completion and physical scope retirement are different facts. An
opt-in lease retains a non-executable resource reservation after logical
completion. The original native owner establishes quiescence, and the original
lifecycle appends the scoped resource observation before releasing that exact
reservation. Failed cleanup retains its original callback/witness for bounded
retry. A successful sibling or consumed diagnostic cannot clear uncertainty.
For a dead nonterminal worker, scoped recovery retains failure/unknown history
before resource settlement; no parent exit manufactures success or rollback.

Restart follows the same original lease and native scope intent. Lost native
witnesses remain unknown. Any environment-specific manager/journal witness is
qualified separately; neither an absent unit/path nor a loaded-looking process
name is sufficient. Native advertised executable artifact identity is not
loaded-image attestation. Candidate writer/output retention remains with its
existing workspace owner even when CPU-scope closure is known.

Eligible repository targets may run in parallel beneath one claimed worker through
the existing [target scheduler](../../backend/src/oh_goon/services/fleet_target_scheduler.py)
and admitted Plan policy. This is distinct from admitting multiple Runs. Current
Agent ingress requires one candidate repository and one frozen native selection;
general target parallelism does not enable mixed-harness native overlap.
Independent databases have separate authority domains, not a shared capacity or
workspace lease. Choosing another store cannot prove an older writer quiescent or
authorize concurrent mutation of its workspace. Select one shared `OH_GOON_DB`
for commands that mutate shared targets, or use explicitly disjoint writable
workspaces. A busy CLI refusal retains `EXECUTION_BUSY` with diagnostic stage
`execution_admission`; the Plan is not thereby invalid. Inspect the original Run
through fresh read-only commands, wait for it to settle, then request a fresh
admission. There is no automatic waiting queue or replay. The Make test CPU
governor supplies no production-wide capacity guarantee for independent CLI
invocations or state roots. See the [native concurrency scope](AGENT_HARNESS_COMPATIBILITY.md#native-concurrency-boundary).
Its [scoped admission proof](AGENT_HARNESS_COMPATIBILITY.md#scoped-native-admission-qualification--2026-11-06)
checks refusal while the original worker is alive and fresh admission after
settlement; it does not qualify overlapping native Runs or expand capacity.

The internal [`_application_worker`](../../backend/src/oh_goon/_application_worker.py)
entrypoint verifies a bounded sealed-descriptor handoff, establishes the loaded
Hashmarks identity, and reopens the existing SQLite database with a fresh
process-local session. `ExecutionCoordinator.claim_fleet_worker` atomically
checks the exact Run/token/predecessor/session/PID/birth and transfers
`ADMITTED_UNCLAIMED` custody to `WORKER_OWNED`. Only then does minimal worker
composition construct the existing `FleetRunExecution`. It activates the
original `ExecutionSession`, schedules targets/Steps and delegates
terminalization to `FleetRunLifecycle`. SQLite leases and Journal facts remain
authoritative; a stale parent or replayed ticket cannot activate executable work.

Accepted Fleet operation reports remain current for their original admitting
control session and their actual worker writer. The Journal derives that
freshness context from the exact accepted Run binding; durable fact provenance
still records the worker's fresh session. A restarted runtime gets a new session
and sees those results as stale, and later operation invalidation still applies.

Submission failure after admission is settled through the admitted lifecycle
owner's restricted finish-only session, coupling terminal state and lease/capacity
settlement while custody remains unclaimed. A process exit, lost observation
channel or supervisor diagnostic cannot manufacture a
terminal Run result. Native harness sessions remain below Step/Attempt and do
not own Run admission, recovery or durable truth.

If observation fails after CLI admission, the diagnostic retains the original
state-conflict code and `run_observation` stage. Inspect that Run's handoff and
use the matching runtime's scoped recovery after establishing original-process
quiescence. This error is not a Plan repair request or proof that retrying is
safe; it supplies no terminal-outcome or cleanup authority.

### Second-terminal cancellation

`oh-goon runs cancel RUN_ID` opens observation-only state and addresses the
original managed backend recorded in `FleetRunDetail.application_launch`.
Managed receipt issuance proves the admitting process is that backend;
an inherited launch context cannot label a child as the original controller.
Launch observations keep the spawned launcher/reloader process separate from
the actual backend runtime process reported at API startup. Native Uvicorn owns
development reloads; each replacement API process reports its own birth under
the existing service generation. Run receipts retain the exact API process
that admitted them, so a replacement cannot receive control for its predecessor.
The existing launch owner proves the current generation, observed loopback
endpoint and backend process birth; its generation-bound local-access store
supplies HTTP authorization. No ambient endpoint or token selects a controller.
The existing cancellation API accepts an optional expected launch and the
original SQLite observation context. `FleetRunLifecycle.cancel` verifies them
inside its original write transaction before cancellation or idempotent replay,
including the receiving backend's own native process birth. A copied state
file or restarted backend cannot redirect the request to a different owner.
For a browser request without a body, the same writer checks the managed Run's
recorded controller against the receiving backend before cancellation or replay.

The original lifecycle still owns lease cancellation, Journal ordering,
recovery-only custody refusal and terminalization. The CLI sends once and
reports confirmation separately from physical cleanup. An unmanaged waited
CLI Run has no such endpoint and returns `CONTROL_OWNER_UNAVAILABLE`; Ctrl-C
in the original terminal retains its existing cancellation path. An ambiguous
transport response stays unconfirmed and requires original Run readback.

### Controlled shutdown

`ApplicationRuntime.shutdown()` first quiesces admission, then stops Schedule
production and lets already-admitted work finish. The default drain budget is
30 seconds, followed by durable Run cancellation and a five-second cancellation
grace. Remaining work is contained by the existing native command owner, with
one-second TERM grace and a ten-second containment wait. Callers may pass
explicit shutdown budgets; `drain_timeout_seconds=None` explicitly selects an
unbounded drain. `wait_for_runs=False` skips the initial drain, while preserving
durable cancellation, grace, containment and recovery.

Final admission registers a process-local pending submission inside the original
SQLite writer cut. It can launch after quiescing if admission won the ordering;
later admissions roll back. Capacity waits only probe the same supervisor and
never retain its lock. Runtime drain and an executor's `DRAINING` admission mode
remain separate: draining an executor preserves its existing placement.

Shutdown callers serialize through the existing runtime lifecycle. An incomplete
shutdown remains `QUIESCING`, reports its failure, and can be retried. Native
worker-group retirement does not establish Step-group quiescence. The original
recovery owner checks retained custody, positive predecessor death and known
native process scopes before reconciliation. Native session retirement may use
the remaining containment budget outside SQLite; the canonical recovery writer
then revalidates custody and quiescence before mutation. A terminal Run still
needs its original resource proof before runtime closure. Database or containment uncertainty
cannot become a fresh database, fabricated cancellation or `CLOSED` runtime.
Unsettled external effects remain unknown or quarantined; a forced process exit
never proves rollback.

Run terminalization can commit before automatic reconciliation settles every
effect. Startup and scoped worker-exit recovery resume the original Run's
durable reconciliation until its automatic effects settle and its completion
fact commits. Stable operator-required outcomes retain their original
quarantine, and reconciliation preserves the terminal Run disposition.

Worker bootstrap reports distinct, fixed diagnostic cuts for handoff refusal,
runtime identity, database authority, claim refusal, composition, execution and
observed cancellation. Supervision separately reports spawn, abnormal exit and
containment failures. Safe Run/PID/birth correlation does not expose claim
material. Cleanup and display failures remain separate from the original Run
outcome; the bounded failure mailbox is diagnostic, while the Journal retains
durable truth.

## Frozen work and remaining qualification

The [canonical lifecycle requirements](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md)
define the same supervisor's fresh-process boundary and single-use custody claim.
[HUG-180](https://linear.app/hugloss/issue/HUG-180) implements that cutover;
[HUG-181](https://linear.app/hugloss/issue/HUG-181) owns the native worker
crash, drain, cancellation and recovery matrix. Qualification is specific to the
actual OS, filesystem mode and workload exercised; installed-harness, privileged
provider and deployment guarantees do not follow from portable process tests.
The broader lifecycle audit remains
[HUG-183](https://linear.app/hugloss/issue/HUG-183). This process-boundary change
does not certify the complete normative matrix or a physical deployment host.

The worker consumes frozen admitted work and opens its own valid runtime/SQLite
resources. It does not resolve Plans, reselect Hashmarks evidence, place work or
reserve capacity. Spawn failure and exit before claim settle through the existing lifecycle.
After claim, a nonterminal dead worker remains visible to canonical recovery;
the original parent cannot steal its custody. Worker exit and IPC are observations;
SQLite/Journal remain durable truth. Drain, cancellation and forced containment
must reuse existing effect/result owners, without competing command cleanup.
Local, CI/CD, scheduled, agentic, ML and application-source Runs converge on this
same custody boundary. Spawn-to-claim and claimed-bootstrap timings are bounded
diagnostic observations; they grant no execution or completion authority.

For the inspected local Bubblewrap/LACE backend, strict native effects require
independent kernel custody as well as the deployment's enrolled Fleet authority. The current
[cgroup effect owner](../../backend/src/oh_goon/integrations/_fleet_plan_cgroup_resources.py)
refuses allocation, attachment and teardown unconditionally: it has no production
branch that admits independently provisioned kernel custody.
Installed Bubblewrap, a writable delegated cgroup, a complete-looking scope or a
successful ordinary Run cannot satisfy this boundary. The maintained
[live-kernel refusal witnesses](../../backend/tests/native/test_co_r3u2b2b2a_native_refusal.py)
prove non-issuance on the exercised host; they do not qualify strict execution.
Likewise, a CI/CD-labelled test using `standard_local=True` proves the ordinary
worker route only. OpenSandbox VM execution has separate attested transport, but
the current authenticated Fleet
[effect-authority hook](../../backend/src/oh_goon/services/fleet_run_lifecycle.py)
accepts only the original local LACE provisioner with Bubblewrap and explicitly
refuses a remote substitute. Transport support or remote attestation alone
therefore cannot establish canonical strict-Run convergence. Remote deployment
availability and physical conformance remain untested here. HUG-183 still requires
an actual strict admission, placement, claimed worker and native effect in one
qualified, explicitly selected deployment.

Native ingress also captures the existing scoped Git command owner's exact
workspace and resolved native selection. The worker restores that same owner
with its admitted isolation backend and the canonical workspace pin; it never
loads the provider catalog again or substitutes unrestricted Git. Only the
owned native callable and its exact read-only observation binding are
transportable. Arbitrary callbacks, altered observation bindings, termination
callbacks and phase-specific repair contexts refuse before admission. Native
ingress also refuses a workspace/profile that differs from that scoped Git
owner before native preflight. Native
session IDs and late service notifications cannot change this Run's worker
custody or another Run's frozen selection.

Live output and terminal transport stay nonblocking. Bounded loss counters and
a best-effort final capture summary expose dropped observations; a missing final
summary leaves capture completeness unavailable. These diagnostics carry no Run
result or custody authority, and parent/display loss does not synthesize terminal
EOF or cancellation.

## Common command owner

`oh_goon.engine.command.run_command` is the common process owner. It owns process-group creation, output draining, cancellation, timeout cleanup, and non-exportable control environment.

After its canonical claim, the fresh Run worker explicitly binds this command
owner's child-custody default. Native Git, uv, preparation and Step commands all
receive that lifetime; an explicit independent lifetime remains explicit. A
forked process does not inherit a binding for another PID. The Run worker itself
keeps `parent_death_signal=False`, so loss of the control parent does not kill
healthy admitted work.

On supported Linux hosts, the existing exec guard owns a passive native
guardian using pidfds. It preserves the actual command PID, process group,
invocation, environment, terminal and child-wait semantics. The guardian retains
only kernel custody handles, with no workload environment or stdio. While the
original command owner lives, that owner alone performs cleanup and acknowledges
quiescence. Positive owner death
lets the guardian contain its original group. This is an emergency lifetime
boundary, not an effect-result authority or a second Run executor. Arbitrary
detached work and separately owned services require their actual native owner;
process-group evidence cannot certify a container or remote provider.

The existing operation lifecycle observer also captures native preparation and
generic operation commands. Operation-scoped process events have no Step
identity; Step-scoped events retain their complete canonical attempt binding.
An explicit Step observer takes precedence. No synthetic Step or parallel
process history is introduced. Proven resource quiescence may follow an unknown
process result, but cannot invent an exit code, finalize unknown output or make
an unknown Step successful.

This narrower owner remains responsible for its admitted command even beneath
the required Run-worker boundary. A worker supervisor contains the Run lifetime;
it does not infer rollback, effect absence or native-session completion merely
because a process disappeared. Cleanup failure remains separate from the primary
result. An operator-owned native server does not become an owned daemon merely
because an admitted Step connects to it.

Qualification batches use strict process-group quiescence. A pytest leader exiting is not enough to finish a batch when descendants remain alive in the same owned group. The hard batch timeout therefore remains active until the whole group is gone. On timeout, Oh-Goon terminates the group and reports exit 124 with bounded captured output.

This preserves the stronger certification firewall while removing the second `Popen`/kill-tree implementation that previously lived in `repository_tooling.test_batches`.

## Timeout shard refinement

A multi-member pytest batch timeout is execution evidence that the initial shard may be too coarse; it is not automatically evidence that any member fails.

The batch runner therefore bisects timed-out multi-member batches deterministically under the original suite deadline. Each child keeps the same hard per-batch timeout ceiling. Bisection continues until children pass or a single-member shard times out. Single-member timeout remains a failure and is never hidden by further splitting.

This changes scheduling granularity only. It does not weaken assertions, deselection rules, coverage, markers, or suite deadlines.

## Environment authority

The generic command owner strips presentation/control descriptors such as `OH_GOON_PROGRESS_FD` and local access tokens from children. Repository tests cannot bypass pytest capture by inheriting Oh-Goon presentation authority.

An explicitly budgeted waited CLI Run uses this same command owner to launch
the original CLI in one native systemd scope before preparation. Its bounded,
sealed handoff transports the captured configuration and resolved database,
League and SQLite settings; ordinary Step environments keep their existing
sanitization. The child verifies the handoff against its actual native unit
before restoring execution authority. The existing Fleet and Step owners
still execute and report the Run exactly once.

The outer CLI forwards SIGINT/SIGTERM through a birth-matched pidfd to that
original child. Native scope accounting and cleanup observations remain
separate from the durable workload outcome. The parent never rebuilds a global
Journal view to append final accounting: it consumes a bounded child-issued
context and the original Journal owner performs an exact-head append. Changed
or missing authority leaves persistence incomplete. See
[local Run budgets](TEMPLATE_INPUT_INSPECTION.md#limit-a-local-run).

## SQLite preparation observation

Long preparation uses fresh, read-only admitted SQLite handles at bounded observation cadence. If SQLite reports `SQLITE_NOTADB` or `SQLITE_CORRUPT` on one fresh observer open while path identity is unchanged, Oh-Goon performs at most three observation-only re-proof attempts with bounded delays. A successful later proof must re-establish schema, journal, database identity, durable revision, and `PRAGMA quick_check` before execution continues.

No re-proof path creates, repairs, rewrites, resets, or replays durable state. Persistent identity failure still raises `DatabasePathIdentityLost` and stops execution.

## Verification deadlines

Set `execution: {purpose: verification, timeout_seconds: 120}` on the Plan.
The Fleet admission timestamp starts the clock once for all repositories.
The original Step supervisor enforces the remaining time. A campaign may
supply an earlier deadline. An interrupted observer cannot remove the
worker's deadline or grant cleanup authority. Use the original Run ID to
inspect [bounded verification](VERIFY_UNTIL_CLEAN.md).

For repair campaigns, the CLI and shared-plan API reject any Step timeout
longer than the campaign. Equal limits are valid. Fleet checks the remaining
time after any pause or recapture and the Step supervisor checks again at
launch. Both use `FleetPlanRunLimits` to cap the Step at the time still
available to its phase. Repair preserves verification and settlement time.
Verification can spend its own reserve and preserves settlement time.
Settlement can use the remaining campaign time. An exhausted budget starts
no further work.
