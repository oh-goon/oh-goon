# oh-goon CI/CD contract 🧹

> Old hacky code, gone. If it doesn't validate, it doesn't run.

This document is the short product-level contract for local CI/CD execution. The detailed mechanics live in [`development/FLEET_PLANS.md`](development/FLEET_PLANS.md), while [Architecture](ARCHITECTURE.md) explains the current ownership boundaries.

CI platforms own their triggers and host jobs. A workflow that invokes an
Oh-Goon Plan enters the same FleetRun admission and Step/Attempt path as local,
scheduled, ML, application and agentic work. It does not gain a CI-specific
runner. The [canonical execution boundary](execution-boundary.md) uses a fresh
Run process and atomic SQLite custody claim. That worker consumes already-admitted
facts without reselecting work; neither a worker exit nor a hosted job result
replaces the original Fleet/Journal terminal outcome. The test-batch processes
used to verify this repository below are native verification infrastructure,
not a second production FleetRun path or evidence of complete HUG-181/HUG-183 qualification.

Repository meaning comes from mandatory Hashmarks through the public
`oh_goon.integrations.hashmarks` SSOT API. The
[Hashmarks requirements](development/OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md)
retain producer identity, freshness, scope and uncertainty; unavailable producer
precision permits conservative execution policy or refusal, never a local
semantic replacement. Execution grouping, retries, cancellation, results and
certification remain Oh-Goon-owned.

## Repository checks on GitHub

[Relevant verification](../.github/workflows/ci.yml) chooses a scope before
installing tools. Git counts paths between the actual base and checkout, excluding
Markdown and `generated/`. A rename counts both the old and new names.

At **64 paths or more**, GitHub skips per-file impact analysis. The
[portable jobs](../.github/workflows/portable-checks.yml) run six static checks
and `make test-execution-fast` in parallel. The five-minute target covers
admission through the independent gate. Each of the seven parallel jobs
has a ten-minute limit. A timeout blocks the merge.

- Backend and repository tooling check lint, formatting and types. Frontend
  checks types, lint, dependency boundaries, theme, translations and quality
  floors. Architecture, generated contract freshness and release locks retain
  their own checks.
- The existing execution target covers locks, Fleet admission, scheduling,
  worker settlement, cancellation and SQLite. Its Make recipe owns the test
  files and marker.
- The execution job also runs the ordinary independent application tests
  through the native batch runner. The frontend job checks application
  history in Vitest and opens the same recorded Run in English and Swedish
  in Chromium. Scheduled regression retains the complete portable portfolios.

The independent gate recomputes the route and requires every scheduled job.
It reads the original execution target from the base Makefile using a dry run.
The base batch parser supplies the expected test files and marker. The base
receipt readers check the original candidate, scope, membership and native
outcomes. Only this readback omits the unused Hashmarks installation. Test
jobs install the complete frozen environment. A failed job can be retried
without replaying successful owners from the same run. Missing, stale or
failed receipts block the gate.

Smaller updates use targeted selection. A selection error cannot switch routes.
Hashmarks supplies a bounded pair of its selected and source-reference verifiers,
with direct and indirect relationships and the original search qualifications;
Oh-Goon admits the affected fast tests, bounded real proofs and applicable
static/contracts. The existing native batch owner collects and executes that
flat membership. It retains source/configuration/environment identity and exact
results. A nomination does not establish whole-owner coverage, and bounded
producer qualifiers remain visible.

Configured native Vitest collection determines which frontend advice belongs
to that runner. Uncollected advice remains explicit and cannot be credited from
passing aggregate counters. Execution and aggregation require the admitted file
occurrences, preserving configured project variants instead of deduplicating them.
The same flat advice is also observed by the configured Chromium Playwright
project. A package-manifest runner hint cannot substitute for native collection.
Playwright retains native case/project/repeat occurrences and requires every
actual attempt to pass; skipped, retried, flaky, omitted or extra results refuse.
The existing browser owner controls fixture startup and cleanup. Browser engines
are prepared only when the admitted plan actually contains browser cases.

Targeted verification admits one immutable plan, then runs its static checks and
selected behavioral proof in separate GitHub jobs. Static checks have 15 minutes.
The behavioral job has 30 minutes for setup, all selected tests, timeout
refinement and receipt upload. The native batch runner retains its existing
per-batch and per-test deadlines and complete selected membership.
GitHub owns job scheduling, and each runner owns its own prepared environment.
The jobs do not select work again or share mutable test infrastructure.

The existing `selected-proof` job combines the applicable phase receipts into
the original complete result. Missing, duplicate, failed, cancelled, stale or
foreign-source parts cannot qualify it; a phase receipt alone is never merge
proof. The independent `merge-gate` validates that complete result
against trusted-base policy. Empty phases require no execution job or dummy
receipt. Rerunning failed jobs for the same frozen source retains successful
job artifacts by their original IDs, including when their attempts differ.
The independent merge gate has its own 15-minute job budget for locked toolchain
preparation, fresh native producer/static-project observation and ordinary test
collection. It does not execute the selected tests again. Job setup shares that
budget; expiry remains unverified rather than qualifying a partial observation.

Development verification and explicit hosted focused feedback select the native
batch owner's `--fail-fast` policy. Each pytest process receives `--maxfail=1`;
after a terminal batch failure, the same owner stops queued work and cancels active
process groups through its existing cleanup boundary. Concurrent failures can
already be in flight. The original selection stays in the receipt, with actual
attempted/completed members and missing proof retained. An intentional first-failure
stop is reported separately from a timeout and cannot qualify a merge. Successful
runs still execute the complete admitted selection. Daily/release callers retain
the comprehensive default, including independent failure reporting.

Each workspace nomination uses one native Hashmarks observation. A stale
contributor is reconciled outside its read scope, then the whole workspace
observation is recomputed. Partial observations and required-check rows from a
failed attempt are discarded; repeated drift or unavailable evidence fails
without weakening selection or requiring a manually warmed index.

Development nominations, admitted plans and individual native reports each
keep an 8 MiB JSON limit. Phase and aggregate results carry the full plan
alongside execution receipts and have a 16 MiB limit. The writer, aggregator
and independent gate use the same bounds. Compact JSON preserves all
producer packets and qualifications.
The writer counts encoded bytes while staging and refuses oversized output
before atomic publication. The matching readers reject oversized input. This
transport budget does not change native nomination limits, test membership or
coverage claims, and overflow remains `SELECTION_UNVERIFIED`.

Targeted admission is available locally through `make check` or `make test`.
Use a focused owner test while editing; these front doors do not run unrelated
complete suites. `VERIFY_BASE=<commit> make check` selects an explicit comparison.
Small local edits repeat the affected native file or test case, rather than
repeating every owner or the complete merge proof. Run `make check` once the
change is coherent; `make merge-check` is an optional deliberate local rehearsal,
not another mandatory step after that check. Local relevant checks request two
workers and hosted checks request four, both clamped by native capacity. Cheap
Ruff/format feedback stays first. The independent Types and Architecture owners
may overlap with at most two processes; generated/package/frontend owners remain
ordered. Failure or source drift cancels and settles started children through
the original native command owner before reporting incomplete proof.
`make merge-check` produces candidate-bound selected proof for independent gate
validation. `make broad-diagnostic`, complete owner targets and `make release-check`
remain explicit broad diagnostics/daily/release actions, not hidden prerequisites
of ordinary changes.

A ready PR or merge group checks its effective checkout SHA against its actual
base. The PR head is recorded separately where it differs. Native Git accounts
for additions, deletions and both sides of renames; local feedback also includes
untracked source. The same observation retains removed members separately;
the independent controller derives that membership again from its own Git diff.
Removed source and tests cannot supply execution receipts. Their removal does
not claim that no consumers remain: surviving changed sources and tests still
require their ordinary qualified behavioral proof and applicable static checks.
Missing required executable, shared-fixture or dependency proof outside an
admitted bounded route remains `SELECTION_UNVERIFIED`; it never passes as an
empty selection or silently launches the daily corpus. Governing instructions,
workflow/result policy and selector changes require the named
**verification-policy protection** obligation. Shared fixture or dependency
uncertainty cannot be excused by that generic policy proof.

Verification-support sources may use the named **bounded verification-support
proof** when an intact native changed-set packet supplies positive consumer
relationships bound to the exact source and verifier revisions. Existing native
collection and successful execution must include a qualified consumer; an empty
or cadence-deselected target alone supplies no proof. The explicit native
certification disposition below records deferral rather than execution proof.
Dynamic consumer scope remains incomplete and no whole-owner coverage is
claimed. Missing or unqualified relationships retain `SELECTION_UNVERIFIED`.

The **bounded native owner proofs** use the existing owners when a current
producer observation cannot qualify a consumer relationship. They are execution
policy, not replacement repository evidence. Raw producer packets, unknown
consumer scope and `owner_coverage: not-claimed` remain intact. Stale observations
cannot use the API/frontend fallback, and already qualified sources retain their
normal proof route. An immutable base controller must contain the policy before
a candidate can consume it.

- The **bounded native build proof** admits an isolated Hatch editable-source
  mapping or build-hook change with unchanged dependency, lock and other project
  declarations. Mappings must resolve to committed, canonical, contained authored
  source; generated environments and excluded source never qualify. Existing
  native package, standard-wheel/archive and installed-wheel checks are required.
  The same owner admits a change confined to `[project.scripts]`, with every
  other TOML declaration and the native lock unchanged and no simultaneous
  build-hook change. A fresh locked native uv installation must materialize the
  exact console-script registry and executable wrappers; native `importlib`
  must load each registered callable. This does not qualify repository consumer
  completeness or reinterpret pytest applicability as a direct reference.
- The **bounded shipped stdlib project proof** requires the original compiler and
  captured standalone Python project, with explicit empty runtime dependencies
  and no optional/group/uv overrides. Its own locked uv environment runs native
  unittest discovery and execution with nonempty, exact, all-passed membership.
  The existing template catalog census/admission and original native example Run
  also protect Plan/Goon wiring and its machine-consumed scenario fixture.
