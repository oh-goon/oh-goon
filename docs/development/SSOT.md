# Sources of truth

oh-goon persists facts and unresolved coordination only. Read models are rebuilt from one pinned durable cut.

## Campaign decisions

An [implementation plan](IMPLEMENTATION_PLAN_ARTIFACT.md) declares the
required work. The original Journal owns the linked admissions and the
committed decision. Reuse compares the current selection, candidate,
applicable declaration and prerequisite decisions. A changed scope,
missing output or unresolved cleanup leaves the affected claim incomplete.
Neither a planning file nor a client-maintained progress record can advance
a milestone. See the [execution and readback entry points](AGENT_RUNTIME_OWNERS.md#current-execution-path).

## Durable authorities

- **Journal** — append-only, hash-linked canonical `OperationReport`, Fleet orchestration, effect reconciliation, and acknowledgement history.
- **RepositoryEffectAttemptStore** — unresolved external-effect lifecycle for Direct/Fleet; origin is provenance only.
- **SQLite execution lease** — exact cross-process execution authority; a live owner is never time-expired.
- **ScheduleDefinitionStore** — one explicit repository target set, one resolved Plan and wall-clock interval, with immutable generation + monotonic version; replace/delete are generation-and-version-bound replay-safe commands.
- **ScheduleExecutionStore** — structural occurrence and repository-result state with record-version CAS. Each repository's FleetRun ID is derived from the occurrence and repository IDs; this store owns no Step program, workflow cursor or alternate Run lifecycle.
- **LocalState** — repository scope/exclusions and durable read-cut boundary.
- **Local configuration files** — `league.yml` owns saved League folders and `plans/<plan-key>/plan.yml` owns saved Shared Plan source bytes. These preferences live outside disposable SQLite; they are not execution evidence.

## Owner-atomic writes

`ExecutionSession.mutate` re-proves the exact lease in the same SQLite transaction as an intermediate ownership-critical mutation such as `EFFECT_STARTED` or Fleet target canonical settlement.

`ExecutionSession.finish` re-proves the exact lease, performs the final durable settlement, and deletes that lease in one transaction. Direct success/interruption and Fleet terminalization use this closure primitive.

`FleetRunLifecycle` is the sole service allowed to coordinate live Fleet lease authority with Journal lifecycle facts. `FleetRunControlPlane` and `FleetRunExecution` delegate rather than forming their own two-owner transaction sequences.

There is no generic `release`/`abandon` cleanup for admitted work. A process crash leaves durable evidence for recovery.

`CapabilityExecutor` performs no durable mutation.

The [Run-worker boundary](EXECUTION_SUPERVISOR.md) transfers live process custody
to a fresh native process by an atomic SQLite claim beneath
the same admission and SQLite authority; it adds no durable Job/worker store or
second local, CI, scheduled, ML, application or agent path. A PID, native session,
worker exit or Game Tape view cannot establish custody or terminal truth.

## Repository evidence and physical custody

Mandatory Hashmarks owns repository/content identity, freshness, relationships,
selection and repository/source correlation. The public
[`oh_goon.integrations.hashmarks` API](../../backend/src/oh_goon/integrations/hashmarks/__init__.py)
is the consumer SSOT boundary; direct producer and private-submodule consumers
cannot establish production authority. Missing or unknown producer precision
permits conservative Oh-Goon policy or refusal, never local semantic fallback.
Oh-Goon owns execution admission, physical grouping, custody/materialization,
result acceptance and certification. Repository/content evidence and physical
custody identities bind different facts. The
[Hashmarks requirements](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md)
and [current execution boundary](../execution-boundary.md) retain those scopes.

## Journal projection SSOT

`JournalFactStore.read_view(connection)` creates the verified `JournalReadView` / `JournalIndex` used by normal reads **and write-time validation**. `JournalReadCache` stores key + view in one immutable cache entry so concurrent publication cannot tear the verified cut. `JournalIndex` itself publishes tuple-backed sequences and read-only maps, so sharing a cached verified cut cannot let one reader mutate another reader's projection. Do not add a second raw-entry projection module, mutable projection table, or independently mutable cache key/view.

## Immutability ownership

SSOT values are immutable once published: admitted intents, lifecycle states/facts, verified read cuts, product projections, registry bindings, and policy/configuration tables. Private builders and resource/session owners may mutate while constructing or executing work, but that mutable state is not another published authority. Arbitrary external JSON remains an isolated copied leaf; do not create a second frozen-JSON domain hierarchy or remove its Journal copy boundary.

## Derived state

`FleetSnapshot`, Fleet progress, quarantine, health, freshness, explanations, recovery views, and frontend cached reads are projections. They are never durable authority. Fleet progress invalidates canonical `ReadResource` scopes through `ReadController`; do not add a second Fleet-specific refresh revision/context.

`FleetRunState` is structural at the model **and reducer** level; no nullable lifecycle fold or parallel transition table is authoritative.

## Recovery SSOT

`repository_effect_attempts` is coordination state, not history. It contains unresolved work only. Pre-effect claims are retired when proven not started; normal success is retired with canonical operation evidence; recovery classifications/acknowledgements are Journal facts.

## Fleet plan SSOT

A run has exactly one selected source before resolution. A repository-owned run uses that repository's exact root `goon.yml`; a Shared Run uses one saved `plans/<plan-key>/plan.yml` plus explicit current repository IDs. The CLI additionally selects exact catalog, contained file or pinned Git Plans through [run configuration](TEMPLATE_INPUT_INSPECTION.md). These source selections are mutually exclusive. Shared Run target selection operates on managed Git repository identity and must not read, validate, merge, inherit, or fall back to repository `goon.yml` files. All selections enter the same `FleetPlanService` / execution boundary; the admitted run records selected source identity. Root and canonical shipped YAML use one exact-byte source snapshot so path, decoded text, parsed contract, and digest cannot come from separate filesystem reads. Catalog YAML digests exclude README prose. Package-owned Python runtime separately binds the complete captured authored project, including its README, metadata, native lock, implementation and resources, into execution identity; receivers consume those captured bytes.

Source YAML and extension TOML are authoring inputs, not runtime state. Browser Plan authoring has one saved-Plan owner under **Plans**. Shared Runs and Schedules only consume saved Plans, while internal path-based Plan tooling resolves source through `FleetPlanService`/`FleetPlanResolver`. There is no second `/plans/*` HTTP editor/workspace owner. `ResolvedFleetPlan` retains resolved Plan intent; only original Fleet admission grants execution authority, and the Journal/lifecycle retain Run truth. Once admitted, execution never reopens authoring files to reinterpret intent.

### Local Lineups are selection preferences, not Team state

A saved Lineup contains exact local Team roots chosen by the user. It is not authoritative for whether those Teams still exist. On preview/run, roots are resolved again against the current filesystem-derived League; unavailable roots fail visibly. Lineups never contain repository `goon.yml` state or plan bytes and never grant execution authority by themselves.

## Source membership

`core/source_tree_policy.py` owns generated and operational source exclusions for
execution snapshots, repair write boundaries, isolation traversal, and explicit
source normalization. Frontend coverage and Playwright outputs are excluded at
their configured `frontend/` roots; authored paths such as
`docs/test-results/analysis.md` remain source. Adding a transient root also makes
it eligible for the existing explicit normalization command, so exclusions must
select actual operational locations.

`repository_tooling/release/package_slim.py` consumes that policy and owns the
release-specific root `repositories/` exclusion and top-level ownership check.
Its filesystem packager and canonical ZIP reader admit the same release member
set as regular file rows only; explicit directory members are noncanonical.
Release source identity binds member paths and bytes, and is reused by
source issuers, checkpoint/recovery publication, self-certification staging,
test/tool-session receipts, and Repository Understanding material. Newly admitted
authored bytes invalidate current-source receipt reuse; historical receipts keep
their original identities. Repository Understanding still withholds SECRET
answers from its evidence index. Execution snapshots may retain safe contained
symlinks, while release packages require regular files; their identity codecs
and scope need not produce the same digest.

## Development continuation SSOT

Ordinary Git-backed contributions use the selected branch/commit and reviewed working-tree changes, preserved through normal commits and authorized synchronization. The recovery graph applies only when explicitly continuing an archive-managed campaign or requesting a portable checkpoint. For that selected workflow, `RECOVERY_HEAD.json` is the atomic pointer to a publication receipt that digest-binds the immutable source archive, optional structured proof, and immutable machine-readable continuation state. Recovery—not the caller—fills observed source/archive/generation/proof authority into that continuation state. The record owns current authority, completed phases, open phases, proof receipts, qualification state, and next executable phase. A Markdown handoff is generated from verified committed recovery state, is a human projection only, and is stale if it disagrees. See [`DURABLE_CONTINUATION.md`](DURABLE_CONTINUATION.md).
