# Development

For the short operator/developer navigation path, start at [`docs/README.md`](README.md). This document owns development detail; it is not a second command catalog.

Critical regression strategy: [`development/REAL_LIFECYCLE_QA.md`](development/REAL_LIFECYCLE_QA.md). Critical behavior is not considered proven by component tests alone; production-shaped lifecycle and adversarial proofs are the release-confidence layer.

Before implementing an open issue, read the [QA baseline](development/REAL_LIFECYCLE_QA.md#before-implementing-a-backlog-item)
to locate existing behavior, its proof scope and the qualification still needed.
An open qualification task is not evidence that its mechanism needs rebuilding.

Before changing repository-intelligence or Run lifecycle ownership, read the
[mandatory Hashmarks SSOT requirements](development/OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md)
and [canonical execution-lifecycle requirements](development/OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md).
They are separate normative scopes with a source crosswalk and bundled delivery
map. Current owner docs and executable checks describe actual implementation;
the [supervisor contract](development/EXECUTION_SUPERVISOR.md) describes the
implemented fresh-worker/atomic-claim boundary and remaining HUG-181/HUG-183 qualification.
Use existing review and focused check owners; this documentation introduces no
additional startup, test-selection or approval step.

Test design/cleanup policy: [`development/TEST_QUALITY.md`](development/TEST_QUALITY.md). Use it to choose the proof layer, avoid false-confidence tests, and review mocks/fixtures/timing/skips without creating a test-quality meta-suite.

```bash
make init        # complete first-checkout bootstrap
# Re-run make init whenever the committed locks need to be materialized.
make dev
```

Ordinary Linux/WSL development uses the standard execution lifecycle. Additional
browser or host preparation is needed only for the checks or workloads that
select those capabilities. For read-only environment diagnosis, use
`make diagnostic-system-check` after initialization. For browser work:

```bash
make diagnostic-system-check
make browser-setup
# If preflight reports missing host libraries, install them explicitly (may require sudo/root):
make browser-system-deps
make browser-preflight
```

Repository-wide native-tool policy is owned by [Native tool authority](development/NATIVE_TOOL_AUTHORITY.md): Oh-Goon orchestrates native tools and never reimplements their semantics. The Python rules below are one application of that general boundary.

Oh Goon does not probe or select host `python*` command names. `backend/pyproject.toml` owns Python `>=3.12,<3.15` and dependency intent; committed `backend/uv.lock` is native uv's exact resolution authority; native uv `>=0.10.0` owns interpreter discovery and `backend/.venv` materialization. The lock is part of source/package/certification identity and public-source publication checks reject private, host-local, and repository-local dependency identity from it. Full-project materialization uses `--locked` so stale lock authority is rejected; repeated no-sync execution may use `--frozen` because it consumes an already-qualified lock without authoring or materializing. `make sync` is the intentional authoring boundary allowed to update the lock.

Standalone Python examples own their native project and lock at
`examples/<project>/{pyproject.toml,uv.lock}`. Each lock and its sibling project
file must be regular, non-symlink source files. These locks and the existing
certification-fixture locks describe their isolated workloads; they do not
replace backend dependency authority. Other root or nested `uv.lock` paths
remain invalid. Native uv owns project validity and lock freshness.

`make init` is the sole idempotent developer materialization frontdoor. It invokes native uv and npm directly; those tools own resolution consumption, caches, retries, environment creation, and installation semantics. There is no separate developer acquisition/setup command. The dependency-resolution adapter remains only for repository-specific public-source policy; native uv itself owns lock freshness through `uv lock --check`/`uv sync --locked` and intentional `make sync` authoring. `make init` is a separate supply-chain proof over materialized native-tool outputs. Use `make sync` only after intentional dependency-intent changes; native uv/npm author the committed lock bytes.

Hashmarks is a mandatory backend dependency supplied through that same
`pyproject.toml` / `uv.lock` contract. The single
public [`oh_goon.integrations.hashmarks` API](../backend/src/oh_goon/integrations/hashmarks/__init__.py)
owns consumption of its repository-evidence APIs. Private implementation modules
and direct producer imports stay inside that package; its explicit exports are
the capability census. Missing, unknown or stale producer facts cannot be
replaced by local repository semantics. Installing or changing the dependency
does not introduce a second repository-identity implementation.
See [Agent Skills](AGENT_SKILLS.md) for the bounded Agent execution surface and
native local-model qualification.

Before `make sync` publishes new Python lock bytes, its native uv preflight builds the backend in the same **editable** mode used by project materialization, inside an ephemeral venv and without installing project dependencies. This is deliberately not `uv build --wheel`: standard-wheel construction belongs to the release lifecycle and must continue to fail closed until the release owner has produced the generated frontend payload.

The frontend runtime requirement is owned by `frontend/package.json` `engines` (Node `>=22.16.0`, npm `>=10.9.2`). `packageManager: npm@10.9.2` is the lock-authoring/contributor baseline rather than a claim that newer compatible npm releases are unsupported. Release/browser containers intentionally pin their Node/npm images for reproducible certification. Do not add a second Node-version file unless real tooling requires one.

The frontend intentionally keeps npm peer validation enabled. `eslint-plugin-jsx-a11y` 6.10.2 declares an ESLint peer range only through v9, so `eslint` and `@eslint/js` are pinned together at `9.39.5`. The repository also keeps the scoped resolution requested for the plugin:

```json
{
  "overrides": {
    "eslint-plugin-jsx-a11y": {
      "eslint": "$eslint"
    }
  }
}
```

The override binds dependency resolution to the compatible root ESLint dependency; under npm 10 it is **not** a substitute for a peer range that excludes the selected major. Do **not** use `--legacy-peer-deps`, `force`, or an `.npmrc` relaxation to run ESLint v10 while the plugin still excludes it. `make frontend-install` is a thin native `npm ci --prefer-offline --ignore-scripts --no-audit --no-fund` frontdoor. Oh-Goon does not maintain a parallel `node_modules` cache identity, symlink farm, graph cache, publisher race protocol, or cache GC for npm. npm itself owns `package.json`/`package-lock.json` parity, cache behavior, installation and graph semantics. `make frontend-lock` is the native npm frontend lock-authoring capability; the normal cross-ecosystem authoring workflow is `make sync`, which invokes Python resolution authoring and frontend lock reconciliation explicitly. When upstream jsx-a11y declares support for a newer ESLint major, update the root ESLint pair first, prove a normal strict install/lock, then remove this compatibility guard if it is no longer useful.

Backend dependency materialization is owned directly by uv. Normal development uses one native
operation: `uv sync --project backend --locked --group dev --group quality --group build`. uv owns
environment creation, editable project installation, package acquisition, caching, retries, registry
interaction, and lock consumption. Oh-Goon does not split that operation into its own dependency-sync
and project-install phases. Frontend materialization follows the same rule with native `npm ci`.

**Native-tool authority rule:** when a native tool already owns a semantic operation, Oh-Goon may
select when it runs, provide already-resolved inputs, isolate/bound the execution, and report its result,
but must not add a second resolver, cache protocol, retry algorithm, lifecycle model, or fallback proof.
A native command blocked by an external dependency remains the native failure/`INCOMPLETE` evidence;
it is not an invitation to synthesize another proof. `make sync` is the intentional dependency-authoring
boundary; native uv/npm author the committed lock bytes. `oh-goon-qualification-exec` binds each actual pytest/ruff/mypy invocation to the prepared project
interpreter at execution time. There is no separate ceremonial qualification preflight. Frontend
qualification likewise runs the real npm package script directly; there is no `npm ls`/`.bin` readiness
mirror. `make init` is the normal developer startup/materialization path.

HTTP ownership is singular: Oh Goon product code uses `httpx2`, including GitLab component fetching, Starlette/FastAPI test transport, and OpenSandbox lifecycle admission. OpenSandbox is an execution provider rather than Python dependency authority; Oh-Goon does not import or depend on the provider SDK. Remote sandbox file/command effects use an explicitly configured `osb` executable whose bytes participate in executor configuration identity. The API key remains environment/header authority and is never placed in CLI argv. The deny-all OpenSandbox backend admits only Kata or Firecracker, and requires endpoint/runtime deployment-attestation evidence bound to an exact server-configuration SHA. Legacy `httpx` is therefore absent from the Oh-Goon universal dependency graph unless another independently owned dependency later requires it.

Useful contributor commands:

```bash
uv run --offline --frozen --no-sync --project backend oh-goon dev explain-run <run-id>
make architecture
make generate
make check-generated
make check
```

The project has one native Python engine. There is no standalone compatibility engine.

`make architecture` runs only the small repository-owned cross-owner boundary set. It is not an installed Oh Goon command and does not replace behavioral runtime tests.

- [Fleet plans, templates, extensions, and the YAML/TOML/Python authority split](development/FLEET_PLANS.md)
- [Shared Plans and Shared Runs](development/SHARED_PLANS.md)
- [Saved local Lineups and Shared Plan Enforcer preview](development/LOCAL_LINEUPS.md)

## Repository understanding certification

Agent-oriented repository comprehension is testable without granting write authority. The version-bound pilot lives under [`docs/certification/`](certification/README.md): candidate-visible questions are separate from grader-only gold answers, and `uv run --offline --frozen --no-sync --project backend oh-goon-repository-understanding-exam prepare <destination>` creates an answer-free checkout for the blind pass. The caller must restrict the candidate to that prepared checkout; prompt instructions alone are not an answer-access boundary.

## Focused edit loop

For an issue-to-PR loop, run the affected file or native node while editing.
Repeat that focused command after each small edit; do not repeat a complete owner
suite, `make init`, or the whole merge proof after every change. Once the change
is coherent, `make check` or `make test` applies the same relevant fast policy as
hosted verification. They do not run unrelated complete owners. The local relevant
check requests two workers and native capacity still clamps that request; use
`VERIFY_WORKERS=1` when serial execution is needed. Set `VERIFY_BASE` to an
explicit comparison commit when the default `origin/main` is not appropriate.

```bash
uv run --offline --frozen --no-sync --project backend pytest -c backend/pyproject.toml backend/tests/unit/core/test_error_kinds.py
# Repeat the affected file or ::test_case above while editing.
make check
```

`VERIFY_BASE=<base-sha> make merge-check` is available for a deliberate local
candidate-proof rehearsal. It is not another mandatory local step after
`make check`; hosted required verification supplies the independent merge proof.

Known-large selections still use the original bounded batch owner:

```bash
bash scripts/development_test_resources.sh \
  uv run --offline --frozen --no-sync --project backend oh-goon-test-batches \
  --qualified --focused --next-check "make merge-check" backend/tests/unit/core/test_error_kinds.py
```

Native pytest owns collection, parameter identities, markers and results.
Development verification passes its admitted checkout through the batch runner's
`--source-root`; the native receipt hashes that source. An explicitly selected
root must contain the native working directory and pytest configuration before
collection begins. Standalone batch commands retain their repository default
when this option is omitted.
A focused result is **FOCUSED / NOT_FULLY_VERIFIED**. Candidate-bound selected
checks produce **MERGE_PROOF_READY**; the independent trusted-base aggregate
alone establishes **MERGE_VERIFIED** for its exact candidate and obligations.
None of these claim the daily full suite ran. Inspect the reported reason when
selection is unverified; a broad directory name is not a reason to run its whole
corpus.

For frontend behavior, select its actual colocated Vitest file:

```bash
npm --prefix frontend run test -- src/domain/identity/canonicalValue.test.ts
```

API/schema edits add generated freshness and affected consumer checks; SQLite,
process and isolation edits retain their smallest necessary real boundary proof.
A specific critical slow reproducer may be required with its named reason.
Changing a daily corpus does not automatically execute every parameter, but
changed test logic must execute meaningfully. Collection alone is insufficient.
Scheduled full regression covers unrelated/exhaustive checks. Use `make broad-diagnostic`
or a complete owner gate only for an explicit broader diagnosis; use
`make release-check` for complete portable qualification. APP/browser/native
certification keeps its existing separately selected authority.

Publish one coherent PR after focused proof, fix the first actual failure, then
mark it ready for the fast required gate. Merge/close only through the authorized
repository workflow and continue to the next issue without waiting for unrelated
scheduled full regression. The [CI contract](CI_CD_CONTRACT.md#repository-checks-on-github) owns
manual replay, daily catch-up and safe protection cutover. No per-PR benchmark
report or separate test-selection manifest is required. Use existing timestamps
and native receipts for provisional timing and scope evidence.

### Resume input authority

Member PASS reuse binds the canonical source, exact native members and their
test bytes, Python/package toolchain, pytest configuration/options and the
resolved invocation environment. That environment context includes native
HOME/XDG configuration, data, state, cache and runtime selectors, PATH, temporary-directory
selectors, and pytest's option/plugin/autoload/temporary-root controls. Values
are captured once for collection and execution and contribute only a digest to
the receipt context. Worker count, grouping, timeout and CPU budgets remain
execution facts; changing those alone preserves a valid deterministic receipt.

For one member in the same suite, a fresh start supersedes the older PASS.
If that attempt fails or is interrupted, `--resume` must try the member again.
A late success from an earlier attempt still counts in its own report, but
only the most recently started attempt can publish a reusable PASS.
Unrelated members keep their own receipts. During timeout refinement, the
runner still credits members already completed in that invocation.
See the [receipt owner](../backend/src/oh_goon/repository_tooling/test_batch_receipts.py)
and [process regressions](../scripts/tests/test_test_batches_process.py).

The unqualified interpreter also binds native Python import selectors:
`PYTHONPATH`, `PYTHONHOME`, `PYTHONUSERBASE`, `PYTHONNOUSERSITE` and
`PYTHONSAFEPATH`. Qualified execution retains its existing cleaned environment
and native `-I` behavior, so ignored interpreter controls do not invalidate reuse.
A retained variable used as test data can still be declared with `--resume-env`;
the declaration binds the environment actually delivered to the child.

Declare additional environment inputs explicitly with repeatable
`--resume-env NAME`. The selected value, including unset versus empty, binds
reuse without being copied into report metadata. Mutable fixture data or native
tool configuration at an unchanged path needs an identity from its existing
owner through `--resume-context`; hashing the path or reading a version string
does not establish unchanged content. Context manifests store derived identities
rather than the caller's raw context tokens.

Tests whose external state has no repeatability authority declare native
`@pytest.mark.no_resume`. They execute again on a later `--resume` invocation;
with file granularity, any such item prevents reuse of its entire file member.
Already-completed members in the current invocation remain available to the
existing timeout refinement so they are not executed twice. The marker changes
reuse eligibility, not native collection, test selection or result accounting.

These controls do not discover arbitrary environment reads, live network or
database changes, clock dependencies, or replaced native executables. Undeclared
external dependencies remain unqualified for cached PASS. Supply their owner's
context, use `no_resume`, or run without `--resume` (for Make fast lanes,
`PYTEST_RESUME=`). A receipt establishes only its admitted context and cannot
replace fresh evidence for an unrepresented input.

### Fast certification repair loop

After a backend APP failure, prefer bounded `make test-python` or `make verify-p0`; run full `make certify` only after the focused repair is green. The inner backend gate has 120s batch / 1200s suite hard timeouts and excludes explicit slow/process/scale/certification tests. Final APP backend qualification uses `make test-python-complete` with 180s batch / 1200s suite hard timeouts. `make init` is native dependency materialization, not a per-edit command.

For constrained IDE/agent/tool sessions, [Tool-session qualification](development/TOOL_SESSION_QUALIFICATION.md) requires resume-safe owner batches for known-large surfaces. A batch may contain multiple files: `test-tooling` and `test-tooling-complete` group four files per pytest process with two workers, retaining their own marker selections and timeout budgets. Native pytest still collects each child batch, and exact member receipts preserve completion across regrouping or interruption only for the same admitted source and selection. Already bounded owner files can run directly. Run required major checks one at a time when measuring local CPU use and elapsed time.

### Local test resource budget

Supported Make validation entrypoints impose no additional CPU-time ceiling by default; they inherit the host's native quotas and affinity. This includes `check`, `test`, `verify`, `certify`, standalone backend/frontend/tooling and integration checks, browser qualification, profiling and coverage. The native Linux systemd scope contains the original command and its ordinary descendants; unrelated desktop and browser processes stay outside that scope. `OH_GOON_TEST_CPUS=2 make backend-check` selects a two-CPU ceiling for a constrained workstation; `OH_GOON_TEST_CPUS=4 make backend-check` selects four, and an unset variable or `OH_GOON_TEST_CPUS=0` imposes no OH-Goon CPU ceiling. A nonzero limit requires Linux cgroup v2 with a working systemd user manager and delegated CPU controller. Failure to establish or verify the native limit stops before the workload starts; affinity alone is not reported as quota enforcement. Installers, OS dependency setup and long-running development servers retain their native launch behavior.

The `check`, `test`, `verify` and `certify` frontdoors budget their complete original command. A standalone owner gate establishes a scope for its test/check commands; nested commands reuse a sufficient inherited quota. Recursive Make still owns its jobserver and ordering. Independently parallel Make goals or separate terminal invocations can have separate quotas, so run major gates sequentially when measuring the combined workstation load. Direct `uv run ... pytest` and frontend `npm` commands remain native and do not acquire this Make-owned scope automatically. Native acceptance, container and Scout performance/load-probe targets retain their own launch and resource authority. Vitest and Playwright retain their existing isolation, coverage, worker configurations and browser matrix.

Hosted GitHub workflows default to the runner's native CPU capacity. Set the
repository Actions variable `OH_GOON_TEST_CPUS` to a positive integer to opt
into the same native limit. Jobs that require native resource tests also
prepare the systemd user manager independently of this setting.

Choose the command that matches the evidence you need. Run one at a time
to keep their combined work within a two-CPU ceiling.

| Purpose | Command |
| --- | --- |
| Fast feedback on local edits | `OH_GOON_TEST_CPUS=2 make check` |
| Rehearse the selected merge checks on a committed candidate | `OH_GOON_TEST_CPUS=2 make merge-check` |
| Run the ordinary backend integration selection | `OH_GOON_TEST_CPUS=2 INTEGRATION_TEST_WORKERS=2 make test-backend-integration` |

The integration command uses the local marker selection. Scheduled verification
also includes slow cases. Worker count alone does not enforce a CPU quota.
The focused verifier (`make change-check`) now checks the same budget when
invoked directly. Inside `make check` it reuses a sufficient inherited quota.

The [Linux check for #327](https://github.com/oh-goon/oh-goon/issues/327)
used `make check-backend-tests` with a disposable pytest member on tmpfs.
Python, its Node child and a Python grandchild shared one cgroup with
`cpu.max` set to `200000 100000`. The transient scope disappeared after
exit. With explicit zero the same chain stayed in the caller's scope.
Both receipts recorded the selected member exactly once. The
[resource tests](../scripts/tests/test_development_test_resources.py)
exercise refusal with a missing controller fixture. The
[batch tests](../scripts/tests/test_test_batches_process.py) exercise timeout
refinement and exact resume. WSL2 and Windows-mounted checkouts remain
unqualified by this Linux check.

For the [local verification audit](https://github.com/oh-goon/oh-goon/issues/331),
check [source and member reuse](development/REAL_LIFECYCLE_QA.md#source-resume-and-worker-authority-qualification)
separately from [output and private logs](development/REAL_LIFECYCLE_QA.md#output-and-developer-log-qualification).
The [performance trials](development/LOCAL_TEST_PERFORMANCE.md) describe their
tested revisions and hosts. A container daemon creates work outside the
caller's quota. Measure its workloads separately.

To check a Linux or WSL2 checkout with a systemd user manager, delegated CPU
control, Node and the prepared backend environment, run the focused probe
from an ordinary terminal in that checkout.

```bash
uv run --offline --frozen --no-sync --project backend pytest -c backend/pyproject.toml \
  scripts/tests/test_development_test_resources.py::test_change_check_scopes_nested_python_and_node
```

The probe substitutes a small workload at the verifier's uv invocation. It
checks live Python, Node and Python grandchild membership, compares the
effective kernel quota with the zero opt-out, and waits for any new scope to
disappear. A caller already limited to two CPUs or fewer exercises inheritance
only. Repeat from the mounted checkout to qualify that path separately.

The wrapper supports the conventional unified `/sys/fs/cgroup` layout only after proving that the mapped leaf contains its own PID. It reuses an inherited CPU limit that is already sufficient, carries observed PID ceilings into a new scope, and refuses scope movement when private memory limits cannot be preserved. Carrying a numeric PID ceiling is not proof that a sibling scope preserves the caller's shared aggregate process boundary. Those memory limits include finite `memory.max`, `memory.high`, `memory.swap.max`, `memory.swap.high` and `memory.zswap.max` controls, when the kernel exposes them. Limits inherited from the shared `app.slice` ancestry remain in place. A quota covers ordinary descendants in that scope; work launched by an external daemon retains that daemon's resource authority. The profile does not change system-wide power or thermal settings.

The pytest batch runner resolves its worker budget before collection. It intersects requested workers with the configured CPU budget, native affinity and cgroup CPU capacity, and an initial memory-headroom estimate. The memory estimate bounds concurrency; it is not a memory limit or a guarantee against exhaustion. Zero (including the unset default) disables only the configured CPU ceiling: native capacity and the memory guard still apply. Fixed worker selection lasts for that invocation; there is no live pressure controller or thermal governor.

Previously monolithic Python Make gates use the existing batch runner with their original native pytest configuration, selected roots, warning policy and marker scope, adding a 180-second per-batch timeout. Converted qualified gates batch exact native collected test cases, including class and parameter suffixes, so the existing timeout refinement can split a large file at case boundaries within that budget. Qualified gates retain the original qualification adapter for each pytest invocation. Ordinary backend and integration checks retain their original marker expression and default locally to one worker. Relevant hosted verification requests four workers, while complete backend and integration CI gates request two; the existing resource-budget owner clamps either request to native CPU and memory capacity and any optional CPU ceiling. `BACKEND_CHECK_TEST_WORKERS` and `INTEGRATION_TEST_WORKERS` expose the complete-gate setting for local qualification. Omitted backend-check roots still use native pytest `testpaths`. Existing fast and complete batch owners retain their declared execution lanes. Native pytest output remains visible. `test-python-profile` retains duration diagnostics for the full unit and dependency-complete selection, reported per batch rather than as one suite-wide ranking.

Coverage gates retain file batches and their original coverage sources. Native coverage combines child data before writing the requested reports and evaluating the selected policy once. The SQLite and Journal gates reuse existing owner regressions, treat resource and unraisable cleanup warnings as failures, and report coverage without a percentage gate. Their separate state-directory data files preserve the complete Python measurement, whose JSON remains the input to the existing quality ratchet. See [Python coverage ownership](development/TEST_QUALITY.md#python-coverage-ownership). Successful member receipts do not replace coverage observations. Coverage runs disable timeout refinement and environment retries: a timed-out or resource-failed measured attempt remains non-PASS because correctness receipts cannot establish that its native coverage was saved.

Batch JSON reports include the resolved budget and observed enforcement facts, native collection duration, whole-run CPU time, and the peak RSS of waited-for children where the host provides those observations. Child peak RSS is not the sum of concurrently resident processes. PID-bound cgroup observations also report CPU-quota throttling counter changes and lifetime memory/task peaks when available; a shared cgroup may include other work, and concurrent task peaks do not count total child creation. Resource diagnostics do not change selected membership, result verdicts, process deadlines or receipt authority. Reduced concurrency can increase elapsed time; a timeout remains unverified and is never converted to PASS or hidden by an automatic timeout extension.

The same bounded observations retain native memory/swap/PID usage and limits,
event-counter changes, per-device I/O statistics and memory/I/O pressure totals.
Snapshots require the same cgroup directory identity and PID membership; a changed
or unproven scope supplies no deltas. Native `max` means unlimited, while `null`
means unavailable or invalid. Current usage is an instantaneous gauge; peaks cover
the cgroup lifetime, and PSI totals are cumulative microseconds. Rolling pressure
averages and per-test aggregate memory are not measured. Only the documented
cumulative I/O fields receive deltas; optional native debug fields remain raw
observations. See the [Linux cgroup-v2 interfaces](https://docs.kernel.org/admin-guide/cgroup-v2.html).

An increased OOM counter describes the observed cgroup, which may contain other
work; it does not identify a particular failed test or prove which memory limit
caused a kill. Inspect the native child status, missing/completed membership and
available counters together. A native signal exit remains non-success and cannot
enter thread-exhaustion retries because of text in its output. Missing completion
evidence cannot become a PASS receipt. CPU quotas do not bound RAM, swap or disk:
reduce concurrency or repair the selected native resource/storage constraint
before rerunning a resource failure. A separately selected qualification service
can measure its own explicit limits; it does not qualify ordinary caller-boundary
inheritance or add default memory limits to local tests.

#### Opt-in RAM-first local tests

The [local test performance guide](development/LOCAL_TEST_PERFORMANCE.md)
classifies all 21 test families, records bounded two-CPU measurements and
unverified browser/container/strict boundaries, and ranks further work. Read it
before extending the profile or repeating the cache experiments below.

```bash
OH_GOON_LOCAL_TEST_PROFILE=ram make test
OH_GOON_LOCAL_TEST_PROFILE=ram OH_GOON_TEST_CPUS=2 make check
```

The `ram` profile defaults an **unset** CPU setting to a verified two-CPU
quota. Explicit positive CPU limits remain supported; an explicit zero is
rejected before work. Unknown profile names are rejected. Without this opt-in,
the existing local and hosted defaults remain unchanged. Run major checks
sequentially: separate invocations still own separate quotas.

The profile selects a one-use handoff of Hashmarks source packets during
architecture checks. The required native operation already returns a parsed
packet. After binding its canonical evidence, captured source bytes and loaded
producer identity, the integration delivers that packet directly to the
immediate policy consumer. This avoids decoding the canonical JSON merely to
recover the same representation. Canonical evidence remains intact, and public
packet reads remain detached copies.

The receiving architecture owner verifies the transported positive CPU budget
against its actual PID-bound native quota before selecting this transport.
Normal mode keeps its original canonical transport. Both modes avoid an unused
AST projection in the lifecycle inventory. Native parser capability, language,
completeness, freshness, source-byte and policy checks remain enforced. The
producer and policy authority are checked after a successful delivery callback;
callback failure propagates without another observation route.

No decoded-packet table, cross-run cache, RAM disk or additional retained-memory
budget is allocated. The handoff consumes data already allocated by the required
native observation, so it does not require an additional RAM reservation or
introduce a new mandatory memory footprint. Later independent consumers still
read canonical evidence; invocation boundaries observe source again, including
equal-size edits with preserved timestamps. Nested scopes keep their outer
transport choice. Context exit closes the original source scope on success or
failure.

The resource wrapper executes the original native command directly after CPU
admission, preserving caller configuration, native stdin/output/descriptors and
signal behavior. Node/Vitest cache settings remain caller-owned and unchanged;
the earlier tmpfs/Node compile-cache keeper and decoded-packet-retention pilots
are not part of this implementation. There is no global relocation of TMPDIR,
HOME, XDG state, SQLite, workspaces, fixtures, logs, coverage, receipts or other
authoritative evidence. Native tools retain selection, isolation, status and
coverage authority. Ordinary local and hosted defaults are unchanged.

Measure complete native invocations, including source observation and scope
teardown, at unchanged source, membership, toolchain, workers and verified CPU
quota. Record native process CPU and heap/RSS alongside elapsed time. Do not time resumed
pytest PASS receipts or attribute unconditional work reduction to a RAM-mode
comparison. The profile does not establish APP, browser, release, privileged
native or WSL qualification. The negative cache experiments below remain useful
findings even when another optimization succeeds.

##### Measured one-use packet handoff

At frozen commit
[`d401cf991c54dbe810612b6f959c4c376cec0675`](https://github.com/oh-goon/oh-goon/commit/d401cf991c54dbe810612b6f959c4c376cec0675),
canonical source identity
`sha256:080f25364e11f2169ad2d2e3f6b295deb0d70b409d45560c80132bfce3aecc20`,
the complete native architecture command ran all 24 checks in three paired
ordinary/RAM trials, alternating mode order. Every invocation passed. Both
modes used the same current implementation and source, locks, command settings
and verified two-CPU quota. Each invocation owned a fresh process and snapshot;
whole elapsed includes quota admission, interpreter/imports, observations,
policy checks and scope closure. No pytest PASS resume or result reuse occurred.

| Pair | Ordinary seconds | RAM-profile seconds |
| --- | ---: | ---: |
| 1 | 78.215891 | 74.552611 |
| 2 | 78.086898 | 74.873401 |
| 3 | 78.320363 | 74.694666 |
| Mean | 78.207717 | 74.706892 |

Mean elapsed decreased 4.48%; mean process CPU decreased from 78.163333 to
74.666667 seconds (4.47%). Mean maximum RSS was 1,673,480 versus 1,671,464 KiB,
both about 1.60 GiB. This is native GNU time's process-lifetime/waited-process
high-water observation, not aggregate process-tree or cgroup memory. It does
not establish a meaningful memory reduction. Cgroup aggregate peak, peak
temperature and interactive responsiveness were not measured for this
frontdoor experiment.

Source and lock bytes and the declared command settings were held constant,
but the experiment did not capture a separate producer/toolchain identity
attestation on every trial. These results establish a modest observed benefit
for this complete 24-check command at the frozen source. The 20% target was not
met. They do not establish a guaranteed whole-`make test` improvement or qualify
later source. Both modes already included the unconditional removal of the
unused lifecycle AST projection, so that earlier work reduction is not counted
as a RAM-profile gain here.

##### Whole-workflow compatibility measurements

The same frozen `d401cf991c54dbe810612b6f959c4c376cec0675` source also ran
three paired trials per representative lane, alternating ordinary/RAM order.
Each short scope contained two fresh native processes; there was no
profile-owned cache or claim of OS page-cache coldness. Each aggregate scope
was one original `make test` invocation with its own quota, not an artificial
shared snapshot. All timing includes admission, setup, execution and cleanup;
no pytest PASS resume was used.

| Native workload | Ordinary mean seconds | RAM-profile mean seconds | Exact native accounting |
| --- | ---: | ---: | --- |
| Python recipient-binding, two fresh invocations | 5.613 | 5.596 | 6 cases per invocation, identical case/status vectors |
| Vitest node, two fresh invocations | 3.871 | 3.889 | 26 cases per invocation, identical case/status vectors |
| Vitest jsdom, two fresh invocations | 8.753 | 8.795 | 13 cases per invocation, identical case/status vectors |
| Original `make test`, one fresh invocation | 485.056 | 481.500 | 1,153 cases per invocation, identical case/status vectors; selected static owners passed |

The short Python/node/jsdom lanes do not invoke the architecture handoff, and
their changes were within about half a percent with mixed pair directions.
No material acceleration is claimed for those lanes. Every selected native
case passed; no member was missing, duplicated, added, skipped or resumed.
The six aggregate invocations also preserved the same source, toolchain,
producer and two-worker/two-CPU bindings recorded by the native reports.

Aggregate ordinary/RAM paired elapsed seconds were 483.984/480.701,
485.489/481.970 and 485.696/481.830. Mean elapsed decreased 0.73%; process CPU
means were 818.507/814.007 seconds, 0.55% lower. Mean peak process RSS stayed
about 1.60 GiB. This is a small observed whole-workflow saving at this frozen
source and host, not a guaranteed improvement or a statistical-significance
claim. The 20% target was not met. These were selected feedback portfolios,
not complete frontend/browser/daily/release or APP/WSL qualification.

Native cgroup lifetime peaks and counters retain their disclosed scope in the
reports; they must not be added to process RSS or called per-trial aggregate
memory. The aggregate diagnostic parent was outside Make's native scope;
use the native pytest receipt for that scope. Per-trial command-scoped swap/OOM
observations were not uniformly available. Page-cache coldness, actual cache
hits, true temperature peaks and per-trial desktop responsiveness remain
unmeasured. The prior separate “responsive but high temp” observation is not
qualification of every new trial.

Independent accounting validated all 24 scopes, including 6,918 completed
aggregate case attempts across six fresh Make runs, with distinct native
execution identities and exact case/status vectors. The retained summary is
`current-performance-summary.json`, SHA-256
`55d04c0f765ef0b9aaf2dc131cff4977f19f79996ab6fd748332115d4e9c15df`;
its independent accounting receipt is SHA-256
`05261a4581a38098ba2c9c4ea12ce16a8e4134395ab91a2a4c89eedf3eada622`.
Native logs, reports and one-off drivers remain outside source under
`/home/hugo/.oh-goon-hug-209-evidence-20261109/continuation-20261112/`.
These pinned observations are evidence for future optimization work; later
source/tool/host changes need new measurements rather than inheriting a pass.

##### Cache experiment evidence

Read these observations before repeating the cache prototypes. They describe
specific source, tools and workloads; they do not establish current-candidate
performance or a general RAM-versus-disk result. [PR #187](https://github.com/oh-goon/oh-goon/pull/187)
retains the experiment context and subsequent qualification work.

The native Node compile-cache pilot used frozen commit
[`35fdf8e38bf876e9597ea885b8cbbfd8d4c502e5`](https://github.com/oh-goon/oh-goon/commit/35fdf8e38bf876e9597ea885b8cbbfd8d4c502e5),
canonical source identity
`sha256:195d1652222e324775a9ac6b91216b32fef776e7c39cf01ad0f507d6af1686e6`.
Python 3.14.8, uv 0.13.3, Node 22.22.1, npm 10.9.2, pytest 9.0.2,
Vitest 4.1.10 and Hashmarks 0.36.2 were held fixed. Three paired trials per
lane alternated baseline/profile order under a verified two-CPU quota, with
unchanged native membership, worker settings and statuses, and no pytest PASS
resume. Whole-scope elapsed includes admission, population and cleanup:

| Native workload | Baseline mean seconds | Profile mean seconds | Observation |
| --- | ---: | ---: | --- |
| Six recipient-binding cases, two fresh invocations | 5.84 | 6.72 | 15.2% slower |
| Vitest node: 26 cases in three files, two fresh invocations | 3.95 | 4.81 | 22.0% slower |
| Vitest jsdom: 13 cases in two files, two fresh invocations | 8.86 | 9.30 | 4.9% slower |
| Original `make test`: 842 selected pytest cases plus selected static owners | 409.52 | 412.58 | 0.75% slower; paired median approximately unchanged |

The Python file was `backend/tests/unit/services/test_recipient_pass_semantic_parity.py`
with `-k 'not unmigrated'`. Node files were `MutationController.test.ts`,
`readResources.test.ts` and `runStepUrl.test.ts`; jsdom files were
`CatalogPage.test.tsx` and `GameTapeOutputs.test.tsx`. Aggregate Vitest work ran
through its owning Python boundary test; this was not the complete frontend or
browser suite. Each short lane compared a new cache followed by another fresh
native process in that same scope. Each aggregate Make invocation owned and
discarded its own cache; no warm cache was retained across Make invocations.

Aggregate process CPU means were 632.36 → 637.89 seconds. Isolated warm-command
savings (about 4.2% node and 6.3% jsdom) did not recover whole-scope overhead.
The Linux host already had tmpfs-backed `/tmp`, so this experiment changed
native caching policy and storage together. It showed no material acceleration
and did not meet the 20% target. Available swap/OOM and thermal-throttling
counters did not increase in the bounded lanes. Cache hits, OS page-cache
coldness, peak temperatures and per-trial desktop responsiveness were not
measured. “Responsive but high temp” was a separate earlier validation
observation, not a result for every trial. Later runtime changes require new
measurements rather than inheriting these timings.

A separate diagnostic pair at commit `eead8a1e3a13f478a71a5e8f1a30a52adf82fbae`
tested the real frontend static sequence, `npm run typecheck` followed by
`npm run lint`, after native TypeScript preparation. Both modes used the same
source, tools, sequence and verified two-CPU quota. Whole-scope time was
22.64 seconds normally and 23.38 seconds with the RAM profile; process CPU was
39.44 and 40.20 seconds respectively. The child commands were approximately
9.79 and 12.8 seconds in both modes, so this pair did not identify a beneficiary
that recovered profile setup/cleanup. This is one diagnostic pair, not repeated
performance qualification or a statistically established regression. Do not
expand the same cache to this sequence on the strength of unused RAM.

At commit `2aa383de2fb6b70d2ca4e721a300ab6f7e1675a5`, a separate bounded
retention pilot kept up to 64 MiB of decoded packets' canonical UTF-8 payloads
within the existing architecture snapshot, after conservative memory admission.
Three paired invocations of the **complete 24-check architecture command**
alternated ordinary/profile order with identical source, implementation, tools
and two-CPU quota. Ordinary elapsed seconds were 78.718, 78.784 and 78.654;
profile seconds were 78.858, 79.422 and 79.283. Means were 78.72 and 79.19:
no acceleration was demonstrated, and retained dictionaries increased RSS.
Encoded payload size was not a Python heap bound. This retention strategy was
removed rather than expanding its cap or adding eviction heuristics.

The same pilot also compared an isolated lifecycle inventory against the
pre-optimization implementation while both inspected one fixed subject tree.
All 926 member requests, producer identity, native packets, source bytes and
qualified/conditional results matched. Removing an unused AST projection reduced
inventory mean elapsed 43.85 to 30.93 seconds and peak RSS about 1.41 to 0.59 GiB.
The retention mode was slower at 33.44 seconds and about 0.87 GiB. Later policies
may still need AST projections, so these isolated figures do **not** establish a
whole-architecture or RAM-mode benefit. Measure the actual complete frontdoor
before promoting a local phase speedup to a workflow claim.

The Vitest 4.1.10 experimental filesystem module cache also failed a native
configuration-invalidation control. In an isolated temporary project using the
locked frontend `node_modules`, keep these files unchanged:

```ts
// subject.tsx
const first = (tag: string) => 'first:' + tag;
const second = (tag: string) => 'second:' + tag;
export const got = <div />;
// subject.test.ts
import { it, expect } from 'vitest';
import { got } from './subject';
it('honors current JSX configuration', () => expect(got).toBe(process.env.EXPECTED));
```

Use `package.json` with `{"type":"module"}` and a `vitest.config.ts` exporting
`defineConfig({test:{environment:'node',pool:'threads',fileParallelism:false}})`
from `vitest/config`. Start with this `tsconfig.json`:

```json
{"compilerOptions":{"jsx":"react","jsxFactory":"first","target":"ES2022"}}
```

Run a fresh native CLI process for each row below, from that temporary project,
using the same cache directory outside the source checkout. `EXPECTED` selects
the assertion value, not transform configuration:

```bash
EXPECTED=first:div DEBUG=vitest:cache:fs node node_modules/vitest/vitest.mjs run \
  --config vitest.config.ts --experimental.fsModuleCache=true \
  --experimental.fsModuleCachePath="$oh_goon_experiment_cache" subject.test.ts
```

| Configuration and native flag | Expected value | Native result |
| --- | --- | --- |
| `jsxFactory: "first"`, cache enabled | `first:div` | PASS; two cache writes |
| Change only `jsxFactory` to `"second"`, reuse enabled cache | `second:div` | FAIL; observed stale `first:div`, two cache reads |
| Same changed input, `--experimental.fsModuleCache=false` | `second:div` | PASS; no cache reads or writes |

The valid initial run and uncached changed-input control distinguish stale
transforms from an invalid fixture. This cache is unsuitable for the profile
with that installed implementation. Do not add a repository-owned digest or
invalidation algorithm around it: native Vitest owns transform-cache validity.
Dispose of the fixture/cache only after all native CLI processes have returned;
retain bounded reproduction output separately when investigating a new version.

Revisit either approach only when a concrete input changes: a native cache fix,
a measured repeated-work bottleneck in another representative workload, or
different actual storage backing. First rerun the relevant source/configuration
and corrupt-cache controls, then measure at least three comparable paired
whole-workflow trials. Freeze source, membership, tools, CPU and workers; include
setup/cleanup and preserve unmeasured fields. Unused RAM alone is not evidence
that repeating an unchanged experiment will help.

### Private local check logs

The check/test/verify/certify logging wrapper selects the prepared backend
interpreter through uv once. Its child stream processors reuse that exact
interpreter. Before the environment is prepared, or when a private log location
cannot be acquired, the command still runs with bounded console sanitization and
an explicit persistent-log-unavailable warning. Logging does not install or repair
the environment and cannot change a failing command into success.

`HOME` is optional. An explicit `RUN_LOG_DIR` (or `OH_GOON_RUN_LOG_DIR` for
direct wrapper calls) or `XDG_STATE_HOME` selects persistence without it. With
no selected root, logging warns and preserves bounded console output and the
command's exit status. The wrapper leaves `HOME` unset in the child.

Persistent local diagnostics use owned private directories (0700) and files
(0600), acquired through native no-follow directory handles. Existing shared or
symlinked locations are refused rather than silently changing permissions. To
choose a separate location explicitly, create a private directory under a trusted
parent and pass it as `RUN_LOG_DIR` to Make; for example:

```bash
install -d -m 700 "$HOME/.oh-goon-run-logs"
RUN_LOG_DIR="$HOME/.oh-goon-run-logs" make test
RUN_LOG_DIR="$HOME/.oh-goon-run-logs" make test-log
```

`test-log` and `certify-log` read the private latest log without following
symlinked paths. The writer retains one pinned file descriptor while the command
runs, so replacing the directory cannot redirect its later writes. Completed-log
retention remains owned by the existing retention policy; active logs stay outside
that pruning set.

On a mounted volume, check the entire path. Even a private log directory
can have a group- or world-writable ancestor. The
[log owner](../backend/src/oh_goon/repository_tooling/run_logging.py) accepts
ancestors owned by the caller or root and permits shared write access only
on root-owned sticky ancestors. The base and command directory must always
be private to the caller. Choose another trusted location if these checks
fail. Leave shared permissions alone.

If logging warns that it is continuing without persistence, the command
still runs and its exit status still counts. An older `latest.log` can
remain in place. Check the current console result before relying on
`make test-log`. A successful read reports that a log was readable, even
when the command in it failed.

Both console and persistent streams process bounded chunks, including output
without newlines. Repository/home/temporary path replacement is privacy-aware
presentation, not arbitrary credential redaction. Framework headers omit command
arguments, and batch JSON diagnostics report the native option count without
copying option values. Correctness identities still bind the exact native
arguments. Raw output deliberately printed by tests remains visible and may be
persisted. Use fake credentials in failure probes and treat these local logs as
private diagnostics, never as Run/Journal or certification result authority.

## Dependency cache authority

Oh-Goon does not own package-manager or browser caches. Native uv, npm, and Playwright remain the sole cache/materialization authorities. Oh-Goon therefore exposes no cache status/prune/clean compatibility command and does not recognize historical Oh-Goon dependency-cache locations. Current Oh-Goon-owned persistent state is reported and pruned only through the storage lifecycle (`make storage-status` / `make storage-prune`) when that lifecycle has positive ownership/disposal proof. Unknown old cache directories are simply unclassified host bytes and receive no product cleanup authority.

## Session-independent continuation authority

Ordinary Git-backed contributions use the selected branch/commit and reviewed
working-tree changes as source. Preserve authorized work with normal Git
commits and synchronization; a fresh clone does not need checkpoint history,
archive handoffs, or a `RECOVERY_STORE`. The archive workflow below applies
when explicitly continuing an archive-managed campaign or requesting a portable
checkpoint. Its verified recovery chain remains authoritative even if the
extracted worktree also uses Git.

Archive-managed development continuation assumes total loss of chat/session context **and** loss of the current container. The invariant is: **Changing sessions or losing the current container may lose all conversational and workspace state without losing project authority, completed-phase evidence, or the remaining execution plan.** The normative continuation model, machine-readable phase ledger, recovery-HEAD relationship, checkpoint cadence, and generated handoff projection are defined in [`development/DURABLE_CONTINUATION.md`](development/DURABLE_CONTINUATION.md).

The repository recovery owner emits the durable continuation record itself and digest-binds it into the publication receipt and `RECOVERY_HEAD.json`. A Markdown handoff is generated from verified committed state and is never an independent authority. Conversation history, model memory, and ephemeral workspace bytes are never recovery inputs.

## Archive-managed development-candidate recovery checkpoints

A mutable development workspace is disposable. Long repair/dogfood campaigns use the repository-owned recovery graph described in [`development/DURABLE_CONTINUATION.md`](development/DURABLE_CONTINUATION.md); conversation history, model memory, `/mnt/data`, and the current container are never continuation authority.

Deep product dogfood reuses the exact-artifact real-lifecycle owner and must remain public-boundary, opt-in diagnostic evidence rather than certification authority; see [`development/REAL_LIFECYCLE_QA.md`](development/REAL_LIFECYCLE_QA.md#deep-dogfood-boundary).

The durable invariant is: **Changing sessions or losing the current container may lose all conversational and workspace state without losing project authority, completed-phase evidence, or the remaining execution plan.**

Keep the semantic direction coherent but the loss window deliberately small. Create a recovery generation **before the first mutation**, **after every meaningful durable-byte closure plus its focused proof**, before a risky/long mutating operation that could reset the environment, before an intentional handoff with unpersisted mutations, and at the final candidate boundary. Treat each such source/lock/generated/recovery mutation as a **micro-checkpoint boundary**: one coherent mutation, its focused proof, durable persistence, and independent read-back before the next mutation. Successful read-only qualification does not require a ledger-only generation; continue the ordered qualification ladder in the same restored full-checkpoint workspace. If that workspace is lost, restore the latest independently verified full checkpoint and rerun those read-only proofs. Monotonic intermediate names such as `GEN45_M1`, `GEN45_M2`, then final `GEN45` are encouraged when durable bytes change; archive/source/receipt identities remain authority. Recovery generations are durability boundaries and do not require VERSION churn.

For manual/exported handoff, use a **full working checkpoint** whenever the recipient is expected to extract a directory and execute commands directly. A `*_DELTA.zip` is transport-only and is never a checkout: it must use the `payload/` namespace defined by `DURABLE_CONTINUATION.md`, be verified against its parent in external staging, and be applied inward before execution. Never `cd` into an extracted delta and run `make`, uv, npm, or Oh-Goon from it.

`make recovery-checkpoint` requires an explicit `RECOVERY_CONTINUATION_INPUT` stored outside canonical source. That input contains the phase/evidence ledger only; it is transport/authoring intent, not source and not authority. The recovery owner packages the exact source with repository-owned `package_slim`, fills observed source/archive/generation/proof identities, publishes an immutable machine-readable continuation object, digest-binds it into the publication receipt and `RECOVERY_HEAD.json`, verifies durable readback, and only then CAS-advances HEAD. A crash before CAS leaves the old generation authoritative; a crash after CAS leaves the new generation fully reconstructable.

The committed continuation record owns `current_authority`, `completed_phases`, `open_phases`, `proof_receipts`, `qualification_state`, and `next_executable_phase`. `next_executable_phase` must be present in the open ledger. PASS, FAIL, BLOCKED, and INCOMPLETE are preserved exactly; checkpointing never upgrades evidence.

`next_executable_phase` identifies the first currently admissible bounded phase; it is never a shell recipe. A phase that mutates source, locks, generated authority, recovery state, or another durable authority must be persisted and independently read back before another mutation begins. A successful read-only qualification phase may advance locally to the next ordered read-only phase without creating a ledger-only checkpoint; if the workspace is lost, those PASS results are rerun rather than reconstructed from memory.

Use:

```bash
make recovery-checkpoint \
  RECOVERY_STORE=/durable/oh-goon-recovery \
  RECOVERY_CAMPAIGN_ID=<campaign> \
  RECOVERY_EXPECTED_GENERATION=<generation> \
  RECOVERY_EXPECTED_HEAD_SHA256=<exact-head-sha> \
  RECOVERY_CONTINUATION_INPUT=/durable/continuation-input.json

make recovery-status RECOVERY_STORE=/durable/oh-goon-recovery
make recovery-status RECOVERY_STORE=/durable/oh-goon-recovery RECOVERY_FORMAT=markdown > /durable/oh-goon-recovery-handoff.md
make recovery-resume RECOVERY_STORE=/durable/oh-goon-recovery RECOVERY_DESTINATION=/new/empty/workspace
```

Generation zero omits `RECOVERY_EXPECTED_HEAD_SHA256`; later generations require the exact digest restored with the expected generation. `recovery-status` verifies and returns HEAD plus continuation state. Markdown output is generated from that verified state and is a human projection only. `recovery-resume` restores only into an empty destination and verifies the resulting canonical source identity.

Recovery transport must never mutate the source it protects. `RECOVERY_STORE`, `RECOVERY_CONTINUATION_INPUT`, generated Markdown handoffs, and `RECOVERY_DESTINATION` must remain outside the current canonical source root. The repository-owned recovery CLI rejects in-tree filesystem store/input/destination paths. Do not work around that guard with an ignore rule or silent cleanup phase.

If the container disappears after the most recent committed recovery generation, later mutations are `LOST_UNPERSISTED`. Resume from committed HEAD, read `next_executable_phase`, reapply that work, and rerun its proof. Never reconstruct vanished bytes or PASS claims from remembered chat/session outcomes.

### Python/uv dependency authority and constrained internal runners

Dependency diagnosis MUST preserve four different facts instead of collapsing them into “package available/unavailable”:

1. **Dependency intent** is owned by `backend/pyproject.toml`. Minimum-compatible ranges are semantic intent; for example, `cryptography>=46.0.4` must not be rewritten as `cryptography==46.0.7` merely because the current lock selects 46.0.7.
2. **Lock authority** is `backend/uv.lock`. It records the exact selected resolution consumed by frozen workflows. Lock authoring/reconciliation is repository-owned (`make sync` and the lock checks); never hand-patch the lock to satisfy a particular runner.
3. **Developer materialization** is owned by native uv and npm through `make init`. Their caches and registry behavior are native-tool implementation details, not Oh-Goon authority. A cache miss or registry failure is reported as the native operation observed it and is never evidence that a dependency is globally unavailable.
4. **Certification and release verification** consume the same committed native locks and native package-manager semantics as development. Oh-Goon does not create a separate retained package universe, resolver, cache authority, or offline reconstruction protocol for certification.

Constrained hosted/internal runners add a fourth **diagnostic-only observation**: a dependency can already be importable from the runner's host/tool environment while the repository project environment is not materialized. The reverse can also occur. Report these facts independently. Host/internal importability can enable bounded diagnostics, but it never substitutes for the repository's native `uv sync --locked` environment when that environment is required.

Therefore diagnostics must say **“required artifact is absent from the selected uv cache”**, never “uv lacks dependency X” or “dependency X is unavailable” unless the evidence actually establishes that stronger claim. Do not phrase a cache miss as an exact-version dependency absence. Oh-Goon's declared cryptography intent is the range in `backend/pyproject.toml`; an exact version such as 46.0.7 may simply be the current locked selection.

The normal order is: re-establish `pyproject.toml` intent → let native uv/npm author locks only when dependencies intentionally change (`make sync`) → `make init` through native uv/npm → run explicit diagnostics only when they answer a separate question → `make verify` for broad diagnostics → `make certify` for the lean release-critical authority path. A cache or registry failure is reported as the native tool observed it; Oh-Goon does not build a substitute dependency proof around that failure.
