# Troubleshooting

## Start here

| If you see this error | It means | Fix |
| --- | --- | --- |
| `command not found: oh-goon` | The shell has no global CLI command. | For the source UI use `make dev`. After `make init`, run source CLI commands with `uv run --offline --frozen --no-sync --project backend oh-goon` from the repository root. |
| `standard release wheel requires generated/release/static/index.html` | A standard wheel was built before the release UI payload existed, for example through `make cli-install`. | For development use `make init` and the source CLI above. Building a distributable wheel requires the release owner's UI build. |
| `The bundled oh-goon UI is not present` | `oh-goon app start` was used from a source checkout instead of a built release. | Run `make dev` and open the exact `http://127.0.0.1:5173/#access=...` URL it prints. |
| `Startup stopped before opening the application.` | The local SQLite schema does not match the current application epoch. | Preserve the store; use its matching original runtime to settle active or unresolved ownership, then follow the cutover guidance below. A reset refuses incompatible or unresolved state. |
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

## Local database schema mismatch

Incompatible SQLite generations are refused without migration, conversion or automatic reset. Normal startup tells you the **exact configured database path**. Preserve its database, sidecars and ownership evidence; the new runtime cannot safely decide whether an older store has an unresolved writer.

Inspect without changing anything:

```bash
make local-state-check
make local-state-path
```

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

For compatible state whose ownership is fully settled, a source checkout can explicitly clear its disposable history:

```bash
make local-state-reset
```

For that same compatible, settled case in a built release, use `oh-goon local-state reset --yes` from the exact installed release. Do not use a different/global binary to bypass a refusal. Then restart through the same path: `make dev` for source or `oh-goon app start` for the built release.

The reset owner validates the selected compatible store read-only under the original SQLite gate and refuses incompatible, corrupt, active or unresolved state before deletion. A permitted reset removes only that database and its SQLite `-wal`, `-shm`, and `-journal` sidecars. Repositories, working trees, project files, retained source content and tool caches remain. The command requires `--yes`; without it, it prints the selected files and changes nothing. Confirmation cannot override unresolved ownership.

If `OH_GOON_DB` is set, the same commands use that configured path automatically.

## A repository needs attention

Use the Fleet Attention Center. Expand **Technical details** only when needed, fix the repository, then **Recheck affected**.

## A run looks stuck

Open the exact current Run and request cancellation through its original owner.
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
| Disk pressure or a failed Journal write | Stop external launchers. Restore free space without removing live state or referenced objects. Reopen the original Journal and check which decision committed before retrying. An error response alone cannot establish that the operation was absent. |
| Pi reports overflow without a compaction event | Inspect the recorded Step outcome. Short histories can end with an error without compaction. A clean process exit or a summary cannot stand in for the required structured review and verifier. |
| A scheduled branch or parallel child ID is reserved | Inspect its original Schedule or work record. Pausing a Schedule preserves the reservation. Use only its own approved release procedure. |

## Generated API files are stale

```bash
make generate
make check-generated
```


Saved League folders are kept separately in `league.yml`; resetting the disposable SQLite database does not remove them.
