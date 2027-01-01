# Hashmarks repository-evidence → Oh-Goon execution handoff

The frozen product boundary is:

- **Hashmarks = repository-evidence plane.**
- **Coding agent = solution plane.**
- **Oh-Goon = execution and certification control plane.**

Hashmarks describes what repository evidence says matters. The coding agent decides what change to make. Oh-Goon decides whether, where, and how admitted work may run and whether the resulting execution evidence is certifiable.

The [mandatory Hashmarks requirements](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md)
own repository semantics and the public integration boundary. The separate
[execution-lifecycle requirements](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md)
own Run custody. This guide describes the current handoff and its remaining
migration limits; requirements alone do not establish qualification.

## Ownership

Hashmarks owns repository identity/freshness, CodeMap relationships, static cross-project topology, dependency-consumer meaning, impact/provenance, flat verification selection membership, repository-negative evidence, repository/source correlation and repository-evidence provenance. Physical grouping/process-isolation hints are not admitted as execution authority.

Oh-Goon owns process launch and process-tree cleanup, deadlines, bounded concurrency, retry/resume admission, environment recovery, Fleet scheduling, execution/refinement grouping, result authority, execution provenance, certification provenance, Repository Understanding qualification, certificates, and Game Tape.

Repository/content observation identity describes what Hashmarks observed in its
source scope and generation. Oh-Goon's execution-custody/materialization identity
describes the exact bytes frozen, transported and exposed to an admitted attempt.
These identities may concern the same bytes while proving different facts;
neither substitutes for the other's authority. A workspace path or matching hash
does not itself grant effect permission or live execution custody.

A thin Oh-Goon adapter consumes required Hashmarks evidence. Runtime startup verifies the loaded producer before database creation, recovery or execution. Missing or invalid producer authority fails startup; there is no local repository-intelligence fallback. The adapter must never call Hashmarks execution-loop helpers such as `execute_shard`, `run_next`, or `run_warmup`, and it must never build a second CodeMap/impact/verification-selection engine.

## Current admitted contract

Hashmarks is selected as an ordinary released Python dependency by `backend/pyproject.toml`; native `uv.lock` owns the exact selected artifact and `backend/.venv` owns materialization. Oh-Goon does not vendor, reacquire, repackage, or privately inject a Hashmarks release.

`oh_goon.integrations.hashmarks` is the single public Python integration API.
Its `__all__` derives from one explicit capability export table. Production
consumers import those names from the package root; private integration modules
are internal implementation owners. Exports resolve lazily to the original
callable or class, preserving its implementation identity and source origin.
Importing the API or selecting a capability does not load the producer or observe
a repository. Architecture checks reject direct producer imports, private
integration imports, undeclared exports and qualified module-attribute bypasses.

Hashmarks evidence is validated through supported producer/consumer contracts and bound to the producer implementation identity reported by the actually loaded Hashmarks runtime. The source tree does not carry a copied "current Hashmarks version/commit/tree/wheel" authority.

The producer supplies exact flat verification membership and repository/evidence provenance; `execution_layout=external` keeps physical grouping, workers, isolation and recovery exclusively Oh-Goon-owned. Artifact identity remains caller/admission provenance when supplied, while producer compatibility is determined by the loaded implementation identity.

The retired command-bearing verification adapter is not part of this API.
Hashmarks verification selection enters through its native flat membership
contract; producer `argv`, working-directory and execution-policy fields cannot
grant execution authority. Oh-Goon's producer-neutral described-work model and
assignment authority retain their own checkpoint, source-generation and custody
checks independently of Hashmarks.

Hashmarks standalone CLI/MCP installation is a separate external host concern owned by Hashmarks and the host application. The Oh-Goon backend consumes the Python API through native uv materialization and never launches the standalone CLI as a second dependency path.

Producer-native validation owns Hashmarks schemas, member ordering, duplicate
membership rules, and producer/member/envelope/contract identity generation.
After that validation, Oh-Goon checks its own admission bindings: the loaded
implementation, admitted repository and source, freshness, repository-evidence
scope, and external execution ownership. Safe structured pytest projection and
duplicate executable-target rejection belong to Oh-Goon execution; they do not
justify copying Hashmarks validation or recomputing producer identities.

The public validator's detached, typed selection projection is the consumption
boundary. It includes opaque contract/evidence identities as well as membership
and provenance. The adapter resolves the loaded implementation once per admission
and consumes that projection; it does not reopen producer fields after validation.

The admitted `repository_provenance_identity` is carried unchanged into
execution-plan references and the terminal receipt. Regrouping may change an
Oh-Goon work identity, but it cannot change admitted producer provenance or
membership. Terminal accounting must partition that membership exactly once,
including failure, cancellation, timeout, and unexecuted remainder.