- The **bounded HTTP API boundary proof** requires actual changed native API
  integration tests, backend static checks and generated-contract freshness for
  unresolved route inputs. Passing an unrelated or empty test cannot substitute.
- The **bounded Python CI example proof** covers only the existing adapter and
  copied GitHub/GitLab recipe files. It requires the native CI adapter acceptance
  cases, native Bash provider delegation/exit tests, Python static checks and
  architecture. Provider syntax and local shell proof retain their scope;
  actual hosted qualification remains source- and provider-specific.
- The **bounded frontend boundary proof** requires an unchanged native frontend
  tool configuration, actual changed component tests, a native-collected Chromium
  journey and the existing frontend static/i18n/contract checks for unresolved
  authored frontend inputs. It makes no whole-consumer or browser/APP claim.

The plan names the exact source scope and mandatory native proof. The base derives
that obligation independently and validates actual receipts. Its existing ordinary
pytest collection also protects all ordinary cases in mandatory proof files,
including unchanged files; selecting one easy case from the same file cannot
replace a wheel, native-project, compiler or Run proof. Missing or unsuccessful
membership stays unverified. These routes introduce no impact graph or per-file
coverage manifest and do not expand to the unrelated daily corpus.

Ordinary Markdown under `docs/`, explanatory `README.md` files under `examples/`
and `templates/`, and root `CONTRIBUTING.md` use the existing
[documentation contract](../scripts/tests/test_documentation_authority_contract.py)
and architecture through the same admission, execution and trusted-gate owners.
This bounded route requires no verifier nomination; code fences alone do not
enlarge it. It claims neither a qualified nomination nor whole-owner coverage.
Verification-policy paths retain their named protection, and the machine-consumed
`docs/certification/` corpus is outside this documentation fallback. Adjacent Skill
Markdown, YAML/TOML configuration and executable sources retain their applicable
proof; a README's location does not admit them as documentation. Other changed
code retains its applicable checks, and actual check failures remain blocking.
The root `LICENSE` remains non-executable by its declared document owner.

Backend runtime dependency updates have a bounded admission path through the
released Hashmarks lock-delta and consumer APIs. Before/after lock observations,
selected distribution `METADATA`/`RECORD` from the native uv environment, and an
explicit native file inventory of `backend/src` Python source support qualified
consumer-to-verifier nominations. In this consumer-graph route, every changed
existing runtime component must have a positive chain to an executable verifier.
The retained `consumer_scope` remains incomplete and its negative
evidence is not admissible; these chains establish the selected positive
relationships without claiming all consumers have been found.

In the consumer-graph route, a single existing dependency upgrade may introduce
up to 32 uniquely selected required dependencies. Each introduction needs a
producer-qualified direct path from the upgraded selection, an unconditional
runtime dependency edge, current inventory and installed metadata, and the
parent's qualified source-to-verifier chain. An unconditional runtime edge from
the application root must also bind the upgraded parent. The evidence names the
actually imported parent separately from the new selection; it does not claim
that the new dependency is directly imported by Oh-Goon. Conditional, optional,
development-only, ambiguous or bounded-out paths cannot establish this proof.

A Hashmarks-only upgrade has a separate bounded proof route when the parsed
backend project declaration is unchanged except for its existing mandatory
direct `hashmarks` requirement, including native extras selected on that required
reference. This compares declaration intent, without interpreting extra names,
dependency markers or versions. Native uv validates/materializes that intent and
owns the lock and transitive resolution;
new transitive components do not require a source-consumer graph prerequisite.
This route runs focused startup, loaded-producer-identity and native integration
proof, the existing protected-policy checks, and the native lock, Python
capability and package-build checks. Existing public-source and lock policy still
applies. This bounded route makes no whole-consumer-coverage claim.

The existing native pytest collector resolves all advisory Python verifiers before
plan admission, using the execution configuration and cadence. Evidence retains
selected and deselected members and empty advisory targets; a support file with
no collected tests cannot count as a source's required verifier. Changed tests
and mandatory policy checks need ordinary executable members, with the explicit
native certification disposition below. The original batch owner independently
collects the admitted files for execution; the plan's file set and the exact
native execution membership remain separately checked.

Ordinary admission may retain `certification_deferred` with `status: NOT_RUN`
for a nonempty test file whose native deselected members all carry pytest's
actual `certification` marker under the fixed ordinary exclusion. Test-owned
support may retain the same disposition only through intact producer-qualified
positive relationships to those certification consumers. This does not prove
complete consumer scope or classify the deferred work as passed. Changed
production sources still require ordinary qualified proof, and mandatory policy
checks must execute. Empty tests, missing relationships, unrelated filters and
slow/daily exclusion alone do not qualify. The trusted controller independently
recollects the same ordinary contexts, including the recorded support consumers,
and verifies their native marker facts before accepting the deferral. Selected
native qualification remains specific to its harness, mode and environment.

Outside these bounded routes, other added components, removed or forked
components, changes to optional/group/build declarations,
Python runtime requirements or uv source/workspace policy, and missing or
mismatched metadata, stale or truncated required lock/metadata/consumer
observations, or a component without a qualified chain remain unverified.
The wider verifier search may remain incomplete or truncated: admission retains
those qualifiers and uses only its exact positive source-to-verifier edges.
It does not claim the verifier graph is exhaustive. Supported dependency updates
also require the **Native package** obligation: `backend-lock-check`,
`backend-python-capability-check` and
`backend-package-build-check`. The existing trusted-base gate validates the
applicable bounded route, meaningful execution and independently observed
producer identity through the same proof contract. The consumer-graph route
also requires retained `LINKED` evidence.
For the consumer-graph dependency route, the trusted controller also observes
the candidate lock and installed metadata independently in its existing native
dependency environment.
It uses immutable base policy and the candidate's locked producer, and requires
fresh positive chains to the verifier files whose execution was proved. Separate
installations retain their own metadata provenance and observation identities;
one installation's paths or generated entrypoint bytes are not identity for another.

The named **bounded documentation-asset policy** covers newly added or currently
modified images under `docs/assets/` up to 1 MiB. Hashmarks must observe the image
bytes, a media signature and positive syntax-qualified Markdown consumers. All
observed consumers must qualify as documentation uses; product, test, build and
unqualified references block this policy. Incomplete or truncated asset source
observations, absent bytes and unhydrated LFS pointers also block it. There is no
special filename or extension-based exemption. Architecture checks still run.

