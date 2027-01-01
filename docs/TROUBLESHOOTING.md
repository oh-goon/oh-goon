# Troubleshooting

## Start here

| If you see this error | It means | Fix |
| --- | --- | --- |
| `command not found: oh-goon` | The shell has no global CLI command. | Follow [CLI-only setup](../README.md#cli-first--no-frontend-setup). From outside the checkout, use the [absolute uv project path](../examples/standard-atomic/README.md) to run the prepared CLI. |
| `standard release wheel requires generated/release/static/index.html` | A standard wheel was built before the release UI payload existed, for example through `make cli-install`. | For development use `make init` and the source CLI above. Building a distributable wheel requires the release owner's UI build. |
| `The bundled oh-goon UI is not present` | `oh-goon app start` was used from a source checkout instead of a built release. | Run `make dev` and open the exact `http://127.0.0.1:5173/#access=...` URL it prints. |
| `Startup stopped before opening the application.` | Check the accompanying local state and SQLite diagnostics. An incompatible or damaged database and a failed write or lock probe both stop startup. | [Check the selected database and storage](#check-startup-storage). Preserve incompatible or unresolved state for [recovery](#local-database-schema-mismatch). |
| `uv` missing or environment validation fails | The source toolchain, committed dependency authority, or materialized local environment is not healthy. | Install the source prerequisites listed in [Quickstart](QUICKSTART.md), then run `make init`. After initialization, use `make diagnostic-system-check` to inspect the environment. |
| Hashmarks import or locked wheel download fails | The required Hashmarks dependency was not materialized successfully in the project environment. | Inspect the native uv failure and rerun `make init` after fixing access or configuration. A host-installed package, test substitute, or local identity fallback is not the required locked dependency. |

For source development, the normal startup path remains:

```bash
make init   # fresh or existing checkout; native uv/npm materialize committed locks
make dev
```

Open the exact `http://127.0.0.1:5173/#access=...` URL printed by `make dev`. Use `make diagnostic-system-check` only when you need diagnostics. `oh-goon app start` is for built releases.

## Managed authentication and native configuration

[Identify who owns the connection](AGENT_PROVIDERS.md#which-setup-do-i-need).
For a native login, check access in the selected CLI. For a managed connection,
use `oh-goon agent providers list --config managed-providers.json --json` and
`oh-goon agent warmup --config managed-providers.json --json` with the same
catalog used at setup. Compare the selected profile, model, provider and
credential reference locally. Warmup cannot confirm provider acceptance.

- `OPENCODE_SELECTION_REQUIRED` means setup needs a clear choice. Check for
  competing user configurations or overrides. Follow [managed OpenCode model
  selection](AGENT_PROVIDERS.md#managed-opencode-model-selection) to select
  one approved `--inference-profile` explicitly.
- A provider HTTP 401 means authentication was refused. Confirm the selected
  endpoint and have the credential owner check access without printing keys,
  native login files or upstream error bodies. A saved CLI session cannot
  authenticate the managed broker.

Only perform the [direct connection test](AGENT_PROVIDERS.md#explicit-managed-connection)
if the prompt and cost are approved. Preserve an interrupted Run's recorded
facts separately. A later successful request cannot settle its unknown outcome.

## Verification availability

An HTTP 404 for a locked wheel is a distribution availability problem.
Check the precise release and asset with the producer. Keep the existing
lock and any valid prepared environment intact. A warm installation can
exercise that environment while clean installation remains unverified.
If `make check` stops during selection, record selection as incomplete.
Use the original verification owner with the intended base when resuming.
Avoid inferring a test pass from an empty or interrupted selection.

## Check startup storage

Use the same environment and launcher as the failed startup. If set,
`OH_GOON_DB` selects the database. Compare its reported path with the
one printed at startup before taking action.

| Check | Source checkout | Built release |
| --- | --- | --- |
| Show the path | `make local-state-path` | `oh-goon local-state path` |
| Inspect schema and integrity read-only | `make local-state-check` | `oh-goon local-state check` |
| Separately probe SQLite writes and locking | `make local-state-prelaunch-check` | `oh-goon local-state prelaunch-check` |

- If inspection shows an incompatible schema or damage, or if any writer
  remains unresolved, keep the database and sidecars together. Follow the
  [recovery instructions](#local-database-schema-mismatch).
- If inspection succeeds but the write/lock proof fails, read the reported
  reason. Check [disk space](#disk-pressure-and-retained-run-data), directory
  permissions and filesystem locking. Let any active writer settle through
  its original runtime. Correct the cause and repeat the prelaunch check
  before restarting. The probe tests a write lock on the existing database
  or uses a temporary sibling if the database is absent.

## Local database schema mismatch

Preserve the selected database, its SQLite sidecars and ownership evidence.
An incompatible runtime cannot establish whether an older writer is still active.

`oh-goon doctor --json` remains available when the database is missing, corrupt,
incompatible or not writable. It lists the selected DB, League, provider and
application-state paths and native tool facts without opening that database or
reading private configuration bodies. `oh-goon doctor --runtime --json` is a
separate observation of existing state: a `STATE_*` refusal preserves the store,
and a successful observation uses the original runtime health findings. Neither
doctor command authorizes reset, repair or recovery. Native version probes have
a five-second deadline and bounded output. A stalled/noisy tool or undecodable
version output is reported as broken, while the other tool facts, selected paths
and original state diagnosis remain available.

Stop new admission and use the matching original runtime's lifecycle/recovery owners to settle active Runs, incomplete campaigns, leases, workspace owners and uncertain effects. If any ownership remains unresolved, cutover stays blocked. After resolution, preserve the old state and schema metadata read-only outside the active state directory, then explicitly select a fresh generation. See the [execution-state cutover contract](development/AGENT_RUNTIME_OWNERS.md#execution-state-cutover-and-recovery).

**Destructive reset** deletes the selected database and its history.
Use it only if the database is compatible, all ownership has settled and
you explicitly intend to discard that history. In a source checkout,
the following command supplies confirmation automatically.

```bash
make local-state-reset
```

For that same compatible, settled case in a built release, use `oh-goon local-state reset --yes` from the exact installed release. Do not use a different/global binary to bypass a refusal. Then restart through the same path: `make dev` for source or `oh-goon app start` for the built release.

The reset owner validates the selected compatible store read-only under the original SQLite gate and refuses incompatible, corrupt, active or unresolved state before deletion. A permitted reset removes only that database and its SQLite `-wal`, `-shm`, and `-journal` sidecars. Repositories, working trees, project files, retained source content and tool caches remain. The command requires `--yes`; without it, it prints the selected files and changes nothing. Confirmation cannot override unresolved ownership.

## A repository needs attention

Use the Fleet Attention Center. Expand **Technical details** only when needed, fix the repository, then **Recheck affected**.

## A run looks stuck

Start by [following the original Run](QUICKSTART.md#follow-a-detached-run).
Check the timeline and recorded Steps before intervening. If a detached
child has yet to record the Run, check its unit status and journal first.
Missing live output alone gives no reason to repeat the work.

If work must stop, [request cancellation](QUICKSTART.md#request-cancellation-from-another-terminal)
through the original owner.
Inspect the recorded cancellation, process cleanup and terminal outcome;
accepting the request does not itself prove quiescence or lease release. The
original lifecycle settles owned work and its exact lease. Unproven cleanup or
unknown external effects remain unresolved for the existing recovery owner;
do not force-release a lease, kill a guessed PID or repeat the workload.

For contributor diagnosis:

```bash
uv run --locked --project backend oh-goon dev explain-run <run-id>
make architecture
```

For CLI readback, start with `oh-goon runs list`, then use
`oh-goon runs explain RUN_ID`. Exact scoped `--last` requires both Plan and
repository identities from that list in the selected state root. `runs logs`
exit `3` means its requested transient evidence is unavailable, not that the
historical Run failed. `runs handoff RUN_ID --json` retains durable outcome,
uncertainty and safe navigation facts. Stopping text log follow with Ctrl-C is
read-only and does not request Run cancellation.

## Supervised repair stopped

Read `oh-goon runs supervision status --json` in the affected runtime, then
`oh-goon runs campaign CAMPAIGN_ID --operator-only --json`. Keep the same
database, sidecars and evidence. Reading these views never starts a Run.

| Observation | Operator action |
| --- | --- |
| `disabled`, `supervision_disabled` or `CAMPAIGN_SUPERVISION_STOPPED` | Stop automatic relaunches, inspect the recorded reason, drain or cancel the original worker and follow the [reapproval procedure](AGENT_PROVIDERS.md#roll-out-supervised-repair-and-return-to-manual-operation). Old campaigns remain stopped after reapproval. |
| The controller died during verification | Inspect `runs repair-recovery CAMPAIGN_ID --json`. A surviving claimed worker keeps its lease. Let it finish and recover only through the identical approved invocation. Never start a second verifier to substitute for a missing receipt. |
| Missing retained output, expired approval or an unclear apply result | Inspect the original Run and current candidate. A digest alone cannot restore the diagnostic. Preserve the affected evidence and require a fresh reviewed selection when recovery is blocked. |
| Disk pressure or a failed Journal write | Stop external launchers. [Check disk pressure](#disk-pressure-and-retained-run-data) and restore free space without removing live state or referenced objects. Reopen the original Journal and check which decision committed before retrying. An error response alone cannot establish that the operation was absent. |
| Pi reports overflow without a compaction event | Inspect the recorded Step outcome. Short histories can end with an error without compaction. A clean process exit or a summary cannot stand in for the required structured review and verifier. |
| A scheduled branch or parallel child ID is reserved | Inspect its original Schedule or work record. Pausing a Schedule preserves the reservation. Use only its own approved release procedure. |

## Disk pressure and retained Run data

Start with `oh-goon storage status`. Check free space and pressure, then
read the cleanup owner for each class. To locate large paths, run
`oh-goon storage status --measure` (source shortcut `make storage-status`).
A missing path shows `Usage: absent`. An unreadable directory fails the
measurement. Check access and retry after writers settle. Sizes are logical
and can overlap. For example, retained content includes its staging subtree.
Adding those figures would double-count data and overstate potential savings.

Suppose two Runs use a folder saved in `league.yml`. The folder setting and
both Runs’ SQLite history persist. A source artifact referenced by either Run
stays protected. While the second Run is active, its lease can block
cleanup before anything is removed. Once execution is idle, the owner can
reclaim settled scratch. If only referenced data remains, pruning can free
zero bytes.

`oh-goon storage prune` refuses without confirmation (exit 2).
**`make storage-prune` supplies `--yes` and can delete data.** Confirm only
after reviewing the [retention rules](development/LOCAL_STORAGE_LIFECYCLE.md).
Owners can remove eligible scratch, excess completed logs and unreachable
objects. They preserve settings, durable history and unclassified data.

Read the Run and certification workspace counts even on exit 0. For example,
one **removed** and one **refused** means the owner reclaimed one workspace
and kept the other because it could not establish safe disposal.
**Cleanup-incomplete** means removal could not be confirmed. Preserve
unresolved workspaces for their owner. For startup errors, follow the
[startup checks](#check-startup-storage). Database reset is a separate
destructive operation.

## Generated API files are stale

```bash
make generate
make check-generated
```


Saved League folders are kept separately in `league.yml`; resetting the disposable SQLite database does not remove them.