The [verification receipt](../../backend/src/oh_goon/repository_tooling/hashmarks_verification_execution.py)
checks the report against the admitted source, producer, membership and
owner qualifications. Its execution summary must agree with the passing
leaves, including resumed members. Even in a partial report each fresh pass
requires ordered attempts for the same work, recorded retry decisions and
a terminal zero exit. A resumed pass requires reuse without fresh attempts.
A successful receipt also requires the original structured pytest member
for each selector and consistent [refinement history](FORMAL_VERIFICATION_HANDOFF.md#wp04-generated-verification-and-custody-tests).
The roots preserve admitted order and each describes its own work. Shard
IDs and work identities must each be unique. The receipt validates the
[canonical evidence](../../backend/src/oh_goon/core/models/shard_execution.py)
and checks each fresh attempt against the executor's identity for the
recorded plan, generation, context, work and attempt number.

Each split records two nonempty children that preserve the ordered membership,
identify their immediate parent and root, advance one level and retain the
process isolation setting. A fresh split ends in a timeout with no further
retry admitted. Restoring a split records no fresh parent attempt. Either
kind of split allows fresh or reused children, so attempted and resumed
membership can overlap. Only passing leaves count toward completion.
An accurate partial report can still show what remains.

Historical interoperability series remain audit evidence for their original
sources. They neither select the current dependency nor create a compatibility
fallback. Offline terminal-evidence verification inspects a retained result;
it cannot promote that result into admission for new work.

## Cross-repository evidence review

[Issue #350](https://github.com/oh-goon/oh-goon/issues/350) reviewed
[Oh-Goon 56ca76a](https://github.com/oh-goon/oh-goon/commit/56ca76aab532e3f8cafca55e3ce416ef4c82c89b)
against [Hashmarks v0.39.1](https://github.com/Hugloss/Hashmarks/releases/tag/v0.39.1).
The published wheel digest matched [uv.lock](../../backend/uv.lock).
All 293 installed Python files under `hashmarks/` matched the paths and Git
blob IDs at [c3e2f4f](https://github.com/Hugloss/Hashmarks/tree/c3e2f4fde2453b376229a483ecf86ed079d407eb/hashmarks).
This compares module source. The original wheel archive was unavailable for
a local byte comparison.

The twelve audit zones below distinguish the existing merged decisions
from the controls exercised on this revision. The five focused groups
passed 233 cases in total. One additional
`test_refinement_receipt_requires_exact_coverage_and_connected_lineage`
case skipped because Hypothesis was unavailable. Its generated corruption
checks remain unverified here.

| Zone | Owner and observed boundary |
| --- | --- |
| Z01, Z05, Z11 · resolved settings, bootstrap and readiness | [Launch and cleanup changes](https://github.com/oh-goon/oh-goon/pull/215) remain the baseline. [Cancellation controls](../../backend/tests/dependency_complete/test_cli_run_cancel.py) exercised [the CLI](../../backend/src/oh_goon/cli_run_cancel.py) with a changed controller or generation. No redirect is allowed. Ambiguous delivery cannot authorize a retry or establish cancellation. Live launch was outside this sample. |
| Z02, Z08 · execution mode and Fleet | [Provisioning controls](../../backend/tests/unit/services/test_group_a_fleet_provisioning_authority.py) reject missing enrollment. [Worker transport](../../backend/tests/unit/services/test_lace_wf03c2b_original_worker_transport.py) requires the admitted Run and target. The [kernel owner](../../backend/src/oh_goon/integrations/_fleet_plan_cgroup_resources.py) refuses strict effects without independent custody. The [Fleet hook](../../backend/src/oh_goon/services/fleet_run_lifecycle.py) refuses remote substitution. Positive placement through native effect remains unverified under [#349](https://github.com/oh-goon/oh-goon/issues/349). |
| Z03 · repository evidence | Hashmarks [validates the diagnostic delta](https://github.com/Hugloss/Hashmarks/blob/c3e2f4fde2453b376229a483ecf86ed079d407eb/hashmarks/codemap/diagnostic_observation.py). The [adapter](../../backend/src/oh_goon/integrations/hashmarks/repository_intelligence.py) preserves its projection. [Both locality cases](../../backend/tests/unit/integrations/test_hashmarks_repository_intelligence.py) passed. An existing file alone leaves locality unknown. A reported path establishes neither completeness nor causality and grants no effect. |
| Z04, Z09 · source admission and workspace | [Plan admission](https://github.com/oh-goon/oh-goon/pull/214) preserves repository identity. The [rename case](../../backend/tests/unit/integrations/test_hashmarks_development_verification.py) retained the absent old member without nominations and the revised shared verifier for both edited sources on warm reopen. [Workspace tests](../../backend/tests/unit/runtime/test_workspace_foundation.py) checked durable identity and stale version rejection. [Crash tests](../../backend/tests/unit/runtime/test_co_r2b_workspace_recovery.py) separated recovery before commit from reclaim after commit. [Path replacement](../../backend/tests/unit/runtime/test_workspace_authority_behavior.py) blocks release. |
| Z06 · read projections | [API and fixture ownership](https://github.com/oh-goon/oh-goon/pull/216) remains with the generated contract. The [observation route check](../../scripts/tests/test_observability_projection_contract.py) passed. Browser behavior and full regeneration were not exercised. |
| Z07 · Journal and recovery | The [commit fence](../../backend/tests/unit/services/test_group_a_commit_lease_fence.py) rolls back both journals on a failed check and rejects replay. [Reconciliation](../../backend/tests/unit/runtime/test_journal_reconciliation_authority.py) cannot replace an existing canonical operation. |
| Z10 · membership and results | The [producer validator](https://github.com/Hugloss/Hashmarks/blob/c3e2f4fde2453b376229a483ecf86ed079d407eb/hashmarks/consumer_conformance.py) supplies membership to [admission](../../backend/src/oh_goon/integrations/hashmarks/verification_selection.py). [Selection tests](../../backend/tests/unit/integrations/test_hashmarks_verification_selection.py) reject changed source, same-version implementation substitution and missing or duplicate members. [Execution receipts](../../scripts/tests/test_hashmarks_verification_execution.py) distinguish retries, duplicates and unfinished attempts. [Resume](../../backend/tests/unit/runtime/test_shard_execution_provenance.py) binds execution policy independently. |
| Z12 · release and tooling | [Source and release convergence](https://github.com/oh-goon/oh-goon/pull/217) and [native version controls](../../scripts/tests/test_m89_release_version_native_authority.py) keep lock interpretation with the package owners. [Git removal checks](../../scripts/tests/test_verification_gate_control.py) include the rename source and exclude a copy source. |

The selected cases identified no need for a second evidence or execution
owner. [Paired startup timing](https://github.com/oh-goon/oh-goon/issues/346)
remains unmeasured here. Neither strict deployment nor a full release was
qualified.

## No execution-policy smuggling

The `hashmarks.verification-selection-envelope.v2` envelope and
`hashmarks.downstream-verification-contract.v2` contract carry repository evidence
only. Oh-Goon admits the exact contract shape and rejects extra policy fields.
The envelope does not control:

- argv/command construction;
- timeout/deadline;
- retry count or delay;
- workers/concurrency;
- schedule/machine placement;
- process lifecycle;
- environment recovery;
- result authority.

Those remain Oh-Goon-owned inputs.

## Execution grouping and isolation

Hashmarks owns selected membership, not physical shards. Oh-Goon applies its own explicit grouping policy and process/isolation authority after admission. Producer fields such as `preferred_granularity`, `may_regroup`, `isolated_process`, worker hints, or physical shard layouts cannot gain authority through the Hashmarks contract.

Local, CI, scheduled, agentic and ML work use the existing FleetRun admission and
`FleetRunExecution` → `ExecutionSession` → `FleetTargetScheduler` → Step/Attempt
path. The [supervisor contract](EXECUTION_SUPERVISOR.md) owns its fresh Run
process and atomic ExecutionTicket custody claim; HUG-181/HUG-183 retain broader
qualification. This strengthens the same execution path without a Hashmarks executor. The claimed
worker must consume frozen admitted facts without re-resolving or reselecting
logical work; source drift requires the original invalidation/admission handling.

Oh-Goon may refine execution grouping after a timeout only if the exact admitted membership is conserved:

```text
union(children) == parent membership
no omitted node
no duplicate node
no added node
```

Refinement is owned by the current Oh-Goon execution/recovery path. Any refinement implementation must conserve the admitted parent membership exactly; there is no retained adapter for an older Hashmarks shard-layout contract.

## Resume evidence

Only PASS results are resumable. The [shard model](../../backend/src/oh_goon/runtime/execution/shard_models.py)
defines the current evidence schema. The [resume owner](../../backend/src/oh_goon/runtime/execution/_shard_resume.py)
binds reuse to the following repository and execution facts.

- admitted repository generation identity;
- Hashmarks inner plan identity;
- Hashmarks outer repository-evidence/envelope identity when present;
- Hashmarks repository content identity when present;
- Hashmarks selection-input identity when present;
- producer artifact and implementation identity when present;
- producer algorithm/version and source schema;
- shard ID and work identity;

Therefore identical node membership from a different envelope or producer artifact cannot reuse prior PASS evidence silently.

## CI scheduling

There is deliberately no `HashmarksSchedule`, background polling loop, or second scheduler. Scheduled execution remains an ordinary Oh-Goon Fleet Plan/Schedule occurrence.

## Consumer boundary

The live interoperability surface is the consumer-conformance contract supplied by the selected, loaded Hashmarks dependency. Oh-Goon admits the exact flat membership and then constructs its own `VerificationExecutionGroupingPolicy` and execution plan. Offline proof verification inspects existing terminal evidence only; it is not proof reuse and cannot admit an old proof as a new execution.

Hashmarks selects membership and repository evidence. Oh-Goon chooses whether, when, where, and under what execution/certification policy it runs.

`oh-goon-hashmarks-shards` reports local subprocess diagnostics as `UNVERIFIED`.
It displays planned selectors and process exit codes. A zero exit can include
skipped tests, and this command does not prove that the local checkout matches
the producer's source identity. The diagnostic uses exit `2` for unverified
execution and never writes or resumes a verification receipt. Source-bound
verification remains with the ordinary change verification owner.

## Local evidence consumers

Readiness obtains explanatory authored Python metadata through the public
`observe_python_project_declarations` capability. Its public readiness result
retains the exact project declaration, provider input revisions, repository
qualifiers, producer observation identity and loaded identity. The explicit
metadata disclosure excludes unrelated dependency/source configuration and
grants no absence claim over omitted declarations. Missing, invalid and unsupported input do
not become a complete empty project. Authored `requires-python` does not select
an interpreter. Native uv readiness, the local runtime pin, and the selected
extension's launch-entrypoint binding remain native/execution configuration.
Producer input failures appear as unavailable explanatory metadata alongside
native uv's original readiness result. A missing or incompatible mandatory
producer remains an admission failure.

Repository Understanding's evidence-reference hashes and exam input index bind
the exact bytes retained for grading and differential recertification. They are
execution/qualification custody facts, separate from Hashmarks repository
identity and freshness. The existing package owner supplies that frozen input
membership; SECRET answer files are excluded before source indexing. Grader
answer choice, line-coordinate validity, question bindings, exam identity and
grading stay with Repository Understanding and are never sent to Hashmarks as
repository truth. These custody hashes cannot prove repository relevance,
currentness, completeness or absence.

The source-tree policy owns the reserved grader-private answer namespace.
Repository and Skill capture omit that subtree before opening its entries;
explicit private roots and unsafe retained/frozen source deliveries refuse.
Private answer changes cannot change an otherwise identical public capture.
Grader source remains authoritative qualification input and is not disposable
or globally excluded from package/custody identity.
Because native Agents can access their real working workspace, their bound
source capture rejects a private-bearing repository rather than relying on
those filtered members to hide physical files. Existing blind preparation
supplies an appropriate separate public source when required.

Hashmarks repository observations compose the repository's captured context
policy with trusted privacy exclusions applied last. The native producer alone
interprets those rules and reconciles indexes when their fingerprint changes.
Denied source stays unavailable/unsupported, never proof of absence. Policy
mutation invalidates the observation; a repository allow rule cannot expose
the private namespace. These protections classify declared source scope rather
than attempting to recognize arbitrary copied answer text.

The data-only dependency Step uses the explicitly selected native ecosystem adapter and dependency qualification
contract. Its inventory and absence claims describe the supplied lock, not authored
requirements or an installed environment. See [dependency observations](DEPENDENCY_OBSERVATIONS.md).
Hashmarks qualifies the declared input scope, per-context inventory coverage and
negative evidence. Source correspondence, currentness of that input scope, and
repository-wide CodeMap freshness remain separate facts. Oh-Goon applies its own
admission policy to those facts rather than deriving producer qualification again.

Ordinary pytest batches collect through native pytest hooks and retain exact selected
node IDs. They do not need a Hashmarks relevance nomination. A Hashmarks-selected
subset still crosses the producer-validated flat membership boundary above.

Built-in Agent repository discovery/search uses named CodeMap owners over the original
captured bytes. Each local tool session owns one disposable materialization/index;
source observations retain native bounds and revisions. Index preparation runs inside
the original supervised tool process, under its timeout and cancellation budget.
The existing tool runs as `python -m oh_goon.integrations.hashmarks`; this public
package entrypoint invokes the same original tool implementation.
Every model-backed Agent request starts with Hashmarks task evidence over that
captured repository, including provider review, adjudication and proposal. The
producer owns relevance, ambiguity, verification nominations, source observations
and their presentation. Oh-Goon binds the capture and loaded implementation,
places that evidence before repository text in model context, and includes the
original packet in transient supervised Step output. Durable stream evidence
retains hashes, byte counts and line counts; typed review/adjudication claims
persist separately. Historical Game Tape does not retain raw producer packets
or reconstruct model/tool transcripts. See the
[Agent runtime evidence inventory](AGENT_RUNTIME_OWNERS.md#results-limits-and-observations).
Each stateless turn receives the full initial presentation. Its
`presentation.source_identities` carries both the packet and source evidence
identities. Oh-Goon verifies them against the native packet and omits the
redundant outer copies. The capture identity remains in the transport envelope.

Follow-up tool evidence uses the same
producer boundary and native presentation, retaining retrieval locators, source
observations and their producer qualifications. Local model context has an
explicit combined bound. The inner repository JSON and outer observation use
UTF-8 so non-ASCII source stays readable within the existing 16,000-character
observation and 28,000-character total limits. JSON records retain escapes for
line separators and unpaired surrogates. Provider requests count the encoded
UTF-8 bytes including nested JSON escapes. Oversized native disclosure
fails before a model call instead of cutting JSON or discarding qualifications.
Exact captured file reads retain their separate 2,048-byte delivery bound.
For raw reads the supervisor compares delivered UTF-8 bytes with the original
frozen member and reports `source_bytes_omitted`. Later proposal turns
retain selectors and disclose history omissions independently. An earlier
structured observation that exceeds the excerpt limit is omitted as a whole,
so no partial JSON record becomes repository evidence.
Evidence failure stops the Step before model disclosure;
there is no option to skip evidence or replace it with a local selector.
A bounded result cannot prove
repository-wide absence or replace the complete scope of a provider review. Exact
reads of captured repository and Skill resources remain byte delivery.

Filesystem identity uses Hashmarks' public local directory observation. It returns
native input-root identity and separately named physical materialization counts;
ordinary selected-input counts can omit entries that physical storage still owns.
Each requested child has its own native contents scope. Directory member revisions
use another hash domain and cannot substitute for child input-root identity.
Oh-Goon chooses exclusions, owns cancellation and scratch cleanup, and retains
source copying, path containment and execution-boundary re-verification.
The integration inherits Hashmarks' default bound of 100,000 physical entries;
exceeding it fails identity admission without returning partial evidence.

Make/shell declarations, Python manifests, byte-range receipts and ECMAScript
syntax are supported repository observations. Authored shell text does not
establish native expansion or effective environment, and bounded source syntax
does not establish complete alias closure or runtime call targets. Architecture
consumers obtain imported call origins, literal bindings and annotation references
from the producer, including the separate coordinates of decoded forward
annotations. Unknown and conditional origins cannot certify an absence property.
Local AST inspection retains explicit declaration, member and source-range
policy; it does not reconstruct bindings or value-flow graphs.

Native command, lock, version-authoring and progress behavior is protected at its
actual process/CLI/Run/Game Tape boundaries. Those checks replace the retired
architecture interpreters for command arguments, retries, compatibility taint,
lock-parser flow and progress call graphs. Oh-Goon retains architecture verdicts,
approved-owner rules, tool ceilings and physical execution custody. Producer
source candidates do not grant effects or repair unknown native expansion;
unresolved scope follows the existing execution policy. See the
[execution-authority contract](EXECUTION_AUTHORITY_CLOSURE.md).

This [HUG-179](https://linear.app/hugloss/issue/HUG-179) migration uses the existing
public API and qualification owners. Import protection and a bounded semantic
audit do not establish that every repository-intelligence path is qualified.
Qualification grading and SECRET answer truth remain outside repository retrieval.

Detailed producer implementation provenance is unavailable until a supported
public diagnostic API exists; the public loaded implementation identity remains
authoritative.

## Native Git witnesses and repository content

`GitService.observe()` owns the native Git witness used by init, plan, update,
review, migration, Fleet attempts and managed-workspace lifecycle. Git branch,
HEAD, status and changed paths retain Git's scope. A rename includes its source
and destination for allowed-write checks; a copy includes its changed destination.
Malformed or truncated successful status output is an observation failure.
Unavailable status is never sufficient for a clean-tree or allowed-write gate.
Git staging, commits, cancellation and uncertain publication stay with Oh-Goon.

| Evidence | Owner and accepted use |
| --- | --- |
| Git position, status and changed paths | Native Git execution preconditions, allowed writes and operation reporting |
| `pyproject_sha256`, `uv_lock_sha256`, legacy `state_id` | Oh-Goon operation/attempt provenance and manifest preconditions; historical fields retain their definitions |
| Selected source identity, source freshness, dependency qualification, impact and verification relevance | Hashmarks, consumed through the public integration API |
| Captured source, execution custody, outcome and recovery | Existing Oh-Goon source-admission, Fleet, Journal and reconciliation owners |

The legacy fingerprint samples Git status and two files sequentially. It is not
an atomic source snapshot and does not identify arbitrary repository bytes.
`RepositoryEffectFence` and the strict Fleet post-run Git guard check these limited
Git/manifest conditions; captured source admission separately uses Hashmarks
content identity. Equal fingerprints
cannot prove that an uncertain worktree effect did not happen: a second source
edit in an already dirty tree, or a write followed by restoration, can leave the
fingerprint unchanged. Without a canonical operation report, such equality keeps
worktree-mutation recovery `INDETERMINATE` and blocks automatic replay. Recorded
historical reconciliation results remain readable without reclassification.

No separate Hashmarks Git API is required for these witnesses. Its existing
`RepositoryIdentity.observe_inputs()` and `observe_directory()` establish scoped
filesystem evidence; they do not replace Git refs or authorize Git lifecycle.
For a single-file content identity, Oh-Goon retains both `hash_file()`'s digest
and its hashed-byte count from the same producer result, without a later stat
that could describe a different file revision. This low-level streaming digest
does not claim stable selected-input observation or repository-wide freshness.

## Runtime/source correlation

Oh-Goon captures operational observations and binds them to the original
Run/Step/Attempt. Interpreting which repository member, line, symbol or dependency
that observation refers to is Hashmarks-owned repository intelligence, consumed
only through the public `oh_goon.integrations.hashmarks` API. A bounded request
uses the admitted source identity/revision and already-known workspace/path
evidence; responses retain provenance, freshness, completeness, ambiguity,
unsupported state and omissions. Unavailable producer precision remains unknown
or refused, never repaired with ambient Git, filesystem or traceback heuristics.

Native Agent prompts expose `correlate_evidence` through the existing supervised
Hashmarks command over the frozen captured repository. Its private query file
contains the JSON keyword request for the public `CodeMap.correlation.observe`
operation: `bundles`, with optional producer-owned path mappings, relationship
bounds and previous correlation. Hashmarks validates that request and owns source
resolution and equivalence. A mapped path alone leaves source equivalence unknown;
only the producer's supported typed source claims can establish a match or mismatch.
The complete packet and native presentation retain the capture/loaded-producer
binding, caller-claimed diagnostic provenance, ambiguity, completeness and omissions.
Prompt disclosure either fits the native projection intact or refuses it.

This headless follow-up command does not collect diagnostics or add automatic
correlation to Runs. Game Tape, diagnostics and Scout may project qualified facts
beside execution evidence through their existing owners. Correlation obtained
after admission cannot change the active Run's frozen verification membership,
acquire custody, establish causation or establish a terminal result. Installed
harness conformance remains specific to the selected implementation and mode.

## Captured-source navigation profiles

The catalog's **Inspect area** action calls the existing catalog service's
`navigation-profile` endpoint. After repository-instance admission, the service
uses the public `validate_repository_navigation_request` helper to reject invalid
selector syntax before capturing source. It then captures the selected repository
under the same source bounds and visibility policy as exploration, and invokes the public
`oh_goon.integrations.hashmarks.observe_repository_navigation` adapter. Hashmarks
owns the measurements and synchronizes its profile observation. The consumer
does not create another call graph, ranking or persistent index.

Automatic requests select a literal repository-relative file or directory and
at most 16 targets, with a default of eight. Catalog transports the area input
verbatim, including significant directory-name whitespace; only an empty input
selects the repository root. Exact requests select one to 16
distinct native `path::qualname` locators without a path filter or automatic
limit. Exact catalog choices require the source authority that displayed them;
a changed capture or repository instance refuses the request. The response keeps
the original native profile and presentation alongside typed display fields.
Snapshot path admission binds the selected and resolved source roots to the
displayed repository instance before reading them. A temporarily redirected
ancestor cannot supply another repository's bytes under the original authority.
Both Catalog reads refuse a selection that would strip all or part of the
grader-private namespace from a source path during capture. When the complete
namespace remains in the copy, the native visibility policy excludes it.
The existing snapshot owner revalidates the temporary source after observation;
its facts cannot retain the original authority if those captured bytes changed.
Edits only to the live repository leave an unchanged historical capture valid.
An exact-symbol profile stays bound to the displayed search capture, exact
selection scope, requested target count and symbol occurrence. A refreshed
search with a different or unavailable capture clears that selection and cancels
its pending read; a standalone area profile keeps its independent capture.
Selection counts describe eligible indexed callables within the requested
scope, not complete repository coverage. Callees may cross the selection path.

The installed producer's absent language, call-analysis, coverage and verifier
reason fields remain **not reported**. The UI does not infer them from filenames
or reinterpret zero observed verifier paths as absent tests. Overlap scanning and
continuation are outside this consumer action. Existing catalog metadata review
and execution still require their own source-bound preview and approval.
Profile controls revoke that pending approval while preserving an already
submitted Run, its Game Tape link and its retained-artifact export controls.
Catalog reports progress stream failures and errors loading or refreshing
completed details only for the matching original Run. During a failure an absent
recorded result stays **unknown**. A failed refresh can retain previously
recorded facts alongside the read error. Successful
recovery uses the existing read owner and preserves Run and export identity.

Native Agent prompts expose `navigation_profile` through the same captured-source
command and bounded private JSON query file. The request accepts `path` and
`limit`, or exact `targets`. It uses repository-relative paths without the
`repo/` transport prefix. Selection paths and symbol names must encode as UTF-8.
Selection syntax, bounds and combinations are validated before opening the
repository evidence scope or creating native state.
The raw packet retains capture and loaded-producer
identities; all prompt paths also bind the reported producer version, `repo/`
namespace and non-absence qualification to the loaded captured-source observer.
Prompt disclosure requires the caller's expected request and preserves the
native compact presentation intact or refuses an exceeded budget. Presentation
omissions remain distinct from profile selection omissions. Schema, producer,
request and presentation checks establish transport conformance, not independent
semantic authentication of arbitrary externally supplied packets.

These observations grant no execution, verification sufficiency or result
authority. Installed native-harness qualification keeps the existing mode and
environment scope described in [harness compatibility](AGENT_HARNESS_COMPATIBILITY.md).

## Relevant development admission

The development check owner consumes supported Hashmarks verifier nominations
for the captured Git change set. Direct and bounded indirect source-qualified
links remain distinct from owner-completeness or negative evidence. The supported
producer's `verification.changed_set` operation uses `limit=2` for each changed
member within one native root/lifetime. A global two-target cap cannot drop
another member's proof, and the consumer does not rank or rebuild relationships
from ownership graphs. Hashmarks retains selection authority and its original
ambiguity, omitted-reference and truncation qualifications.
Each observation retains its complete native changed-set packet. The ordinary
executable projection omits duplicate contexts and relationships; support and
dependency admission retain their consumed relationship views. Canonical packet
facts and exact membership remain unchanged.

Two consumers can fill both target slots when a changed verifier also
provides a fixture. If Hashmarks classifies the change as a verifier and
reports omitted targets without returning the verifier itself, request
its file nomination within the same native read. Reuse an existing explicit
policy nomination for that file when available. Check the returned path.
An executable nomination must cover the entire file at its current revision.
If Hashmarks reports the file as unavailable, preserve that observation
alongside the consumers. For example, a TypeScript file copied as test data
can have Python consumers without a runnable Vitest target. In both cases,
keep the bounded packet intact, including its omissions. Native collection
and the independent merge check still determine which cases must run.
The [regression](../../backend/tests/unit/integrations/test_hashmarks_development_verification.py)
also checks that a nomination from before an edit cannot qualify the new file.

Required policy proofs and changed-test nominations remain explicit. Oh-Goon applies accepted
fast/daily cadence and native result admission; it does not infer another impact
graph. Missing consumer proof stays SELECTION_UNVERIFIED or uses a specifically
justified bounded execution-policy fallback. That policy cannot supply missing
repository meaning or strengthen unknown producer scope. Policy protection is a named execution-policy
obligation, not a Hashmarks-inferred relationship. See the
[CI contract](../CI_CD_CONTRACT.md#repository-checks-on-github).

The bounded fixture journey qualifies Python and TypeScript descendants copied
by supported default `shutil.copytree` syntax through the released producer,
development admission and real native pytest accounting. Consumer scope remains
incomplete, and an independently changed verifier retains its own obligation.
The batch receives the explicitly admitted checkout as its source root rather
than observing the tool's installation checkout. This proof does not qualify
arbitrary copy syntax, complete consumer coverage, TypeScript execution or every
Fleet/native environment.

Native reconciliation and task preparation happen before the composite read scope.
Dependency observation captures its bounded source inventory once and reuses
those reconciled native contributors. The read constructs fresh observations after preparation;
stale packets are not repaired or relabeled as current.

Backend runtime dependency changes use the released producer's public lock
before/after delta and dependency-consumer evidence. The adapter supplies selected
distribution `METADATA` and `RECORD` from the native uv environment; package-name
similarity does not establish import ownership. Consumer queries use an explicit
inventory of admitted `backend/src` Python files from `native.files`. Hashmarks
owns the module correspondence, import observations, changed-set relationships
and nominations; Oh-Goon retains those facts and applies the existing execution
admission. Each chain keeps the consumer source's intact changed-set packet; the
changed lock is connected by retained dependency evidence. This does not introduce another
resolver or impact graph.

The released producer's `dependencies.verification()` composes those chains once
per explicit source chunk. Oh-Goon retains each intact composite and projects its
exact consumer, verifier, target and relationship indices; retained readback uses
the public adapter's producer validation rather than reconstructing relevance.
Producer `selection_changes` supplies component, selection, inventory and scoped
root/incoming-relationship endpoint facts. The native delta validator binds them
to the retained before/after observations. Accepted dependency-change shapes,
Python proof admission, cadence and native collection remain Oh-Goon policy.

Pytest-domain file nominations remain advisory until the existing native collector
establishes executable members under the admitted configuration and cadence. The
development owner preserves native selected/deselected members and empty advisory
targets alongside the raw producer evidence. Empty support-file nominations cannot
replace a component's required chain to a collected verifier. The execution batch
owner independently collects the admitted files and accounts for exact native
execution membership; the trusted-base gate also checks the plan's file set.
For changed Python sources, the trusted base independently observes ordinary
native membership once in the existing backend, tooling and cross-owner
contexts, then requires exact passed selected cases from changed files. This
does not broaden local focused planning or execute deselected journeys. The
configured frontend's positive self-nomination policy is a logical obligation,
not actual native collection or a claim over fixture-only projects. Other
unavailable native project contexts stay explicitly unverified through the
existing planner; source-role syntax cannot establish membership or absence.

Every changed existing runtime component must have a positive qualified
consumer-to-verifier chain. The aggregate `consumer_scope` stays incomplete with
`negative_evidence = "not-admissible"`: a selected chain does not prove complete
consumer coverage, runtime import closure or repository-wide absence. A single
existing replacement may introduce up to 32 unique required selections when native
path evidence and unconditional runtime edges bind each selection directly to the
upgraded, imported parent, itself required by an unconditional application-root
edge. The chain retains both selection identities and the
parent's qualified source/verifier evidence; it does not invent direct imports of
the introduced package. Other component additions, removals or forks,
dependency-policy changes, unavailable or
mismatched metadata, stale/truncated required delta or consumer observations and
missing chains remain unverified. A changed-set packet's aggregate search may be
incomplete, truncated or ambiguous while an individual native edge positively
identifies its source and target. Admission retains the raw producer qualifications and
uses only those exact positive relationships; it does not upgrade scope to complete.
The CI contract names the additional native lock, Python capability
and package-build obligations. These nominations retain repository-evidence-only
authority and enter the existing trusted-base proof protocol; they grant no
execution authority or producer-identity exception.

The trusted controller independently observes dependency admission while its
existing candidate-locked native environment is alive. Only immutable base
admission code runs there; candidate repository source is evidence input. The
loaded producer must match the admitted identity, and the fresh chains must point
to actually executed verifier files. Fresh installation metadata and native
observation identities remain separately proven rather than being relabeled as
the candidate process's earlier observations.

Documentation images use the same boundary. Hashmarks' native
`verification.changed_set` projection supplies source-bound content kind, byte
count, media signature, LFS pointer state and observed consumers. Oh-Goon retains
those facts unchanged and applies the named **bounded documentation-asset policy**
to additions and current modifications under `docs/assets/`: observed binary image
bytes up to 1 MiB, at least one syntax-qualified Markdown image or link consumer,
and no observed product, test, build or unqualified consumer. Every supporting
member must be present with a current observed revision. Incomplete source reads,
candidate or byte bounds, unresolved pointers and absent bytes cannot qualify.

This policy does not establish repository-wide absence of consumers. The producer's
global consumer scope remains `unknown` and negative evidence remains inadmissible;
its source coverage and truncation describe the bounded observed candidates.
Packet-level verifier truncation and repository-wide freshness remain separate
qualifications. Oh-Goon binds admission to the captured candidate before and after
the native read, and the immutable base controller independently reobserves the
asset and supporting sources using its own installed, trusted Hashmarks. Candidate
evidence must equal that observation; no candidate parser or validator is imported.
Both observations first reconcile discovery once through Hashmarks' native index
owner, so a cached map cannot omit a newly added indexed reader.

A media signature is not an image integrity, dimensions, rendering or authenticity
check. There is no local PNG parser or filename exception. Git/LFS materialization
owns acquisition: an LFS pointer identifies expected object metadata, while
hydrated image bytes are required for this policy. Deleted assets and the absent
side of a Git rename still require separate base-side evidence and remain
`SELECTION_UNVERIFIED` when no qualified verifier covers them.
