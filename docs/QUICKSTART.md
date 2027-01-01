# Quickstart

You do not need to understand SQLite, the Journal, capabilities, or operation schemas to use oh-goon.

## 1. Prepare a source checkout

For CLI workflows, start in the repository root with Git, Bash, GNU Make and
uv `>=0.10.0` in a Linux/WSL shell:

```bash
make backend-install
uv run --offline --frozen --no-sync --project backend oh-goon --help
```

Native uv consumes the committed backend lock and selects Python
`>=3.12,<3.15`. No Node, npm or frontend build is needed for the source CLI.
For the shortest CLI walkthrough, [run Standard Atomic](../examples/standard-atomic/README.md).
It copies one shell Step to a disposable Git root, keeps the CLI path absolute
and shows how to verify the recorded Run without live logs. If you already
have a Python project, [select a workflow](#select-one-workflow-configuration).

For the browser, initialize both owners and start the source UI:

```bash
make init   # native uv sync + native npm ci + tiny Oh-Goon smoke
make dev
```

Open the exact `http://127.0.0.1:5173/#access=...` URL printed by `make dev`. The Vite frontend proxies `/api` to the backend on `127.0.0.1:8787`; the one-time fragment establishes the process-local session and is removed from browser history. This browser path also requires Node 22.16.0+ and npm 10.9.2+. `make diagnostic-system-check` is available when you need read-only environment and lock diagnostics, but it is not a startup prerequisite.

Hashmarks is required and installed by `make backend-install` or `make init`
from the normal backend dependency lock. No separate Hashmarks installation or agentsCookbook checkout
is needed. A native dependency failure must be resolved before running the
affected workload; diagnostics do not replace the real Hashmarks integration.

A new operational database is created automatically. If an existing database is incompatible, preserve it and follow [schema-mismatch recovery](TROUBLESHOOTING.md#local-database-schema-mismatch). Active or unresolved execution ownership must be settled before a fresh state generation; reset cannot bypass that boundary.

### Verify a source checkout

Prepare the checkout and run a focused check from the repository root.

```bash
make init
make check
```

`make init` installs the committed dependencies with `uv sync --locked` and
`npm ci`, then smoke-tests the CLI. Later commands using
`uv run --offline --frozen --no-sync` use the prepared environment without
installing or updating packages. Re-run `make init` if setup is incomplete.
Reserve `make sync` for intentional dependency changes.

`make check` and `make test` select checks for changes against `origin/main`.
Set `VERIFY_BASE` to compare with a different commit. A pass means
**FOCUSED / NOT_FULLY_VERIFIED**. Check for `unverified` items even on
success. Resolve these gaps or a `SELECTION_UNVERIFIED` refusal and rerun.
Follow the [focused edit loop](DEVELOPMENT.md#focused-edit-loop)
for local work and the [APP runbook](development/APP_TEST_RUN.md#later-boundaries)
for merge proof, full diagnostics and certification.

## 2. Built release startup

`oh-goon app start` is for built releases only. A built release already contains the React UI, so Node/npm are not runtime dependencies:

```bash
oh-goon app start
```

Open the exact `http://127.0.0.1:8787/#access=...` URL printed by `oh-goon app start`. Oh Goon binds only to loopback and also requires the process-local access capability; loopback alone is not treated as authorization. No cloud account or remote control plane is required.

If you are in a source checkout and see `The bundled oh-goon UI is not present`, use `make dev` instead.

## 3. Add a League folder

On **Repositories**, add the parent folder of your Git roots. Oh-Goon saves
the location and scans it without running any work. The
[GUI walkthrough](GETTING_STARTED.md#choose-what-to-run) shows how to check
each root and find the result again.

## 4. Run a repository locally

Use **Repositories → Run CI/CD** for that repository’s current root
`goon.yml`. For one saved Plan over selected repositories, use
**Runs → New shared run**. [Check readiness and blockers](GETTING_STARTED.md#runs--new-shared-run)
before submitting. Open the same ID in **Runs** to inspect **Game Tape**.

If a Run fails, follow its recorded guidance. For `EXECUTOR_PLACEMENT_LOST`,
**Retry placement** requests new admission linked to the failed Run. If a
checkout was replaced, review the target identity before starting fresh.
Uncertain or partially committed effects need **Recovery**.

### Saved Plan or run.yml?

Suppose you want the same check on `application-one` and `application-two`.

| Choose | Source and targets | First action that changes state |
| --- | --- | --- |
| [Saved Shared Plan](development/SHARED_PLANS.md#plan-templates-not-goon-templates) | `oh-goon shared-plan` lists, creates and updates saved Plans. Use the UI or service to preview one saved `plan.yml` on both repositories and launch it. | Creating or saving writes local configuration. Preview is read-only. Only a separate Run request can start work. |
| [CLI workflow with two roots](../templates/README.md#one-plan-over-several-applications) | Repeat `--repository` on `oh-goon init` for one catalog, file or Git Plan. `run.yml` selects that Plan and records both paths under `target.repositories`. | Initialization can register the exact Git roots and writes the workflow and lock. `oh-goon run ./workflow` submits it. |

Neither choice merges the repositories’ own Goons. Repository Goons, Agent
workflows and repair workflows each require a single root. Repeating a root as
`--repository ./application-one --repository ./application-one` fails
initialization. No reduced workflow runs. After a successful submission, use
`oh-goon runs tape RUN_ID --json` with the returned `fleet_run_id`. Check
that the `repository` entries under `repositories` match both selected roots.

## 5. Use the everyday browser drill-down

- **Overview** — start broad, then drill into the exact repository/Run population behind an observed execution aggregate. Dependency evidence coverage is shown compactly as current complete snapshots versus repositories needing current evidence.
- **Repositories** — see managed repositories, run one repository's own CI/CD, or open that repository's observed dependency evidence.
- **Dependencies** — search observed packages, narrow by version/evidence/advisory facts, inspect why a repository matched, then **Select all matching** to freeze the complete server-side result as explicit repository IDs. **Absent from lock** and **No current dependency evidence** are also clickable server-owned populations; use the latter to select repositories for an explicit `python/dependency-inventory` Shared Plan when evidence needs refreshing.
- **Runs → New shared run** — choose one saved Plan and explicit repositories. The backend must accept every target before execution. A dependency selection can preload the exact frozen IDs without creating a dependency-specific execution path.
- **Schedules** — choose one or more repositories, one saved Plan and a familiar frequency; each occurrence exposes independent repository Runs that open in Game Tape.
- **Runs** — opens as history without implicitly selecting the latest Run. Select the exact Run you want to review, then use **Overview → Timeline → Logs** and deeper Game Tape views as needed.
- **Scout** — inspect read-only workload/resource evidence; Scout never selects or executes dependency maintenance.

Settings and Help are utility controls. Recovery is reached from canonical failure guidance, and Recovery/Tools become top-level navigation in **Advanced** experience. Manual Verify, security, migration and command recipes remain Advanced work rather than the normal first-run path.

## CLI workflows

The CLI uses the same Python implementation as the GUI. After
`make backend-install` or `make init`, run it from the repository root:

```bash
uv run --offline --frozen --no-sync --project backend oh-goon --help
```

Use that prefix for the `oh-goon` examples below. The optional `make cli-install`
target builds a standard wheel and requires the release owner's built UI. Source
CLI setup uses `make backend-install`. For contributor browser acceptance,
prepare browser engines separately after normal setup:

```bash
make browser-setup
# If preflight reports missing host libraries, install them explicitly (may require sudo/root):
make browser-system-deps
make browser-preflight
```

Useful advanced commands:

```bash
uv run --offline --frozen --no-sync --project backend oh-goon doctor
uv run --offline --frozen --no-sync --project backend oh-goon local-state check        # read-only schema/integrity
uv run --offline --frozen --no-sync --project backend oh-goon local-state prelaunch-check  # adds write/lock/storage proof
uv run --offline --frozen --no-sync --project backend oh-goon local-state path
make architecture
```

### Select one workflow configuration

Initialize a trusted local project and run the generated workflow:

```bash
oh-goon init --template python/quality --repository /absolute/path/to/project --no-input
oh-goon run ./workflow --no-input
```

Initialization validates inputs, registers only the selected exact Git root if
needed, and publishes `run.yml` and its first canonical lock together. `--output`
defaults to `workflow`; an existing destination is refused. `--kind` defaults to
`plan`, while `--kind goon` selects a single Goon explicitly.
If interruption prevents the caller receiving the publication receipt, the
response reports publication as unverified. Inspect the destination and retained
registration facts before retrying; absence of a return value is not rollback.

For `python/quality`, the project needs `pyproject.toml` and native `uv.lock`;
its selected dependency group supplies Ruff, pytest and the chosen type checker.
Defaults select project `.`, group `dev` and Pyright. Supply caller choices at
initialization, for example `--input project=backend --input typechecker=ty`.
Prepare that project with native uv as usual. Ordinary verification uses trusted
local execution; strict setup applies only when the workflow selects it.

The v2 `target.repository` path is relative to `run.yml`'s directory, or explicitly
absolute. Repeating init's `--repository` writes an exclusive `target.repositories`
list for one Plan over at least two distinct roots; no implicit fleet is selected.
Repository Goons and Agent/repair workflows remain singular. Each path selects
the exact registered root, including an existing registered
filesystem subject without Git. It never guesses an ancestor Git root, enrolls
siblings or treats a parent folder as the selected non-Git application.

After reviewing later source/input changes, prepare the new lock explicitly:

```bash
oh-goon workflow prepare ./workflow
oh-goon run ./workflow
```

`templates list`, `workflow inspect ./workflow`, `workflow validate ./workflow`,
`workflow preview ./workflow` and stateless `doctor` are optional diagnostics.
Inspection/validation do not register targets, write locks, start the app or execute checks. Source acquisition
requires explicit `--acquire`; preparing a fresh CI target requires explicit
`--register-target`. Run never registers, refreshes refs or repairs a lock.
Preview observes the original Fleet Step dispositions for the current target
without acquisition or native probes and reports `execution_authorized: false`.

Use [the configuration guide](development/TEMPLATE_INPUT_INSPECTION.md) for
file/repository/Git sources, typed inputs and explicit `init --draft` Agent/repair
authoring. `runs show|handoff|steps|outputs RUN_ID` reopens retained execution
facts; `runs logs RUN_ID` reports transient retention honestly. `app` owns browser
lifecycle commands. Shared Plan, Lineup and Schedule operations retain their
existing multi-repository and instance authority.

### Find and explain a previous Run

```bash
oh-goon runs list --limit 20 --json
oh-goon runs explain RUN_ID
oh-goon runs show --last --repository-id REPOSITORY_ID --plan-id PLAN_ID --json
```

The list supplies exact Run, Plan and repository identities from the selected
state root. Its `next_before_revision` continues the original admission-ordered
page through `--before-revision`; it does not sort by an inferred completion
time. `--last` requires both exact Plan and repository IDs from that history.
It never chooses a global latest Run or guesses a scope from the current
directory. A historical failed Run can be read successfully without granting
retry, repair or replay authority.

The page limit bounds returned history entries. Opening a fresh CLI process
still verifies the retained Journal before returning that page.

### Follow a detached Run

By default, `oh-goon run` stays attached. To hand a prepared workflow
to a systemd user service, run this once from the workflow directory.
It requires `systemd-run` and a working user manager. If service startup
is refused, the CLI exits without starting a foreground copy.

```bash
oh-goon run run.yml --no-input --detach --json
```

Success here means systemd accepted the service. The child still has to
admit and execute the Run. For an ordinary Run, copy the returned
`observe_command` to a second terminal using the same state root. To limit
the observation to 30 seconds, substitute the returned `fleet_run_id` for
`RUN_ID` in the following commands.

```bash
oh-goon runs timeline RUN_ID --follow --duration-seconds 30
oh-goon runs logs RUN_ID --json
oh-goon runs show RUN_ID --json
oh-goon runs steps RUN_ID --json
```

If the window ends before the ID appears, run the returned `status_command`
and `logs_command` to check the child before considering another submission.
A milestone can reuse a campaign, so its receipt may identify only the unit.
Find the actual campaign ID in the child output and use
`oh-goon runs campaign CAMPAIGN_ID --json` to locate its linked Runs.

If `runs logs` returns `UNAVAILABLE` (exit 3), use the same ID with `show`
and `steps` to check the recorded outcome. For example, a completed Run
can still show a successful Step with exit 0 after its live output expires.
If the Run is still active, keep observing. Ctrl-C stops the observer.
In the original attached terminal, Ctrl-C interrupts the Run itself.

### Request cancellation from another terminal

```bash
oh-goon runs cancel RUN_ID --json
oh-goon runs explain RUN_ID
```

Use the exact Run ID and the same selected state root. Cancellation reaches
the live managed backend that admitted that Run, using its recorded launch
generation and private local-access capability. It never selects `--last` or
starts a controller. A confirmed request preserves the original Run identity;
it does not establish that native descendants or cleanup have finished.
Inspect the original Game Tape for settlement and cleanup evidence.

A Run started by a waited `oh-goon run` has no managed control endpoint.
`CONTROL_OWNER_UNAVAILABLE` leaves it unchanged; use Ctrl-C in its original
terminal. The same refusal preserves work when the recorded backend has
stopped or changed generation. `CONTROL_REQUEST_UNCONFIRMED` means a request
may have reached the owner: inspect the Run before deciding what to do next.
The CLI does not automatically resend, adopt a worker or signal native PIDs.

A waited Run reports Ctrl-C as exit 130 and default SIGTERM as exit 143.
If a launcher left SIGINT ignored, the waited CLI restores normal Ctrl-C
handling for the duration of the wait. Explicit caller handlers and ignored
SIGTERM remain under the caller’s control.

### Decide what to do after a failed or cancelled Run

Start with `oh-goon runs explain RUN_ID`. Completion and explanation show
the first eight failed or cancelled Steps with the repository name, exit code
and recorded reason where available. `oh-goon runs steps RUN_ID --json` shows
the full Step records. The original Game Tape preserves unknown settlement
and cleanup. A recorded `retryable`
failure is advisory; it grants no replay, repair or execution authority.

| Recorded situation | Next action |
| --- | --- |
| Invalid configuration, source, target or lock | Correct the reported input. Use `workflow prepare` only when its source/lock/registration owner requires it, then explicitly start a fresh Run. |
| Failed Step with verified settlement and cleanup | Inspect completed effects, correct the problem and review the current source, targets and consent before starting a fresh Run. A failed Step does not prove that no effects occurred. |
| Successful terminal Run | Keep the original result. Any intentionally repeated work is a new admission with current source and authorization. |
| Active Run or cancellation request without final settlement | Observe the original Run and use its original owner to finish or cancel it. An acknowledgement does not establish physical quiescence. |
| Cancelled Run with verified settlement and cleanup | Review completed effects and current authorization before explicitly starting a fresh Run. |
| Restart, partial commit, unknown effects, incomplete teardown or ambiguous Journal commit | Preserve the original evidence. Inspect and settle work through its original recovery owner before deciding whether new execution is safe. |
| Lost strict executor placement | Inspect completed effects first. Placement readmission is limited by the original lifecycle and exact parent/child policy; missing native replay authority must refuse before creating a child. |
| Denied or exhausted agent repair | Inspect the original findings and obtain fresh explicit consent and limits if further repair is wanted. Previous repair consent is not inherited. |
| Missing or unavailable history | Select the correct state root and exact Run ID, and preserve unavailable evidence. Missing history does not establish that execution never happened. |

An ordinary correction followed by `oh-goon run path/to/run.yml` receives a new
Run ID and revalidates the current lock, source, target and authorization. It is
not a history replay. `runs list`, `show`, `explain` and `handoff` expose recorded
`rerun_from_run_id` and `readmitted_from_run_id` lineage; null means no such
parent was recorded, not that effects are absent or replay is permitted. Existing
history rerun/readmission APIs retain their original admission restrictions.

```bash
oh-goon runs logs RUN_ID --after 0 --json
oh-goon runs logs RUN_ID --after 0 --follow
```

JSON snapshots carry the original `next_sequence`, retained cursor and dropped
chunk count. Advance with that cursor. Text follow is available only while the
original live-output owner can serve the selected Run, and stops when it seals
or becomes unavailable. Ctrl-C stops following; it does not cancel the Run.
Buffers are process-local. A separate CLI cannot attach to another process's
buffer and reports `UNAVAILABLE` even while that Run is active; closing its
original owner also loses that transient access. Use durable `runs explain`,
`runs events` or `runs handoff` for recorded facts. `--follow --json` refuses;
JSON consumers use bounded snapshots rather than an unbounded transcript.

### JSON and shell results

Each supported `--json` invocation publishes one JSON value on stdout, including
argument/configuration refusal and interruption. Owner schemas and Run/Step
facts remain intact. `_cli.schema` is `oh-goon.cli/v1`; `_cli.exit_code` and
`_cli.exit_kind` describe the CLI invocation, separately from recorded Step exit
codes or a historical Run outcome. The reply is bounded to 1 MiB. Oversized or
invalid presentation fails with a typed error and an action to select a smaller
page or bounded handoff; it does not invent successful evidence or alter a Run.
Runtime cleanup and private reply-staging cleanup are separate `_cli` observations.
An original successful Run can remain successful while CLI cleanup is unverified
and the invocation returns nonzero. Private staging settles before the final
reply is published; exception messages and private staging paths are withheld.

| Shell exit | Meaning |
| --- | --- |
| `0` | The command or evidence read succeeded. |
| `1` | The command reported non-success; for `run`, admitted execution was non-successful. |
| `2` | Arguments, configuration, startup or presentation were refused/failed. |
| `3` | Requested Run evidence or transient output is unavailable. |
| `130` / `143` | The invocation was interrupted by SIGINT / SIGTERM. |

Progress/operator hints use stderr. JSON uses ASCII escapes independently of
terminal width, locale, color or TTY. Help embedded in JSON stays plain even
when `FORCE_COLOR` or `PYTHON_COLORS` requests terminal coloring; human help
retains the native parser's color policy. Framework diagnostics do not echo raw
exceptions, private task values or dotenv contents. The original execution
owner still applies its declared secret redaction; this is not a promise to
redact arbitrary application data deliberately published as outputs.

Basic `oh-goon doctor --json` reports native tools and selected state/config
paths without opening the operational database. `doctor --runtime --json`
explicitly observes an existing compatible runtime; it does not initialize,
repair or recover it. Guided native setup and its qualification limits are in
[Agent providers](AGENT_PROVIDERS.md#set-up-a-native-execution-profile).