The bounded policy retains the producer's global consumer scope as `unknown` and
does not claim no behavioral consumer exists. Signature evidence does not validate
image integrity or visual authenticity. The trusted base controller independently
reobserves the exact asset and supporting sources with its installed Hashmarks,
inside the existing candidate identity checks, and compares the retained evidence.
Git renames still include the absent old path; its unresolved base-side consumer
scope remains unverified. See the
[Hashmarks boundary](development/HASHMARKS_EXECUTION_LAYER.md#relevant-development-admission).

`REAL_LIFECYCLE_QA.md` and `REAL_LIFECYCLE_QA.yml` govern qualification.
Changing either requires the named **real-lifecycle QA protection** obligation:
its existing ledger/Make contract test in addition to the two verification-policy
checks. The immutable base controller derives the same requirements from actual
changed paths. Other documentation and shared fixtures retain their own evidence
requirements.

Numbered section banks directly under `docs/certification/answers/` use the
named **grader answer-material protection** obligation. They require the existing
Repository Understanding loader/blueprint tests as well as verification-policy
protection. The answer files stay outside Hashmarks nomination inputs and
repository evidence; native grader checks validate their schemas and references
against the admitted source. This proof for numbered banks claims no repository
consumer coverage and does not admit nested files, other filenames or separate
audit and lifecycle registries. The exact sibling `benchmark-integrity.yml` uses
the same grader-only protection with its own bounded current-registry loader,
challenge-delivery, identity and public-manifest privacy tests, rather than the
numbered section proof. Unrelated private registries remain unqualified. Both
routes keep answer truth outside Hashmarks, and their policy must already be
present in the immutable base controller before changed material can qualify.

Merge-mode plan admission retains diagnostic JSON but refuses unresolved scope
outside its bounded routes or missing required behavioral proof before publishing
proof-selection outputs or preparing native-test capabilities. Existing frontend
static requirements are resolved from native changed paths before admission so
normal locked npm preparation supplies the actual compiler for observation.
This preparation establishes capability, never verification. Focused feedback may
execute the admitted checks in an incomplete selection and aggregate their original
receipts. It retains every unresolved selection reason and validates every claimed
bounded proof; an unadmitted source does not acquire proof from another passing
check. Candidate, source, producer and dependency-environment freshness still apply
before and after focused execution. Merge execution refuses unresolved selection
before starting checks. Focused success remains **FOCUSED / NOT_FULLY_VERIFIED**
and cannot satisfy the independent trusted-base merge gate.

`daily` marks expensive ordinary journeys assigned to full regression. It is
separate from `slow` (exhaustive variants), `process`, `scale` and `certification`.
Normal selected pytest excludes `certification`, `slow` and `daily`; a necessary
critical/reproducer proof must be explicitly admitted rather than omitted by
association. Changed daily test logic needs meaningful bounded execution; missing
precision blocks qualification instead of expanding every parameter automatically.
All retained portable instances, including unrelated fast tests, remain in the
unfiltered daily portfolio.

Hosted execution uses `--report` to keep the full structured plan, selected
native receipts and diagnostics in the private JSON artifact. Its console output
is a bounded candidate/status/owner-exit summary, not a second copy of native
receipts. Invocations without `--report` retain their full JSON stdout for
existing direct consumers. Neither output mode changes selected checks, their
result authority or independent validation.

The merge route requests the native batch owner's compact verification report:
exact selected/passed membership, effective pytest outcomes, source identity and
native collection remain in the proof. Repeated attempt history, batch commands
and output captures stay in the existing detailed local receipts rather than
being copied into the bounded merge transport. Daily and diagnostic callers keep
the full report by default. Projection never turns a skipped or failed member
into a pass.

The candidate job emits **MERGE_PROOF_READY** only after its selected checks.
The required **merge-gate** separately checks out the immutable base controller,
validates the bounded same-run proof artifact and retains its independently
base-owned interpreter, package and decisions. Candidate source is data except
for the narrowly selected native collection children described below. Missing,
skipped, failed, cancelled, stale or mismatched proof cannot qualify. The base
control also rejects missing owners and surviving changed ordinary tests without
meaningful execution. Absence of reviewed base
controls is **CUTOVER_UNVERIFIED**. A deferred PR event uses the nonrequired
name **verification-deferred**. Explicit hosted focused feedback still reports
**FOCUSED / NOT_FULLY_VERIFIED**.

Complete native `classification.static_project` evidence can admit an authored
frontend member containing only type declarations and explicit type-only imports
to the named **native type-only static-project proof** obligation. The producer
must establish complete syntax, exact native project membership, selected compiler
identity and the complete configuration-input ledger. Runtime execution and
repository-negative evidence remain unestablished. Python aliases, runtime models,
value syntax, recovered parses, missing compilers and unknown project facts retain
their ordinary qualified behavioral-proof requirement.
The normal Hashmarks dependency selects its released `syntax` extra; native uv
materializes the committed parser selections before admission.

This route requires the existing frontend static owners and every applicable
generated-contract owner to execute for the exact captured source. Their receipts
retain native command completion, Node/npm entry-file identity, selected compiler,
configuration and execution environment. The trusted base independently reobserves
the same public producer facts with the actual native compiler and compares that
context with the owner receipts. A retained named obligation may request only one
bounded toolchain preparation: base code first validates the fixed frontend root,
source, package/lock shape and trusted npm configuration, then invokes normal
`npm ci --ignore-scripts` separately from Python dependency inspection. Source and
package inputs are fenced before and after preparation. Missing or forged requests
cannot waive final source/proof validation. Node selection remains with the existing
setup-node pin/cache owner; this adds no unconditional Node requirement or new gate.
This exemption requires package, lock and npm configuration bytes identical to the
reviewed base, checked before preparation and independent native observation;
unreviewed compiler implementations cannot establish this exemption's authority.

The trusted controller independently observes the candidate's Hashmarks producer
from its committed native dependency lock. After validating the proof and source,
native uv prepares a fresh dependency-only environment: frozen lock, no project or
workspace installation, no source builds, and the trusted interpreter explicitly
selected. The existing public-lock policy rejects local dependency sources first.
Native workspace discovery must resolve to that exact backend project before
materialization; an enclosing workspace cannot substitute another lock.
The artifact-identity phase reads distribution metadata and calls the trusted
Hashmarks public identity API over the contained installed package without
importing it. Required dependency admission may then use that dependency-only
runtime with immutable base admission code and the released producer; candidate
project code and build hooks remain unavailable in that phase. Missing, ambiguous, escaped,
oversized or mismatched producer evidence remains unverified. The candidate source
is checked again after this observation. This permits a normally locked producer
upgrade without confusing the base controller's older runtime with the candidate's
producer or granting a version-mismatch exception.

For changed Python sources, the same merge gate observes ordinary native pytest
membership once for each existing backend, tooling and cross-owner invocation.
The local planner and editing loop continue to collect only relevant targets.
After the separate no-build dependency phase, native uv prepares the candidate's
committed `dev`, `quality` and `build` groups and project for this explicit
collection exception. Base control stays in the base process; it never starts
its orchestration parent with the post-install candidate interpreter or its
startup hooks. Only the existing native collector children use candidate Python
and import candidate tests, with the immutable base collector hook file.

Resolved source, interpreter/environment, actual cwd, config identity, argv,
exclusions and cadence marker are transported and verified before collection.
Native selected and deselected membership stays distinct; the retained projection
names changed files only and keeps full-scope counts and membership identities.
Changed ordinary selected cases require exact passed execution evidence even if
the candidate plan hides their role. A source-shaped helper is not made a test
by its filename. Deselected slow/daily/certification journeys remain separately
selected and unverified here; collection never counts as test execution. Existing
planner refusal for a changed-test nomination without selected members remains.
Source/base fences and positive native process-group quiescence protect setup
and collection. This uses the existing merge gate and collector/process owners.

That independent ordinary-membership proof covers the three repository pytest
contexts above. Configured standalone pytest projects retain the original
`python_project_checks` census and native UV owner. Their nominated cases are
collected and executed in a private environment prepared from that project's
committed lock and explicit development group. The existing collector runs
without the backend SDK in that environment; the backend membership owner
classifies native setup/call/teardown observations and preserves exact
repository-relative class and parameter identities in the same verification
plan. Backend pytest never imports these application tests as a fallback.

The trusted aggregate checks the project/configuration/lock/collector context,
native interpreter and process cleanup, source identity, and exact selected and
passed membership. It also independently collects the configured project's
ordinary test roots when project-test Python sources change. Only genuinely
collected changed cases gain this execution obligation; fixture filenames do
not create it. Skipped, xfailed, extra, missing or duplicated cases cannot
establish a complete project proof. Unsupported or unavailable contexts retain
`NATIVE_PROJECT_CONTEXT_REQUIRED`; there is no complete-suite execution fallback.

The configured frontend retains its existing positive Vitest
self-nomination obligation; source syntax alone does not prove native frontend
membership or complete owner coverage. Test-shaped template fixtures or another
project do not acquire an obligation from their spelling. A nomination requiring
an unavailable native project context stays `NATIVE_PROJECT_CONTEXT_REQUIRED` /
unverified through the existing planner, without a complete-suite fallback.

Only needed toolchains are materialized with native committed locks. Python-only
work does not install/build the frontend. Node/npm is prepared only for admitted
frontend obligations. Python verification consumes the committed `dev`, `quality`
and `build` groups, matching `make backend-install`; native wheel tests reuse
that prepared interpreter and build backend. Native uv/npm download caches are
distinct from PASS receipts; virtual environments, mutable databases and test outcomes are not
shared as source-independent proof. Selected Python tests retain the original
hosted native runtime view and its owned SDK-overlay cleanup through
`ci_native_runtime.sh`; static/docs checks do not mount it. CPU budgets and
process cleanup retain their existing native owners.

The hosted SDK launcher receives runner cancellation directly: relevant/focused
steps replace their entry shell with it, and complete Python-owner steps select
it as their native GitHub custom shell. It forwards INT/TERM to its owned Bash
job and waits for command settlement before releasing the SDK overlay. Complete
owner source/readback accounting remains inside that selected shell, with its
private evidence location prepared before launch.

Native pytest collection transports the `native_resources` capability of the
already selected tests. It changes host preparation only: it never adds, removes
or defers verification members. Hosted relevant verification prepares the
explicit `shared-user-manager` test worker only when that capability is admitted;
complete Python-owner campaigns select that host context explicitly.
The focused workflow offers the same optional native-resource selection.
Ordinary local commands keep their existing caller context and need no host
preparation for unrelated edits.

The qualification worker is allocated before test execution through native
systemd, with no private resource limit that would be abandoned by a sibling
test scope. Actual shared-ancestor controls, selected tools/interpreter, source
and unit identity are retained in bounded evidence. Any explicitly requested CPU
ceiling must already be proved on the shared ancestry or preparation refuses it.
The original caller's private limits stay unchanged; its refused context is not
claimed qualified by the new worker's result. The provider does not change
production admission or turn missing evidence into PASS. These external-state
native proofs carry `no_resume` and run fresh when selected.

When the admitted plan requires Python static checks, hosted PR verification may
restore native mypy analysis from `backend/.mypy_cache`. Cache keys bind the
runner OS/architecture, selected Python version, committed backend lock and
configuration, and effective candidate SHA; restoration from another source
requires the same toolchain/configuration prefix. Native mypy always runs on the
current checkout and owns incremental invalidation. A cache hit cannot establish
PASS or skip a check, and a miss runs the same checker without prior analysis.
This disposable cache is excluded from source identity and never enters the
trusted-base merge controller as evidence.

PR, merge-group and main-health concurrency are separate. Superseded PR work is
cancelled; main pushes execute the installed-source/CLI smoke with only the
locked backend runtime dependencies. The complete Python CI example runs as
a reusable workflow during full regression, with manual dispatch and an opt-in
push trigger under `codex/python-ci-proof/**`. Qualification branches
retain actual successful or failed job status and original Run receipts;
ordinary PR updates keep their affected verification portfolio. Package/build
smoke is admitted when
its actual distribution boundary changes; ordinary docs do not assemble a release.

Opening a PR, updating its head, reopening it, or changing its review readiness
queues a verification attempt. Its run title identifies the triggering event.
Before checkout or dependency setup, admission reads the current PR with read-only
permissions and compares its head and base with the event. Current drafts, closed
PRs, and superseded event sources stop at this step. A delayed event for the
current source of a ready PR runs merge verification even if its snapshot says
draft. The event's original checkout SHA, head, and base bind all executed proof.
Unusable PR metadata fails admission and leaves the required gate unsatisfied.
Use the explicit Focused behavior feedback workflow for hosted draft checks.

Title and description edits leave the candidate's check suite in place.
The gate validates the existing proof without rerunning tests.
The verification job exports the immutable artifact ID returned by its native
upload action. A gate-only retry consumes that producer output, including when
the successful verification ran in an earlier attempt of the same workflow run.
It does not reconstruct an artifact name from the retry's attempt or search for
replacement proof. Missing or ambiguous artifact references refuse before download;
the same digest and exact base/head/candidate validation still apply. A source or
base update requires its own normal candidate verification.

GitHub also reports a base-branch retarget as `edited`, so retargeting alone does
not start verification. After changing the target branch, update the head branch
or reopen the PR to obtain a fresh normal PR run before merging. A previous green
head check is not proof for the new base; this contributor step is not automatic
retarget enforcement. The fresh run retains the existing exact base/head/candidate
validation. Keep title/body edits outside this trigger: a skipped required job
can count as successful on GitHub, and an all-skipped replacement suite can leave
the required check missing. Neither outcome supplies fresh candidate proof.
The platform up-to-date setting below protects ordinary merges after main moves;
a retarget still requires the fresh PR event described here.

An **Expected — Waiting for status to be reported** check is missing reporting,
not a running test. Inspect the current head's normal PR run and its exact
`merge-gate` job before requesting more execution. A missing eligible run needs a
fresh PR event; a failed proof needs its actual failure fixed. A manual
`workflow_dispatch` replay is diagnostic and does not satisfy the required PR
check. A gate-only retry of an older run cannot assume a proof artifact exists
for the new run attempt; do not substitute a skipped or synthetic success.

### Effective protection and cutover

Install reviewed base controls and establish daily coverage first. Exercise the
fast route and its decisive negative scenarios against an exact candidate. Then
configure the existing main ruleset and any legacy protection to require
**merge-gate** from GitHub Actions, retain review/bypass restrictions and require
an up-to-date branch or verified merge queue. Prove that a failing candidate is
blocked. Remove obsolete required check names only after replacement enforcement
is established, without an unprotected interval. Do not retain duplicate complete
and selective gates indefinitely.

Workflow YAML alone does not enforce branch rules. An unavailable ruleset or
legacy-protection read means effective enforcement remains unverified. Keep the
replacement PR in draft until reviewed source, daily execution and the required
administrator cutover are ready. A green optional workflow is not merge protection.

The default branch's `.github/CODEOWNERS` assigns the workflow definitions and
the ownership file to repository maintainers. Enable required code-owner reviews
and stale-approval dismissal on `main` and restrict bypass to the intended
administrators. The required GitHub Actions context identifies the app that
reports the check. The code-owner rule protects changes to the workflow that
publishes it. Verify the hosted policy against a pull request that changes a
workflow before relying on this protection.

A bounded manual replay uses **Relevant verification → Run workflow** with an
immutable base SHA. Its final check is **replay-feedback**, because the caller
selects that base; it cannot publish the required **merge-gate** status or alter
default-branch settings.

For the repository's current personal-account ownership, use strict required
status checks in the existing [main ruleset](https://github.com/oh-goon/oh-goon/rules/25700231).
GitHub merge queues require an organization-owned repository; changing repository
ownership is not part of this cutover. The workflow already handles `merge_group`
if an eligible repository later selects that native GitHub feature.

An administrator applies the existing rule once in **Settings → Rules → Rulesets
→ main → Require status checks to pass before merging**, enabling **Require
branches to be up to date before merging**. Preserve `merge-gate` and its GitHub
Actions source, the existing branch targets, deletion/force-push protections and
bypass policy. Ordinary PRs continue to use the same selected proof and independent
aggregate. Keep the administrator operation separate from PR source verification:
merging YAML or documentation does not apply this setting.

After saving, read the actual rule back through GitHub and confirm
`strict_required_status_checks_policy: true` in the existing
`required_status_checks` rule. Observe a failing candidate and a previously green
branch that is behind main being blocked. Updating the branch must produce fresh
normal PR proof for its current base/head/candidate before merge. Retain the
native source and check identities with that observation; no synthetic success or
additional required check can replace the platform result.

The targeted gate aims for p95 ≤300 seconds and p50 ≤120 seconds,
including queue, setup, selection, execution and aggregation. Local warm focused
feedback aims for p50 ≤10 seconds and p95 ≤30 seconds. These are measured goals,
not permission to shorten timeouts or truncate membership. Timing is provisional
until representative ordinary observations exist; 30 samples are an initial
empirical cohort, not a prerequisite for safe functional cutover. Report cold/warm
setup, failures, cancellation and fallback separately using existing timestamps
and receipts.

### Observed PR latency, 27 December 2026 to 1 January 2027

The [#330 observation](https://github.com/oh-goon/oh-goon/issues/330)
uses 30 successful first-attempt Actions runs on 30 heads across 29 PRs.
The 28 selected plans took **442 seconds at p50 and 1,369 seconds at p95**
from workflow creation through gate completion. Both targets were missed.
Only three finished within 300 seconds. Two broader routes took 187 and
2,577 seconds and are excluded from the selected distribution.

| Selected path, 28 runs | p50 seconds | p95 seconds |
| --- | ---: | ---: |
| Creation to first job start | 7 | 15 |
| Gaps between dependent jobs | 20 | 32 |
| Admission setup | 12 | 24 |
| Candidate admission and selection step | 96 | 380 |
| Last-finishing parallel job setup | 27 | 40 |
| Execution step in that job | 155 | 574 |
| Admission and parallel job teardown | 10 | 13 |
| Proof aggregation job | 19 | 26 |
| Independent merge gate job | 84 | 473 |

Use the parallel job that finished last to avoid double counting.
Behavioral finished last 17 times and static 11 times. The intervals add
up within each run. Percentiles use nearest ranks and cannot be summed.
Dispatch and handoff gaps include scheduling overhead. They do not measure
runner contention directly.

The 28 behavioral jobs reported 21,229 fresh pytest passes, 23 jobs with
four effective workers and five with one. All reported a setup-uv cache
hit. A cold comparison remains unavailable. Two PRs overlapped native work
in the [failed scheduled run](https://github.com/oh-goon/oh-goon/actions/runs/52084759513).
The timestamps establish overlap only. Compare like scopes, cache states
and timeout recovery before tuning. Preserve the existing coverage and gates.

## Use Oh-Goon in another repository's CI

The [Python CI walkthrough](../examples/python-ci/README.md) supplies a small
Plan, two project-local Goons, GitHub Actions and GitLab CI configurations. It
uses the existing Orders application for native lint, tests and wheel building.
The hosted platform owns triggers and job scheduling; Oh-Goon's public CLI owns
locking, admission, waited execution and Run reporting. Source selection pins
the real application's Git commit, while native uv owns dependency freshness
and build behavior. No empty target repository or alternate runner is needed.

The original content-store collector retains the declared wheel and native
Ruff/JUnit reports needed for later diagnostics. Public artifact export verifies
their bytes before the platform uploads the promoted files and portable JSON
readbacks. Failed work retains its failed outcome and
skips later Steps. A rejected invocation with no submitted Run has no execution
receipt to collect. The CLI handles SIGINT/SIGTERM through its existing Run
cancellation service; platform force-kill and artifact-upload availability
remain separate qualification boundaries. The reference GitLab configuration
requires a Linux shell runner. See the walkthrough for exact local and hosted
proof and the remaining unqualified boundaries.

## Fast feedback and complete release verification

The development objective is shorter **verified issue-to-merge time**: select an
open issue, implement it, get useful feedback, create or update its PR, pass the
required checks, merge, close the satisfied issue, and proceed to the next
authorized issue. CI and local testing are part of that workflow. Test count and
coverage percentages are diagnostics; success means retaining meaningful defect
detection while reducing avoidable waiting and repeated work.

Use focused tests while editing and the admitted fast merge proof for a coherent
candidate. Scheduled full regression covers complete unrelated owners. Relevance
and cadence are separate: retain the smallest real applicable boundary proof
before merge and leave exhaustive variants for scheduled full regression unless
a specific critical obligation or defect reproducer requires them now. Neither touching an owner nor editing a slow case
automatically selects its full campaign.

Materialize only needed native toolchains and reuse valid dependency caches.
Keep mutable state isolated and native result/resource authority unchanged.
Record queue, selection, setup, execution, failure and aggregation through
existing GitHub timestamps and receipts. Report normal/scoped/fallback routes
and cold/warm conditions honestly; a timing goal cannot truncate admitted tests.

`make release-check` runs the complete portable suite, including `slow`, through
the same existing check owners. Backend unit/dependency-complete, backend
integration, cross-owner integration and tooling membership remain disjoint.
Privileged custody, live accounts and installed-model `certification` still need
explicit qualification and are never silently admitted by a release command.

Local `make build-release` performs this complete check before artifact assembly.
The [complete release workflow](../.github/workflows/release-validation.yml) also
runs the same canonical owners on schedule and on explicit manual dispatch. Its
`release` mode qualifies the selected immutable candidate before publication;
the former published-release trigger is removed. Portable success does not
replace the separately required APP/native/browser/host qualification or the
release owner's final source/artifact promotion checks. An older scheduled SHA
cannot qualify a newer release. Existing exact-candidate evidence may be reused
only when the release owner already admits that reuse.
Both hosted scopes report through the independent trusted-base `merge-gate`.
Package smoke runs only for an admitted distribution-boundary change; routine
updates do not assemble release artifacts or claim APP certification.

## Scheduled full regression

**Scheduled and release verification** runs at **02:23 UTC on Tuesday, Friday
and Sunday** (03:23 Swedish winter time, 04:23 summer time). Each slot runs
against the selected `main` commit, including consecutive slots on the same
SHA. PR updates and pushes to `main` use the relevant verification workflow.
GitHub's scheduler is best effort. Use Actions run evidence to confirm execution.

The campaign freezes one main commit before work. Every owner checks out that
same SHA. `make release-check-plan` projects the existing Make owner's complete
portfolio, and the workflow consumes it with `fail-fast: false` and at most one
owner runner. Local `make release-check` invokes the same owners with native
Make `-k`, so a failed quality or integration owner does not suppress independent
owners. There is no change filter, fast/daily marker exclusion, or reusable test
PASS in this campaign. The marker is `not certification`: both `slow` exhaustive
variants and expensive ordinary `daily` journeys remain included. Dependency
downloads may use native uv/npm caches; environments and project code are
materialized for the current checkout. The cross-owner integration job prepares
the locked frontend tools used by its native TypeScript contract tests. Only
owners that need Node prepare the pinned version, and only owners that install
the frontend tools request the npm download cache. Generated freshness uses
the Python renderers. Release lock validation uses Node and npm for the lock
dry run without materializing frontend dependencies.

Backend integration groups two native tests per 180-second batch. The
[December 25](https://github.com/oh-goon/oh-goon/actions/runs/51760809712)
and [December 27](https://github.com/oh-goon/oh-goon/actions/runs/52084759513)
campaigns repeatedly exhausted that deadline in groups of eight. Each
budgeted Iris lifecycle case now gets its own batch under the same deadline.
The disposable Iris fixture imports one thread per numerical library
through the Goon's Step environment. Setting the variables on the parent
CLI alone leaves those pools unconstrained inside the isolated Step.
Selected PR checks also isolate the training and bounded repair suites'
individual cases from the ordinary 64-member batches.
The live observer reads the recorded resource envelope before the unit exits
and checks it against fresh CLI readback after settlement. The six-phase
review fixtures allow 120 seconds for the campaign because real worker
startup and execution exceeded 45 seconds. The deliberate Step timeout,
product deadlines and selected membership are unchanged.

The exact native-collected
`test_one_hundred_real_run_storage_retention` member runs alone with a 900-second
deadline: the unchanged 100-worker journey measured 529 seconds and includes Iris,
cancellation, live-lease pruning, retained history, exports and CLI readback.
The ordinary and goal variants of native regression recovery each start
ten or eleven protected workers. Two hosted runs exhausted 165 seconds
before the final verification could settle. Both selected and full integration
checks give each of these fixtures 240 seconds for the campaign and a
270-second outer deadline including setup, readback and cleanup. Each Step
still has 20 seconds. These test budgets do not change runtime defaults.
Cross-owner integration isolates the native Iris `two-real-clock-occurrences`
case with a 240-second outer deadline. The case retains its own 176-second
completion deadline, including cleanup. In the November 24 run it passed in
162 seconds after repeated timeout refinement of its shared batch.
The existing batch owner's repeatable `--member-timeout NATIVE_SELECTOR=SECONDS`
option names unique native-collected tests. Native pytest alone owns selection:
an excluded test's deadline stays inactive and adds no work or suite-budget demand.
Active deadlines preserve flat order and bind to resume and execution identity.
The configuration adds no members or skips;
all other batches retain their original deadline and timeout refinement.
Complete tooling uses the same qualified native case collection with 64-case
batches, retaining all `scripts/tests` members, its two workers and 1800-second
suite budget; a large test file does not become an indivisible timeout unit.

The explicit native test worker streams complete stdout/stderr through the
original command owner while retaining only a bounded 64 KiB diagnostic tail
per stream. Output volume does not terminate an otherwise valid owner or
replace its native exit status and required result receipt.

The complete `check-backend-quality` owner also restores and publishes native
mypy analysis under the same partition, using the campaign's frozen SHA. The
scheduled run on the default branch supplies reusable analysis for later PRs;
GitHub's merge-ref cache scope limits a PR's own uploads to its reruns. Daily and
release quality checks still invoke the complete native checker on the frozen
source, and every other campaign owner retains its original execution.

The portable environment is explicitly **Ubuntu 26.04, Python 3.12, Node
24.19.0 and uv 0.12.5**. The complete backend and integration jobs request two
workers. A CPU quota applies only when explicitly selected or inherited.
This campaign does not claim other OS/Python variants, installed models, privileged custody or
browser/APP qualification. The latter remain separately selected obligations.
The Orders project's native pytest configuration deselects its optional
`airflow` comparison: the separate Airflow dependency group is not selected by
the portable application-test owner. Ordinary project directories are
discovered without enumerating individual filenames.
The full owner set covers backend unit/dependency-complete tests, backend and
cross-owner integrations, repository tooling, shipped Python projects,
frontend checks, architecture, generated freshness and lock validation. Native
discovery adds new portable tests automatically; no duplicate test-file list is
maintained in the workflow.

Each owner retains bounded native results outside the source checkout. The final
join requires the exact SHA, UTC slot, Actions run/attempt and complete owner
partition. Missing, cancelled, timed-out, unexpectedly skipped/xfail or foreign
evidence cannot become a qualifying green. A failing native test campaign can
have complete coverage; setup failure or an unfinished owner is `INCOMPLETE`.
Native `-ra` output retains non-PASS reasons. The batch owner's original member
and discovery receipts remain the result authority.

One daily concurrency domain never cancels an active campaign. Manual catch-up
uses the same UTC slot and the first attempt's frozen source. Receipts from the
previous daily cadence retain their original slots. When a slot
already has an attempt, use **Re-run all jobs** on that Actions run rather than
creating a new campaign to overwrite a red result. The final join requires every
owner's fresh evidence from the same run attempt. **Re-run failed jobs** or
retrying only the final join leaves earlier successful owners' evidence in the
previous attempt and cannot produce a complete qualifying result. Release
qualification has a separate concurrency domain. A queued daily run can still be
delayed by account capacity; separate groups do not reserve runners. The initial
one-owner ceiling limits contention. PR latency during a real overlap remains a
live qualification obligation, not a claim made by this configuration.

Run a missed slot through Actions → **Scheduled and release verification** →
**Run workflow**, mode `daily`, with its explicit UTC `YYYY-MM-DD` slot. Leave
`ref` blank to freeze current main when there was no prior attempt. A blank
`slot` selects the most recent scheduled slot. When catch-up selects an older
`ref`, the workflow commit owns slot admission and recognizes earlier attempts.
The selected source owns the complete Make plan, full regression and result
aggregation. For release
qualification, select mode `release` and an exact commit SHA; no publication
occurs. The command-line equivalent is:

```sh
gh workflow run release-validation.yml -f mode=daily -f slot=2026-10-30
gh run rerun RUN_ID
uv run --offline --frozen --no-sync --project backend oh-goon-daily-regression health --repository oh-goon/oh-goon
```

The health command reads existing Actions run metadata and bounded result
artifacts. It reports the expected scheduled slot, latest attempt, latest complete
result and last green separately. A fresh completed red is **fresh and failing**;
an in-progress or incomplete attempt does not refresh completion. A missed expected
slot is visible immediately. A complete receipt stays fresh through the planned
gap and for 12 hours after the next scheduled slot. After that grace period,
health marks coverage stale if no complete receipt covers the expected slot.
Missing/expired artifacts remain unknown. No second scheduler, monitoring database or fallback cron is introduced.

The repository maintainer **@Hugloss** owns the scheduled Actions notification and
next-working-day triage, including checking the expected slot from outside the
workflow. A workflow cannot detect its own failure to start. Preserve the failed
SHA and smallest reproducer; classify product, test, infrastructure or missing
capability failures. Confirmed product defects hold relevant releases and add
their reproducer to affected future changes. An unrelated failure does not make
every PR wait for full regression. If a campaign exceeds its slot, preserve the
active attempt, report overdue coverage and repair runtime/capacity; repeatedly
cancelling it would prevent full completion. Owner jobs have a finite two-hour
limit, and every uncompleted owner remains explicit in the final report.

## Why this exists

CI/CD failures are expensive when the real dependency is implicit: a graph keyword changes inheritance, a YAML indentation error changes structure, a secret appears only on one runner, or a step silently relies on files/cache/environment left behind by another step.

oh-goon moves those failures to deterministic boundaries before physical execution whenever they can be proven there.

```text
authoring source
    -> typed resolution
    -> repository baseline admission
    -> executor/isolation/resource admission
    -> RUN_ADMITTED + ExecutionTicket + frozen facts
    -> RunExecutionSupervisor
    -> FleetRunExecution / ExecutionSession / target scheduler
    -> ordered Step attempts under the selected execution contract
    -> evidence-bound result
```

The [supervisor contract](development/EXECUTION_SUPERVISOR.md) places one fresh,
atomically claimed Run worker between the supervisor and `FleetRunExecution`.
It retains the same admission path; broader failure/drain qualification remains explicit.

The key rule is not “run an Enforcer job first.” The rule is stronger:

> **Validation and capability checks that can invalidate the run are admission conditions, not pipeline steps.**

This rule applies to every execution purpose, not only strict CI/CD. Effect-free repository facts that decide whether a resolved Plan is runnable—working directories, declared paths, imported environment requirements, import applicability, required local configuration, source-layout validity at a self-certification boundary, and comparable prerequisites—must close before `RUN_ADMITTED`. Strict CI/CD then adds stronger repository-topology, typed requirement, executor/isolation, resource, and placement admission. Runtime preparation may revalidate already-admitted facts immediately before effect-start to detect drift; revalidation must never be the first place an invalid run is discovered.

This is one source of truth, not two purpose-selected validators. `FleetAdmissionPlanner` owns the base repository+Plan admissibility decision for every Fleet Plan. Strict CI/CD extends that decision with additional strict proofs; verification, inspection, maintenance, and migration do not get an admit-first path.
The base decision emits one compact repository/Plan admission receipt per selected repository, including the exact filesystem subject instance in its semantic identity and binds it into `RUN_ADMITTED`. Runtime preparation compares current repository-resolvable semantics to that exact receipt; disagreement is staleness, not permission for a second validator to choose a different answer. Retained cross-run cache references are intentionally strict-CI/CD-only because their immutable bytes are frozen/verified by strict prepared-run authority; non-CI/CD Plans reject retained cache sources during resolved-Plan validation.

Trusted-local verification can retain explicitly declared artifact files from a
captured package/application's owned attempt workspace. The existing Run,
collector and content-store owners preserve repository scope, settled-process
collection and byte identity; this capability issues no strict executor or
isolation receipts. Ordinary direct target-workspace artifact publication,
retained cache inputs and automatic retries keep their stronger requirements.
The default Iris Plan uses this verification route; selecting `purpose: cicd`
still requires strict admission. See [artifact retention and export](development/TEMPLATE_ARTIFACT_RETENTION.md).

A failed admission creates no partially running Fleet and no durable Run/attempt that later discovers it was never valid to start. This boundary does not pre-execute the workload: test failures, verification findings, command failures, and other outcomes produced by a validly admitted operation remain execution evidence rather than being promoted into shadow admission rules.

## Principle: no magic

> **If the user did not declare it, oh-goon does not invent it. If executable intent is ambiguous, admission fails instead of guessing.**

This applies to purpose, target scope, failure/retry control flow, dataflow, step kind, runtime acquisition, host authority, process deadlines, repository interpretation, migration, and requested runtime guarantees. oh-goon does not silently expand an omitted repository list to the fleet, inject policy from a top-level `defaults:` block, reinterpret a generic command because it starts with `git`, acquire unused extension-catalog entries, discover Docker or executor authority from host conventions, invent or truncate a process timeout, serialize a source pipeline that was concurrent, pick `origin` because it looks conventional, or keep a failed workflow admission alive for an invisible retry.

Conservative baselines are allowed only when they **reduce authority**, remain stable, are documented, and are visible in resolved-plan diagnostics. Examples are one attempt unless retry is declared, stop-on-failure for a normal step, no egress, an empty/private cache input, and serial repository execution inside an explicitly declared execution purpose. They never widen authority or replace an ambiguous user choice.

### Trainer replay is admitted data, not runtime intuition

Automatic step replay is one of the easiest places for a CI/CD engine to become surprising. oh-goon
therefore treats retry as immutable plan intent. A retry-enabled step declares the completed exit
codes that are known transient, a human-readable reason that explains why replay is safe, and every
delay between the bounded attempts. The runtime does not infer exponential backoff, add jitter, parse
logs, classify exceptions, or silently extend the schedule.

Generic outer replay is accepted only when the step has **no network egress** and executes in a fresh
attempt-private boundary. Networked generic commands are rejected because a completed failure can
have an unknowable external side effect. Cancellation, ambiguous process loss, and unknown external
effects are never Trainer-retried. Each retry decision is canonical attempt evidence, and an extra
attempt is invalid unless the immediately preceding attempt contains the matching `SCHEDULED` fact.

## Local Enforcer command

`make strict-executor-setup` prepares native systemd delegation only. It does not
enroll Runs or establish independent kernel custody. The local cgroup effect
owner currently refuses all custody-dependent effects because it has no
provisioned independent parent owner; a successful delegation setup cannot
override that refusal. Strict Plans require their original deployment authority
and remain unexecuted when that authority cannot be established.

Developers inspect a Team through the **same repository-root `goon.yml`** that will execute:

```bash
uv run --locked --project backend oh-goon enforcer run /path/to/team
uv run --locked --project backend oh-goon team validate /path/to/team
```

Both are **read-only views over the canonical resolved plan and admission policy**. They are not second validators and they are not runtime stages. No local command hard-codes a Python admission profile or guesses requirements from files in the repository. If the Team requires `pyproject.toml`, `.python-version`, `uv.lock`, `Dockerfile`, Ruff/ty, etc., those facts originate in `goon.yml` and its resolved plan contract.

Machine-readable preview output is available with:

```bash
uv run --locked --project backend oh-goon enforcer run /path/to/team --json
```

Normal CLI setup selects one versioned `run.yml` and exact registered repository path:

```bash
oh-goon init --template python/quality --repository /absolute/path/to/project --no-input
oh-goon run ./workflow --no-input
```

The compiler and typed binder retain source/contract authority. `plan check`
and `plan diff` remain source-authoring diagnostics. Execution verifies the
selected identity and performs fresh admission; an earlier inspection is not
a lease or certificate. Shared Plan and Schedule UI/service APIs retain their
own explicit reviewed target and source identities. The config cannot select
an implicit fleet, define scheduler Steps, or grant stored permission.

Strict CI/CD backend authority is also explicit. `FleetExecutorPool` selects and reserves one exact executor/backend before `RUN_ADMITTED`; the admitted backend/configuration evidence is then consumed by `FleetPlanRunExecutor.prepare_strict_run()` and revalidated before launch. Strict preparation never performs a second backend search, while trusted-local plans use `prepare_direct_run()` within the same FleetRun lifecycle and cannot consume strict isolation evidence. These are Step preparation contracts, not competing Run execution routes or worker compatibility modes. Missing admitted evidence, changed configuration, or unavailable exact placement fails closed instead of selecting a currently suitable fallback.
The durable admission shape is equally explicit: `RUN_ADMITTED.execution` is either `kind: direct` or `kind: strict`. The strict variant contains one `placement` fact whose backend evidence and executor-capacity reservation were selected together before admission, plus optional placement-loss re-admission lineage. Execution revalidates and later releases that same placement; backend/capacity are never carried as sibling authority fields or paired again downstream.

Goon source scope is independent of repository target scope. The browser has two normal modes:

- **Team Goon:** resolve the exact selected Team's root `goon.yml` bytes; execution scope is exactly that one Team.
- **Shared Plan:** resolve one explicitly selected oh-goon-owned `plan.yml` once; execution scope is the explicit repository set. Target repositories' own `goon.yml` files are not read, validated, merged, inherited, replaced, modified, or used as fallback for that run. Plans select/order Goons; executable behavior remains Goon-owned.

The CLI also selects exact catalog, contained file or pinned Git Plans through
[run configuration](development/TEMPLATE_INPUT_INSPECTION.md). A `git-plan`
names one authoring root and exact Plan; native Git acquisition and `goon.lock`
preserve its commit and contained local imports. Package-owned Python Goons
carry complete captured projects independently of their target repositories;
native uv installs the selected base/group dependencies in owned environments
and relative outputs use writable attempt state. See the [Python project contract](architecture/ADR_PYTHON_GOON_PROJECTS.md).

All source modes converge only *after* source resolution on the same Fleet Plan, FleetRun, executor, Journal, and Enforcer boundaries. Source provenance remains one fact and repository execution scope remains another; a shared source is never copied into per-repository source facts.

Effectful direct maintenance is explicit too: `oh-goon operation <action> <repository>` requires the repository argument; only read-only inspection commands may use a convenience current-directory default.

Normal `run:` Steps do not author `timeout_seconds`; the backend owns their command deadline. Typed capabilities may expose an explicit deadline only when that deadline is part of the capability boundary. GitLab migration preserves this rule: a normal command source timeout is representable only when it matches Oh Goon's backend command default, while typed source operations must map to their typed deadline semantics. Unsupported timeout semantics block migration instead of being silently dropped or clamped.

Strict pipelines do not receive arbitrary host-filesystem authority. `read_only_host_paths`, host `docker_socket`, and host `docker_config` are not Fleet Plan capabilities. A host Docker daemon can mount any host path the daemon can see, so exposing its socket would make a categorical repository-isolation guarantee false even if the process sandbox itself were correct. Executable requirements are derived from the resolved steps themselves; pipeline authors do not declare a second tool manifest. The [executor inventory](../backend/src/oh_goon/runtime/_executor_configuration.py) gives the local strict backend an exact `runtime_inspector`, non-root `trusted_host_roots`, and ordered `tool_search_paths`. Queue order, drain/trust state, admitted capacity, and Fleet admission ownership are private SQLite coordination; queue tickets are owned by the exact runtime session + PID + process-start identity and cannot be adopted by another live session in the same process. Executor inventory has no runtime state-directory/lock-path fields and executor admission uses no filesystem sidecars. Before effects, Enforcer proves every required executable exists in that admitted environment; local strict execution freezes those exact observed bytes into the run toolchain. Caller `PATH` is never inherited as authority. For image-backed executors, the pinned execution image is the natural owner of installed tool versions. Bubblewrap/cgroup/restricted-egress controls remain exact inventory facts, never ambient environment discoveries. An explicitly named secret indirection such as OpenSandbox `api_key_env` remains valid because inventory names the secret dependency without serializing its value. OpenSandbox remote executors also name an absolute `cli_executable` and `runtime_attestation_file`; executable bytes and attestation bytes are part of backend configuration identity. The attestation binds the endpoint, protocol, Kata/Firecracker runtime class, and exact server-configuration SHA. A bare runtime string does not establish isolation authority, and runc/gVisor are not admitted by the deny-all remote backend.

## Repository path isolation is a trust boundary

A path being absolute or lexically below a repository is **not** enough to prove ownership. Strict CI/CD therefore uses central path types/layouts from `core.path_authority` rather than ad-hoc joins and containment checks. Repository-relative authoring has one canonical POSIX grammar; runtime workspace/output/cache paths are bound to one repository root; durable run/content paths use collision-resistant storage components; and host-to-sandbox translation uses a fixed Fleet namespace (`/workspace`, `/toolchain/bin`, `/managed/...`, private HOME/tmp/cache/config). Host source topology is not leaked into sandbox mount destinations.

Before `RUN_ADMITTED`, every selected repository is checked as a set: roots must be disjoint and non-aliasing. Each strict repository tree must have no escaping symlink, nested mount point, nested Git repository/submodule, cross-filesystem entry, special filesystem entry, or multiply-linked regular file. The proof is repeated immediately before the repository snapshot. Snapshot file access uses no-follow opens so a file path cannot silently become a followed symlink while Fleet freezes bytes. Invalid topology fails admission/execution preparation; Fleet does not repair, flatten, or guess ownership.

Cross-run retained data is repository-owned authority, not a global hash lookup. Physical bytes may deduplicate by SHA-256, but a SHA/object ID is evidence only. Consumption requires an opaque `ref-...` record owned by the current `repository_id`; references and leases are stored under repository-scoped paths. Knowing another repository's object hash or reference ID does not grant access. A repository receives a reusable reference only by publishing the bytes under its own ownership.

OpenSandbox `api_key_env` follows the same [control-plane exclusions](../backend/src/oh_goon/core/control_plane_environment.py)
as Step imports and model provider credentials. Use a dedicated key variable.

Strict preparation uses deployment-selected executables and confines local
extension sources to the declared catalog root. [Trusted uv preparation](../backend/src/oh_goon/integrations/fleet_plan_managed_runtime.py)
can run project builds on the host. It owns the cache and environment paths
while preserving the [caller's native configuration](../backend/src/oh_goon/engine/native_uv_environment.py),
including home, search path, index and proxy settings. Untrusted project
installation and builds must wait for the isolated attempt. Managed runtime
paths are remapped to Fleet-owned sandbox paths such as `/managed/000`.
Managed content, Run and preparation directories are owner-only on the host.

This guarantee is scoped to oh-goon's strict CI/CD authority model. The operator/root account, host kernel, and configured isolation backend remain trust roots; a malicious privileged operator can defeat any user-space path policy. For repositories that are themselves hostile rather than maintained/trusted, use a backend with the stronger requested threat model instead of relying on the local shared-kernel Bubblewrap profile.

The detailed path threat model, post-process ordering, remote-archive acceptance rules, and repository-scoped retained-content capability are documented in [`development/PATH_ISOLATION_HARDENING.md`](development/PATH_ISOLATION_HARDENING.md).

## Local League and repository CI entrypoint

The developer saves local **League folders**. oh-goon derives **Teams** by scanning Git repository roots beneath those folders; the Team list is not persisted as a second catalog. The one canonical repo-owned CI/CD entrypoint is exactly `<git-root>/goon.yml`, analogous to `.gitlab-ci.yml`. There is no recursive search, `goon.yaml` fallback, nested override, or pyproject-based inference.

League scanning is read-only. It may safely fingerprint stable root `goon.yml` bytes, but it does not resolve the pipeline, acquire runtimes, import secrets, or execute anything. Explicit `team validate` resolves that exact file through the canonical Fleet Plan resolver without execution.

Oh-Goon also supports a saved **Shared Plan `plan.yml`** stored in local configuration and applied to an explicit set of current repositories. This is a mutually exclusive Plan source, not an override layer: when a Shared Plan is selected, repository `goon.yml` files are omitted from that run and are not read by execution target selection, resolved, validated, merged, inherited, executed, or used as fallback. Repositories do not need a repository-owned `goon.yml` to participate in a Shared Run. Both sources converge on the same `FleetPlanService -> FleetRun` execution path.

## Repository target and capability requirements

Repository identity belongs to the CI/CD execution target, not to Goon authoring. Selecting a repository execution target means Oh Goon verifies managed Git-root topology and source isolation before admission. The frozen execution snapshot intentionally excludes Git metadata and revalidates only repository-source facts that are meaningful against those immutable bytes. A Goon does not repeat `git_repository` or `.git` layout checks.

`requirements:` is reserved for capability-specific repository facts that are not already known by the execution boundary. For example, a typed observer may require a real project file, while `uv:` automatically owns the locked UV-project contract and validates `pyproject.toml`, `uv.lock`, and the selected dependency group without copying package lists into YAML.

```yaml
requirements:
- kind: file_exists
  path: schema.json
steps:
- run: uv run validate-schema schema.json
```

Requirements remain owned by the Goon that declares them. A missing imported-Goon requirement makes that import `NOT_APPLICABLE` and skips only its owned Steps; it is not promoted into a global Plan admission failure. Composite Goons may have no own requirements while child Goons own capability-specific prerequisites. A repository-root Atomic Goon's requirements remain hard admission requirements; Plans do not author requirements. Repository-path requirements may name only canonical source paths that survive sanitization; generated/operational paths such as `.git`, `.venv`, `node_modules`, caches, and generated output are invalid requirement targets. Resolution preserves provenance; there is no hidden promoted requirement or shadow dependency model.

For canonical shipped-template resolution versus execution-time input transport, see
[template input resolution and transport](development/TEMPLATE_INPUT_RESOLUTION_TRANSPORT.md).
The Plan forwards Goon-owned input contracts; Step outputs are producer evidence, not
additional resolution sources or Plan-authored schema.

Common input validation should use the small domain types (`hostname`, `repository_path`, `git_revision`, `digest`, `choice`) instead of copied regexes. `pattern:` remains an advanced string escape hatch.

## Normal trust and resources are resolved machine policy

Omitted `execution:` resolves to local `verification`. Ordinary trusted repository checks and
agentic loops run through the normal Fleet/Step lifecycle without independent signer custody,
fs-verity, privileged enrollment or an installed local model. Provider configuration selects
the actual endpoint and model. The CLI waits for completion by default.

Strict execution is an explicit choice for untrusted code or additional guarantees:

```yaml
execution:
  purpose: cicd
  trust_repository_code: false
```

Use the original strict/deployment owner with its configured executor authority.
Normal run selection cannot manufacture deployment custody or bypass strict admission.
For additional isolation around trusted code, omit `trust_repository_code` or set it to `true`.
A strict Plan cannot run through the ordinary local profile. Missing strict prerequisites fail
before workload; the command never falls back to host execution. Deployment integrations select strict admission when they supply their original
provisioner; their owner retains asynchronous execution semantics.

These are admission requirements. At the current
[strict effect boundary](development/EXECUTION_SUPERVISOR.md#frozen-work-and-remaining-qualification),
the local Bubblewrap path lacks independent kernel custody and the
authenticated worker refuses a remote substitute. A matching backend alone
cannot establish a working strict deployment. See the
[threat model](development/FORMAL_VERIFICATION_HANDOFF.md#wp01-threat-model-and-scope)
for the scope of each guarantee.

Within strict CI/CD, repository code is trusted by default and CPU, memory, and PID caps are unspecified.
With explicit `trust_repository_code: false`, native uv dependency installation
and build backends execute through the original strict isolated Step owner,
including package-owned `runtime: python` and target-project uv workloads.
Host preparation selects the exact uv/system Python authority without executing
project code. Package source remains read-only, while each attempt uses a verified
private build copy and non-editable environment in its writable cache. Preparation
uses the same selected environment, network and resource authority as the Step.
Untrusted attempts start with an empty owned cache; host caches and ambient
credentials are not transported. The current remote untrusted provider remains
VM-only with deny-all networking. Such workloads need dependencies contained in
the captured project or supplied by native uv, including its bundled backend
where applicable. Missing isolation prerequisites refuse before a build; missing
dependencies produce a native uv failure. There is no host-build fallback.
Ordinary trusted execution keeps its existing preparation behavior. Successful
installation alone does not establish APP qualification.
There are no hidden static CPU/RAM/PID defaults. Omitted caps inherit the capacity available from the
selected executor for that admitted run, and the exact reserved capacity is bound into admission and
Enforcer evidence. A later run may legitimately observe different available capacity.

Portable/user-authored Plans may impose a hard cap when the operation genuinely requires one:

```yaml
execution:
  purpose: cicd
  resources:
    memory_mib: 4096
```

Omitted resource fields continue to inherit admitted executor capacity. A concrete numeric field is a
hard author cap and therefore requires matching executor/isolation capability before `RUN_ADMITTED`.
Canonical shipped Plan templates intentionally do not author fixed resource caps.

Enforcer records the resolved strict trust choice and the backend must prove the requested guarantee before execution.

## Network is explicit without low-level boilerplate

Steps declare no egress by default. Direct trusted host commands retain
the caller's network access. Rely on network denial only where the selected
[execution backend enforces it](development/TEMPLATE_NETWORK_AUTHORITY.md#the-boundary).
The step-level shorthand requests unrestricted host networking.

```yaml
- id: audit
  run: uv audit
  network: true
```

`network: true` compiles to canonical typed egress intent; it is not inferred from argv and it never means "whatever networking happens to work." Destination-specific hostname/CIDR policy remains available through the advanced `capabilities.egress` form. A step cannot specify both forms. See [`development/GOON_AUTHORING.md`](development/GOON_AUTHORING.md) for an inline restricted-egress example.

## Hacker Hockey vocabulary maps onto the real model

The product theme uses a hockey team to make the safety model memorable, but it does not restore a stage scheduler. **The Enforcer**, **Equipment Manager**, **Warm-Up**, **Red Team**, **Trainer**, **Coach**, **Linesman**, **Penalty Box**, **Goalie**, **Zamboni**, and **Mascot** are presentation vocabulary over canonical admission/execution/evidence facts. **The Scout** is the separate optional cross-run workload/resource observability feature and remains outside execution control. The complete copy and UI contract lives in [`HACKER_HOCKEY_THEME.md`](HACKER_HOCKEY_THEME.md).

The rule is simple: **humor may rename an explanation, never a guarantee.** If a persona status cannot be derived from canonical evidence, the UI must not invent it. Repositories/Runs Rink Board fields are projections of same-run canonical facts. Game Tape step evidence projects timing/attempt/tool chronology, while the backend-derived Game Sheet trust receipt projects the original owners' admission, runtime/tool authority, explicit cache lineage, boundary policy, release/readiness, teardown, and artifact/output digest evidence. Neither projection acquires those authorities. React renders the generated receipt and does not reclassify those facts. The projection is allowlisted: it does not dump secrets, resolved values, argv, stdout/stderr payloads, or resolved network addresses. Strict Fleet Plan results carry canonical per-step teardown evidence for attempt-private roots. Zamboni renders exactly that receipt: cleanup failure is a known failed run fact and later steps stop. Release-capable attempts separately carry typed release-boundary evidence: immutable OCI publication identity or the exact Kubernetes image-state transition/observation. Goalie derives its ledger only from those facts, never by parsing workspace JSON. A run can therefore fail while still truthfully reporting a release that already crossed the boundary. The receipt does not claim retained-content deletion, external-system cleanup, signing, scanning, rollout readiness, or rollback.

### “The Enforcer” became admission

Repository/configuration validity belongs before `RUN_ADMITTED`. Every Fleet Plan purpose consumes the same repository-resolvable admission owner; verification is not allowed to defer the first answer to runtime preparation merely because it does not use strict placement. The CLI command above exposes that rule locally, but execution does not schedule a special Enforcer job.

For a strict CI/CD run, oh-goon validates **every selected repository** before admission. One invalid repository rejects the whole requested target set; valid repositories do not start early.

The exact frozen repository snapshot is validated again before strict run resources are captured, so a live-worktree change cannot invalidate the proof silently between admission and effect-start.

### “Warm-Up” became explicit preparation and typed cache dataflow

There is no magical cache stage and no automatic cache inheritance.

The existing runtime-preparation service owns acquisition of pinned built-in/extension runtimes. During a strict run, host tools, runtime roots, read-only inputs, managed runtimes, and imported host values are frozen before effects.

For the local Bubblewrap backend, that frozen runtime root also owns the mount scaffold for every later bind destination. Attempt-private `/etc/{passwd,group,nsswitch.conf,hosts}`, frozen `/toolchain/bin/<tool>` files, and `/managed/<index>` directories therefore have deterministic pre-created mountpoints before the runtime root is mounted read-only at `/`. Bubblewrap never gains permission to create paths inside the immutable runtime root during process launch; a missing mountpoint is a runtime-root construction defect and fails certification rather than being repaired by weakening the read-only root.

Python runtime closure includes the native dependencies of stdlib extension modules, not only the interpreter executable. Fleet selects the system Python and stdlib/platstdlib directories first, then inspects the `*.so` modules already inside those directories with the same trusted runtime inspector and freezes only the shared libraries and exact ABI aliases they require. A later import such as `_ssl` therefore cannot reach live host `/lib`/`/usr/lib`; if its native closure cannot be frozen exactly, preparation fails before execution.

Step cache state crosses a boundary only through a declared cache edge. Cross-run reuse uses an opaque repository-owned `ref-...` that points to immutable content; the content SHA is evidence, not authorization. There is no mutable `latest`, branch cache, ambient shared cache key, or global hash-as-capability lookup.

The shipped Python templates declare only the locked UV environment they need. Interpreter preparation and UV cache reuse are backend execution plumbing derived from the repository lock/runtime/group; authors do not create cache-prime Goons, fallback keys, warm-up Steps, or manual lock-check Steps.

### OCI image build, publication, and promotion are three different authorities

### Kubernetes image commit is not generic apply or rollout readiness

`kubernetes_set_image` is the only shipped Kubernetes mutation boundary. It targets one declared HTTPS API server, namespace, `apps/v1` Deployment, and container; the desired image must resolve to one immutable OCI digest reference. Fleet does not read kubeconfig/current context, invoke credential plugins, inherit proxy/TLS variables, run Helm, or perform generic `kubectl apply`. Host-backed bearer-token and CA values are named by the plan, validated during host-resource capture before admission, then materialized only in attempt-private curl configuration. That private root is removed synchronously and the deletion is verified; if cleanup cannot prove the root is gone, the typed step fails explicitly while any already-established remote release/readiness fact remains canonical evidence.

The executor first observes the exact Deployment, then submits an RFC 6902 JSON Patch containing `test` operations for the observed `metadata.resourceVersion`, container name, and current image before replacing the image. An API conflict/rejection is a known failed attempt. Loss of an authoritative result after the PATCH is an external-effect-unknown outcome and is not automatically replayed. Success means the Deployment spec update was committed and evidenced; it does **not** mean Pods became Ready. Rollout observation belongs to a separate typed boundary.


Strict Fleet never treats a Docker-style command line as implicit image authority. `oci_build` owns
repository Containerfile policy, base-registry egress, frozen Buildah execution, `RUN` network denial,
and local OCI archive evidence. It cannot authenticate to or publish into a destination registry.

`oci_publish` consumes exactly one explicitly published earlier workspace. Its target registry and
repository are resolved plan data; its credential fields name `from: host` sources whose values are
captured before effects but never become ordinary step imports. Attempt execution writes those secret
bytes only to private auth state. Publication is digest-only: the archive manifest is validated before
network access, Skopeo is run with TLS verification, digest preservation, zero automatic retries,
explicit single-copy concurrency, Fleet-owned temp/config paths, and a private registry config that
disables ambient mirror/drop-in rewriting,
and success publishes `OCI_DIGEST` plus the full digest-qualified `OCI_REFERENCE`.

A mutable tag such as `latest`, `beta`, or a semantic version is neither build nor publication. Tag
movement changes a registry name-to-digest mapping and therefore needs its own future promotion
contract with explicit overwrite/concurrency semantics. No current step silently creates or moves one.

### “Minimum Quality Bar” is explicit Goon intent

There is no hidden Python quality manifest. A Team that wants Ruff, ty, tests, pre-commit, lock checks, or other minimum-quality gates writes those requirements and steps in its repository `goon.yml`; a Shared Run instead selects a `plan.yml` that orders reusable Goons. In both cases the executable quality behavior remains explicit in Goon source.

### “The Linesman” became compiled capability boundaries

There is no continuously polling Linesman owner watching the pipeline from the side.

Instead, each resolved step carries explicit authority: environment imports, workspace lineage, cache lineage, logical host tools, egress, isolation threat model, and resource guarantees. Repository filesystem authority is supplied only through the central repository/run/sandbox path model; arbitrary host paths and host Docker-daemon authority are absent. Invalid combinations are rejected before execution where possible; the selected process backend then enforces the admitted boundary for the attempt.

This avoids a second runtime state machine whose observations could disagree with the actual execution owner.

## Plan/Goon composition rules

Plans select and order Goons. Plans never contain executable Steps. Atomic Goons own Steps; Composite Goons own ordered `goons:` imports. A Goon declares one form, never both. Imports retain exact `category/name` identities and written order. Inputs use unique named projection or explicit import-local `pass:`/`with:` on Plans and Composite Goons; multiple recipients must be explicit. Project-local sources select a contained catalog with `from:` and never shadow the shipped catalog. Requirements remain owned by their declaring Goon. See the [developer journey](../templates/README.md).

Ordinary verification Plans may carry derived native uv project/group environment
requirements. Other repository admission requirements remain CI/CD-only. Local
verification is explicitly selected and does not replace configured strict execution
for workloads that require its capabilities.

Reusable CI/CD behavior therefore belongs in Goons. Reusable capability bundles should normally be Composite Goons; Plans remain small intent rosters. GitLab migration writes an Atomic Goon via `goon import-gitlab`, never an executable Plan.

## Inputs, environment and secrets: no ambient export

The dataflow surface is intentionally small:

```text
inputs      immutable run parameters
env         immutable named host, literal or explicitly bound input values
step output direct reference to an earlier declared output
steps       fresh isolated attempts
```

Inputs and environment values are not automatically exported into every process. A Step receives only the values it explicitly imports plus the deterministic strict baseline. A later Step may reference an earlier declared Step output directly; there is no intermediate variable namespace or output-to-environment alias layer.

`env: {NAME: {from: input, name: INPUT}}` transports that Goon's already-bound
scalar through an explicit Step environment import. The compiler does not
reinterpret the supplied value as another expression, consult ambient defaults,
or change `{value: ...}` literal semantics. The resolved value is covered by the
same execution lock as its consumer Step. See [Goon authoring](development/GOON_AUTHORING.md).

Secret-bearing host values are captured only when explicitly imported, are used for execution/redaction, and are not persisted as canonical evidence or dumped globally to stdout.

## Parallelism is admitted, not ambient

Repository-level parallelism is explicit and bounded. For strict CI/CD, the plan's `max_parallel` is only an author upper bound. oh-goon reserves aggregate executor capacity before `RUN_ADMITTED`, persists the admitted placement/parallelism, and never widens it later because a worker happens to look idle.

Caller-stable run IDs are single-flight before placement/admission so a retry cannot accidentally submit the same logical run twice.

## Operator placement is explicit evidence, not pipeline inference

A plan declares required guarantees, not a physical executor name. Before `RUN_ADMITTED`, the operator-owned pool may choose among executors that prove those exact guarantees using its configured priority and deterministic rendezvous/FIFO policy. The selected executor, backend, capacity, placement policy, and rank are bound into admission evidence.

That choice may affect **where** equivalent admitted work runs; it may not change **what** the plan means or weaken a requested guarantee. After admission there is no automatic relocation or downgrade. Loss of the exact admitted placement fails closed or requires explicit re-admission.

## Fail fast means “no partial execution”

The baseline inspector collects all deterministic repository problems it can find in one read-only pass. That is intentional: developers should get one useful report rather than fix one missing file only to discover the next issue on the next invocation.

The hard boundary is execution:

```text
invalid configuration or missing prerequisite
        -> diagnostic(s)
        -> admission rejected
        -> no execution

valid explicit intent
        -> immutable admission
        -> isolated attempts
        -> canonical evidence
```

No silent fallback. No partial fleet start. No compatibility path around a failed pre-live contract.

## Requirements we deliberately do not carry forward

The following ideas from the older brief should **not** be reintroduced:

- duplicate step IDs where the first occurrence wins;
- generic runtime URL includes;
- a global variable/secret dump enabled by default;
- ambient variable, artifact, workspace, or cache inheritance;
- a mutable settings panel that can silently change admitted execution semantics mid-run;
- a separate Enforcer/Linesman scheduler or event model;
- fallback from a requested isolation/resource guarantee to a weaker backend;
- partial strict CI/CD execution when any selected repository fails baseline admission;
- compatibility shims for the old `uv-fleet` / `uv_fleet` naming;
- arbitrary host-path or host-Docker capabilities in strict repository pipelines;
- content hashes/object IDs as cross-repository read authority.

The public product/CLI/package name is **oh-goon** / `oh-goon` / `oh_goon`.


## Kubernetes rollout verification is an explicit read-only step

`kubernetes_set_image` and rollout health are separate contracts. A release plan that wants readiness
proof must add `kubernetes_rollout_verify` after the mutation and bind its expected generation and image
to that exact earlier step's published outputs. Resolution rejects another source step, another target, or
another credential authority before admission.

The verifier issues only bounded GET observations against the declared Deployment. It has an explicit
overall timeout, poll interval, request timeout, zero transport retries, and no outer step retries. READY
requires the exact expected generation/image plus observedGeneration and replica readiness. Superseded
state, ProgressDeadlineExceeded, and timeout fail closed and are recorded as canonical attempt evidence.
No kubeconfig/current-context discovery, hidden watcher, workspace JSON parsing, or release replay is
permitted.


## Frozen host-tool authority

For strict CI/CD, a host tool is admitted by logical name through one operator-owned `tool_search_paths` directory entry and executed from one run-owned immutable snapshot. Distribution-owned executable symlinks such as NVM `npm`/`npx` remain valid name mappings even when their dereferenced package entrypoint lives outside the `bin/` directory; pipeline authoring still cannot request that target path directly. Enforcer preflight verifies that every required logical name exists in deployment path authority. Run preparation freezes the dereferenced executable bytes plus required runtime support and records the exact step consumers. Host-origin attempt evidence must match that frozen manifest exactly. There is no ambient PATH lookup, version fallback, arbitrary absolute host-path selection, or runtime substitution after admission.

### Shared-Plan Lineups and preview

A Shared Plan may use either an explicit one-off Team selection or one saved local Lineup. The selectors are mutually exclusive and both resolve to explicit current repository IDs before execution. A Lineup remembers Team roots only; it never merges repository `goon.yml` files, queues work, or stores run state. The Shared Plan preview service resolves the selected Shared Plan `plan.yml` once and checks every selected Team through the canonical read-only FleetPlan/Enforcer preview boundary. Preview returns the canonical execution-lock digest for the reviewed source plus inputs; Game Start still resolves and admits again through the normal FleetRun path and uses that digest only as a fail-closed equality fence against semantic drift. It is not a reusable admission receipt.
