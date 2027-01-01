# Current architecture decisions

This document contains structural decisions that remain current. Superseded
phase-by-phase records remain in prior checkpoints or Git history. Executable
architecture checks enforce current ownership contracts; an older check does
not redefine a decision merely because it still passes.

## Training after terminal loss

**Decision for [#333](https://github.com/oh-goon/oh-goon/issues/333)**

Keep attended training as the supported workflow. Defer a guarantee that
training survives loss of its submitting client. Training launches ordinary
Plan work. A second launcher or automatic retry could repeat a fit and
publish competing outputs while ownership of the first attempt is unknown.

The [waited CLI](../../backend/src/oh_goon/cli_runtime_plans.py) uses the
original Fleet lifecycle. SIGINT and SIGTERM request interruption and
termination respectively. Inspect the same Run after restart and confirm
settlement and child cleanup before using its outputs. An unconfirmed exit
or ambiguous effect requires reconciliation. Never infer success from a
disconnected terminal or an output file alone.

The existing [detach command](../../backend/src/oh_goon/cli_run_detach.py)
can submit the same CLI to a systemd user unit with `Restart=no`. Missing
support or service refusal gives no foreground fallback. Service acceptance
precedes Run admission. If submission times out, check the named unit and
original Run before retrying. [Observation](EXECUTION_SUPERVISOR.md#detached-runs-and-native-observation)
can reopen evidence without starting another worker or transferring control.

The [training tests](../../backend/tests/integration/services/test_training_cli_lifecycle.py)
cover the attached lifecycle. The [detach tests](../../backend/tests/unit/entrypoints/test_cli_run_detach.py)
cover submission and refusal. Supervised training after client loss remains
**NOT_RUN**. Revisit only with a real user manager and a long synthetic fit.
Disconnect the submitter, reopen from a fresh client twice and verify a single
admission, worker and publication with matching retained output identity.
Exercise cancellation and timeout separately, proving descendant cleanup,
lease release and terminal readback under the original owner. Leave hosts
without that supervision unqualified.

## Fail-before-work and certification authority

### The valid path is the simplest path
If an invalid state is already knowable by its responsible authority, reject it before workload execution begins. Do not add ceremony to valid execution merely to make invalid paths detectable.

### Authority is resolved once and transported, not repeatedly rediscovered
Platform and repository-native authority are established by their owning contract and transported to execution. Downstream Goons, Steps, launchers, and certification checks consume that authority; they do not independently re-resolve the same fact from PATH, ambient configuration, or duplicate declarations. Explicit workload authority is reserved for genuinely additional capability.

### Certification proves semantics, not source shape
Physical source size, source line position, formatting, lint/debt budgets, documentation shape, and similar repository-quality proxies do not determine APP certification. Useful maintainability observations belong to diagnostics unless a direct semantic invariant is proven. Harmless source movement must not change certification.

### Tactical containment is not permanent architecture
A candidate may use a narrow tactical declaration or compatibility repair to close a reproduced failure. Such containment does not become architectural precedent merely because CI is green. Follow-on cleanup must either justify independent semantic ownership or derive/delete the temporary mechanism.

### Runtime-only failure is not a reason for speculative preflight
Facts that cannot legitimately be known before execution remain native runtime failures. Oh-Goon must not create shadow preflight/resolver systems to predict them.

The detailed normative change-review and anti-drift rules are in `FAIL_BEFORE_WORK.md`.

## Execution and repository-effect ownership

### One FleetRun path, with claimed process custody

Normal Plan/Goon work, whether manual, CI/CD, scheduled, agentic, ML or selected
application-source execution, uses the existing FleetRun admission/lifecycle
and Step/Attempt owners. Direct maintenance effects retain their separate
admission into the same repository-effect owner below; they are not a FleetRun
execution shortcut. `RunExecutionSupervisor` transfers one admitted ticket to one
fresh native Run worker through an atomic SQLite custody claim. The
[supervisor contract](EXECUTION_SUPERVISOR.md) owns this HUG-180 cutover and its
limits. Complete failure/drain qualification remains
[HUG-181](https://linear.app/hugloss/issue/HUG-181); broader lifecycle auditing
remains [HUG-183](https://linear.app/hugloss/issue/HUG-183).

The claimed worker enters the existing `FleetRunExecution → ExecutionSession →
FleetTargetScheduler → Step/Attempt → harness` path. It cannot re-admit, re-place,
re-resolve or reselect work. SQLite/Journal and the existing lifecycle retain
durable state and terminalization; worker exit, logs and Game Tape remain
evidence/projections. Native session, Schedule and client identities never
become Run custody or recovery authority.

### Explicit capacity for two independent native Runs

The default execution capacity remains one Run. An explicit
`ApplicationRuntime.build(run_concurrency=RunConcurrencyPolicy(...))` selects
two slots for fresh, headless owned Pi/Bubblewrap candidates over distinct
registered repositories in the same runtime and SQLite database. Both retain their original admission, ticket,
fresh claimed worker, repository subject and exclusive candidate writer.
DIRECT effects, strict execution and other workload modes retain their
exclusive boundaries. This adds no worker pool, waiting queue or scheduler.
HUG-225 permits same-subject overlap for the two original candidates of one
explicit task. The Journal binds both planned children to the same registered
subject, clean base, captured bytes, and frozen verifier. It checks their
distinct allocations and physical roots in the original admission cut.
Unrelated Runs still use the distinct-subject rule. Candidate-local quarantine
requires the original durable namespace and workspace materialization. Shared
or unproved effects retain the repository-wide fence.

The selected environment has one bounded native systemd user slice and a
distinct capped scope for every worker. Aggregate CPU, memory and PID limits,
worker ceilings and controller reserve are explicit. Worker ceilings plus
reserve cannot exceed the aggregate intent. The reserve is capacity withheld
from workers; it does not assert a separate hard controller ceiling. Native
systemd/cgroup controls remain the resource authority. An unavailable manager,
missing controller, changed scope identity or migration that abandons caller
limits refuses before executable work. A per-worker memory failure stays in
that worker's scope; aggregate/global pressure is a shared failure domain.

The existing execution-lease table owns both atomic reservations and custody.
Schema 96 adds parallel task membership and bounded note metadata alongside the
existing exact slot and Run/token joins. Older stores remain
preserved and refused by the existing schema owner. Same-controller capacity
cannot be borrowed by a different runtime. Global scope/reset/scratch mutation
fences consider every retained slot, including physical closure pending after
logical completion. Final admission refreshes its safety revision in the same
writer cut while reusing captured targets and source evidence; sibling progress
does not authorize a scope/source substitution or another repository walk.

A sealed deferred worker-scope intent describes a future worker without
inventing its PID or envelope. The child observes its actual scope before
opening SQLite or claiming custody; its parent independently pins the native
object before acknowledging readiness. Logical Run completion retains the
reservation until original scope quiescence is established and the original
lifecycle records convergence. Native process exit and diagnostics do not
manufacture a Run result. Scoped recovery, cancellation and shutdown address
each original Run independently; one sibling cannot settle another's facts.

Restart closure needs original independent native evidence. Missing witnesses
retain uncertainty and capacity rather than converting an absent path, age or
acknowledgement into proof. The selected manager's structured records and
garbage-collection behavior require their own environment-specific
qualification; an executable artifact hash is not loaded-image attestation.
Workspace/output uncertainty remains separate from CPU-scope closure.

Fleet snapshots contain the complete `active_fleet_runs` cut. The existing
single-pane `active_fleet_run` output is derived from that cut; it is no longer
a separately accepted source fact. Browser review can follow its own Run while
acknowledging both durable identities. Measured one-versus-two evidence never
raises defaults automatically; no-benefit and inconclusive results are retained.

### Repository effects have one owner-neutral durable lifecycle
A repository effect is claimed, started, settled and reconciled through one durable lifecycle independent of which executor implementation performed it. Durable facts, not process memory, determine recovery.

### Live execution ownership is non-stealable by timeout
A timeout may classify an owner as unavailable, but another worker cannot silently steal a live effect merely because time elapsed. Recovery must follow the durable coordination contract.

### Ownership-critical writes share the lease-check transaction
Writes that depend on current ownership prove that ownership in the same transaction as the mutation. A stale lease cannot race a successful state transition.

### FleetRun owns orchestration, not repository-effect recovery
FleetRun coordinates the target set and overall outcome. Per-repository uncertain effects remain owned by the repository-effect recovery lifecycle rather than being replayed by Fleet orchestration.

### Schedule FleetRun lineage is derived, not persisted
Schedules retain their durable prepared target. Individual FleetRun lineage is derived from actual occurrences/runs rather than maintained as a second mutable lineage store.

### Successful operation evidence retires the effect coordination row
Once canonical success evidence is durably committed, mutable coordination is no longer the authority and can be retired.

### Schedule has one durable active state
A schedule does not maintain overlapping hidden notions of enabled/running/active ownership. One durable state determines whether future occurrences may be produced.

### Read-only reconciliation is not a durable attempt state
Inspection/reconciliation may classify evidence without creating a fictitious executable attempt.

### Recovery classifications and acknowledgements are Journal evidence
Recovery decisions that affect future execution are durable facts and belong in the Journal rather than transient logs.

### Mutable repository-effect rows represent unresolved coordination only
Mutable rows are coordination state while an effect is unresolved; completed evidence is immutable run/effect evidence.

### Recovery mutation evidence participates in result freshness
If recovery changes execution-relevant state, downstream freshness/result identity must see that mutation rather than serving an older supposedly-current result.

## Skill source ownership

`.goonskills.yml` beside the root Plan/Goon owns local names and grouped Git
source/ref/path declarations. Native Git acquires each declared collection;
`goon.lock` owns its exact resolved commit. Cache directories are replaceable
materializations, not version selectors. Normal runs and repair recaptures use
locked commits, including after a cache miss. Only explicit `workflow prepare --refresh skills`
refreshes moving selectors. INI and Gitlink registry modes are removed.

The existing Agent source capture reads complete selected directories once,
and the existing handoff transports those bytes. Skill acquisition creates no
agent runtime, permission grant or native-agent configuration owner. Plan/Goon
Steps continue to own execution order and task inputs. See [Agent Skills](../AGENT_SKILLS.md).

## Verification and strict-executor authority

### Ordinary execution defaults to trusted local verification
Omitted Plan/Goon execution settings select verification. Public application construction
and CLI Plan runs default to local execution and wait for completion, using the existing
Fleet/Step lifecycle. Configuration validation, deadlines, cancellation, durable outcomes
and cleanup still apply. Independent signer custody, fs-verity and privileged enrollment
belong to explicitly selected strict execution, for untrusted code or additional guarantees.
An explicit deployment provisioner selects strict admission. The internal
`dev _run-plan --strict` switch cannot supply that authority. Public `run` refuses
a CI/CD Plan under ordinary local admission. Missing [strict prerequisites](EXECUTION_SUPERVISOR.md#frozen-work-and-remaining-qualification)
stop the workload without fallback.
Provider/model setup is separate and uses the caller-selected JSON or TOML catalog.

### APP verification has no strict placement authority
`execution.purpose: verification` consumes the already-initialized repository and durable certification control state. It does not manufacture, inherit, validate, materialize, export, or require strict release/CI executor inventory, certification cgroup overrides, or certification systemd-delegation markers.
The certification frontdoor must classify verification purpose and remove inherited strict placement authority **before static admission**, so no APP admission, bootstrap, or orchestration layer can accidentally observe an unrelated strict executor control plane.

That prohibition applies to the complete APP Plan, not only its bootstrap. In particular, `oh-goon/local-runtime` owns functional backend/Vite startup, local-access/proxy proof, and deterministic teardown through `make local-runtime-verification`; it must not reacquire strict authority inside the Goon. Production-shaped repository Goon execution, physical cancellation, crash/restart, and strict parallel Shared Plan acceptance are separate strict real-world/release owners.

### Strict placement is purpose-selected
Strict executor/cgroup authority is requested only by an explicit workflow purpose that can create strict CI/CD workload attempts. The release path opts in; APP/self verification does not. Delegated systemd re-entry is valid only for that explicit strict purpose and cannot be used as an alternate APP frontdoor.

### Host mutation is named for the authority it prepares
The explicit WSL/systemd host mutation capability is `make strict-executor-setup`. There is intentionally no `make certify-setup` alias because that name implies a false APP prerequisite and invites the removed coupling to return.

### Control-plane authority does not leak into workload children
Certification executor inventory, certification cgroup overrides, and certification systemd-delegation markers are process-control authority. They are consumed by their owners and stripped before arbitrary workload child birth unless a dedicated strict-execution owner explicitly transports the required capability.

## Fleet and admission structure

### Git is optional repository-native metadata, not source authority

An explicitly selected configured source root may participate in Plan verification or strict
execution without Git metadata. Catalog, filesystem subject, source content, workspace,
admission, and physical custody identities answer different questions:

| Fact | Canonical owner |
| --- | --- |
| Stable catalog identity for a canonical path | [`core/product_identity.py::repository_id()`](../../backend/src/oh_goon/core/product_identity.py) |
| Git-specific stale-observation token | `core/product_identity.py::repository_instance_id()` |
| Git-optional execution subject token | `core/product_identity.py::repository_subject_instance_id()` |
| Repository-evidence/content identity and freshness | Mandatory Hashmarks through the public [`oh_goon.integrations.hashmarks` API](../../backend/src/oh_goon/integrations/hashmarks/__init__.py) |
| Admitted subject plus captured source | [`RepositorySourceAuthority`](../../backend/src/oh_goon/core/models/source_authority.py) and the existing [repository/Plan admission owner](../../backend/src/oh_goon/integrations/fleet_plan_preview.py) |
| Durable workspace allocation, state, checkpoints, and leases | [`runtime/workspaces.py::RepositoryWorkspaceAuthority`](../../backend/src/oh_goon/runtime/workspaces.py) and its existing runtime collaborators |
| Validation of supplied execution authority | Existing [Fleet admission](../../backend/src/oh_goon/services/fleet_admission.py) and [Enforcer](../../backend/src/oh_goon/core/enforcer_lace_semantics.py) owners |
| Active physical execution custody | Existing LACE and [process-isolation owners](../../backend/src/oh_goon/integrations/fleet_plan_process_isolation.py) |

The [mandatory Hashmarks SSOT requirements](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md)
own repository meaning and producer evidence qualifications. Direct producer imports and private
integration-submodule imports remain inside that package; its explicit exports
are the capability census. Unknown, stale or incomplete producer facts cannot
be replaced by a local repository heuristic. OH-Goon policy may refuse or apply
an existing bounded execution policy without claiming new repository truth.
Execution-custody/materialization identities retain their separate ownership
over frozen bytes, physical transfer and execution evidence.

Fleet instance fencing uses the repository-subject token, which includes Git metadata when
it exists and remains defined when it does not. Git-derived inputs and Git Steps still require
native Git at their own owner; certification, release, source-ZIP acceptance, and strict admission
must not manufacture or require Git merely to make otherwise-valid source executable.

Overwriting an existing file in place can change content identity while leaving the subject
token unchanged. Adding or removing root directory entries can also change the token through
root ctime. Metadata tokens fence observations; they do not retain file descriptors or establish
continuous physical custody. Restart recovery must re-prove its durable bindings through the
existing lifecycle/recovery owners; a persisted token does not preserve process or descriptor
custody. A workspace ID identifies its durable allocation: stale references, lifecycle versions,
checkpoints, assignments, leases, or physical bindings can be rejected without replacing that ID.

Ordinary Plan rerun from history admits current source for the selected original
repository instances. When a historical observation has changed, review the
current targets and start a fresh Run. A retried Shared Run request using an
already admitted Run ID matches the original instance selection in the Journal,
even if live repository metadata has changed since admission.

Branch advancement binds the dedicated bare Git owner's local storage under
`RepositoryWorkspaceAuthority`. Git may change the bare root directory timestamp
while publishing a ref. The bare owner binding tracks the Git storage and its
configuration across those changes. Receiving Fleet Runs independently capture
their current repository-subject token and verified source bytes.

### FleetRun lifecycle state is structural
FleetRun state is represented with explicit structural states rather than loosely related booleans or implicit event-position assumptions.

### Candidate execution retains the registered subject and original Run

An explicitly selected native candidate Run keeps the registered repository as
its catalog, admission, Journal and retained-content owner. A real
`READ_SNAPSHOT` allocation captures that source; a distinct `WORKTREE` allocation
owns the mutable candidate. Its `WorkspaceRef`, initial checkpoint, state version
and captured source authority cross the existing Fleet target boundary. A path
or a second repository registration cannot substitute for those identities.
The first candidate must match the admitted registered source. Reusing a changed
candidate requires separately admitted source authority; the initial route does
not infer it from the developer checkout.

The original claimed worker and repository-effect attempt acquire the existing
assignment, exclusive workspace lease and execution materialization. The prepared
effect binds that actual materialization before `EFFECT_STARTED`; the same
original Step and process owners execute and verify inside the resolved candidate.
They recheck the current workspace/assignment/lease and worker claim before
effects. Checkpointing, execution-evidence acceptance and lease settlement remain
with their existing owners. A partial finalization preserves the candidate and
reports incomplete settlement rather than inventing success or replaying work.

The initial native route selects headless, harness-owned Pi with Bubblewrap.
Configured physical workspace roots remain binding. Linked Git metadata is
hidden from native tools; trusted workspace lifecycle operations use native Git
with repository hooks and fsmonitor disabled. Configured external clean/process
filters are refused before lifecycle metadata commands; those commands do not
grant repository-configured programs execution outside the native sandbox.
The agent receives no shared Git
administration mount, developer-checkout write grant or promotion authority.
Other native modes retain their existing compatibility and refusal behavior.

Post-writer retirement requires the original backend's workspace/materialization
bound physical lifetime evidence in canonical accepted execution records. A
generic process-group acknowledgement, released lease, parent exit or caller
boolean cannot establish writer absence. The selected Linux Bubblewrap boundary
holds payload execution until its private PID namespace is observed, and binds
its terminal kernel observation to the original physical execution. Missing or
ambiguous closure remains recoverable. This selected capability does not qualify
strict custody, another namespace/backend/environment or native session adoption.
The native scope is an explicit requirement of the existing immutable execution
materialization, recorded before effects. It does not require a SQLite format
change or reinterpret a legacy NULL writer kind as proof of no writer. Cancellation
blocks new launches while original-owner settlement can retain physical closure
facts. Explicit cleanup reconciliation does not create a successful code result
or rewrite the cancelled Run.

Checkpoints retain content identity and provenance, not an extra copy of dirty
output. Dirty or changed-HEAD candidates therefore remain retained; native Git
retirement still requires clean, checkpoint-identical bytes at the original base.
Git-ignored output cannot be discarded merely because native status is clean;
source changes must also match the original admitted checkpoint, and ignored
unpromoted artifacts remain retained through the native metadata owner.
A clean result can be explicitly finalized and retired through the same durable
Git receipt/reconciliation owner. No automatic reset, forced removal, promotion
framework or second cleanup registry is introduced.

### Tagged-union discriminators are required end to end
Where execution modes have distinct semantics, their discriminators remain explicit through model, persistence, API and frontend boundaries.

### Strict CI/CD admission is structural and target-set atomic
Strict CI/CD validates the entire frozen target set and execution requirements before admission. There is no partially admitted CI/CD run.

### Repository source authority is explicit and mode-independent

Every Fleet Plan repository admission carries one first-class `RepositorySourceAuthority`. It
contains the exact repository-subject instance identity and filtered source snapshot admitted
before effects. When the caller supplies reviewed repository instance tokens, Fleet admission
matches each token to the corresponding captured source authority before publishing the Run.
The semantic Plan preview identity contains only repository-resolvable Plan
semantics; source identity must never be hidden inside that preview hash. The durable
repository/Plan admission derives one admission identity from the semantic preview plus the
source authority. Direct verification and strict CI/CD must consume the same source-authority
shape; execution mode may add isolation/runtime evidence but must not redefine which source
was admitted.
Strict execution evidence may add physical `base_workspace`, runtime, isolation, and tool
evidence, but it must carry the admitted `source_authority_id`, and its frozen base workspace
must match the admitted source snapshot. The strict input owner checks the admitted subject
token before and after freezing and rejects a changed observed subject even when source bytes
match. These metadata observations do not establish continuous descriptor custody.
Success/certification/package consumers compare the
one durable repository admission authority for every execution mode; they must never branch
between direct admission proof and strict execution-input proof to answer which source passed.

### Frozen repository admission is revalidated and evidenced
The exact repository capture admitted for execution is durable authority and is revalidated where physical execution requires it. Evidence records the admitted identity rather than a newly discovered repository set.

### Authenticated replay requires native parent authority

For authenticated rerun and placement-loss readmission, a historical parent/child
Journal candidate is an observation, not permission to create a new native Run.
The existing native admission owner rejects those paths until an owned signed
binding proves the exact durable parent and child, frozen Plan/source/repository
identities, native issuer observations, signer epoch, lease, and transaction.
An ordinary child receipt cannot authenticate its parent. Read-only historical
lookup and exact idempotent admission replay retain their existing contracts;
they do not supply the missing new-Run lineage authority.

### Admission and physical evidence prove different facts

An authenticated contract binds the admitted policy and native observations.
It does not demonstrate backend containment, causal physical observations,
teardown, or quiescence. The selected execution backend and lifecycle owners
must supply those facts. Keep pure semantic tests, SQLite publication tests,
native execution, browser journeys, and release qualification distinct when
reporting results. None may inherit a pass from an older source checkpoint.

## Isolation, content and filesystem authority

### Destination-restricted egress is a kernel boundary
When destination-restricted network egress is requested, enforcement is provided by the isolation/kernel boundary, not by application convention inside the workload.

### Cross-run reuse is content-addressed, never mutable-keyed
Reusable content is identified by immutable digest/content identity. Mutable names, paths or latest-version keys do not establish safe cross-run reuse.

### Repository owner and retained filesystem authority are one capability
The executor that owns a repository effect also owns the retained filesystem authority required to finish or publish that effect. Ownership is not split into unrelated process and filesystem tokens.

Trusted-local verification may publish declared retained files only from a
captured package/application's allocated attempt workspace, after process
settlement and before scratch disposal. The original Run owner binds that scope
to the registered repository. Ordinary target-workspace commands and other
non-strict purposes remain unqualified for retained publication. Strict
execution and its prepared-run receipts keep their original authority.

Artifact export selects recorded Run/Step evidence, checks repository ownership,
and materializes under the original content-store read lease. It verifies the
retained canonical content identity separately from the artifact's raw byte
hash before exclusive destination publication. There is no workspace fallback
or independent artifact store. See [artifact retention](TEMPLATE_ARTIFACT_RETENTION.md).

### Strict attempt trees are re-proven before host-side post-process reads
Before host-side code consumes strict-attempt output, the retained tree and ownership boundary are proven again rather than trusted from an earlier observation.

### Remote result archives are staged and ownership-proven before replacement
Remote outputs are staged, validated and ownership-proven before atomically replacing the canonical destination.

## Paths and authoring

### Execution paths and authoring navigation are separate path domains
Authoring/template navigation paths help humans locate Plans/Goons; resolved execution paths identify runtime authorities. One must not be overloaded as the other.

## Refactor compatibility

### behavior and domain invariants, not private topology, define refactor compatibility
Private classes, helpers, call chains and module layouts may be simplified when observable semantics and declared ownership invariants remain unchanged. Tests and architecture checks protect behavior and authority, not obsolete implementation shapes.

## Generated contracts

Generated OpenAPI and frontend API files are checked-in contract source. The backend OpenAPI capture is generated once, frontend contract generation consumes that exact capture, and `check-generated` verifies byte-for-byte parity without rewriting the source tree.

## Plan, Goon and lock ownership

`run.yml` owns one explicit operator selection: existing source, registered target,
scalar inputs and relevant agent/repair choices. It is captured once and normalized
into the original invocation model; it never defines Steps, source overlays,
credentials, native model metadata or stored consent. The former public
Plan-path/input/root/agent flag assembly is removed without compatibility readers.
`plan.yml` owns human-authored execution intent and ordered Goon selection.
`goon.yml` owns executable behavior, composition, inputs and requirements. One
canonical resolver produces the immutable resolved execution. `goon.lock` is only
its compact deterministic fingerprint. Enforcer/admission owns whether it may run,
executor performs the already-admitted identity, and the original Journal/Fleet
lifecycle and accepted results retain what happened. Game Tape projects those
facts without acquiring execution or result authority. Internal certification/release retain their owner-controlled frontdoors
and state-owned locks; they are not alternate normal configuration routes.
