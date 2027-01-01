# Getting started in the GUI

## Choose what to run

Open **Repositories** and choose **Add repository location**. Pick the
parent folder containing your Git repositories, then **Use this folder**.
This saved location is a **League folder**. Each Git root found beneath it
is a **repository** in the UI and a **Team** in the execution model.
Scanning finds files without executing them.

### Repositories

Use **Run CI/CD** on one repository to run its own work. Check the
**CI/CD file** column first.

| State | What to do |
| --- | --- |
| **Ready to run** | Review the repository’s root `goon.yml`, then press **Run CI/CD**. The backend checks the current file and requirements again before admission. |
| **No goon.yml** | Check the selected Git root and filename. A file in a subdirectory does not count. Add the root file and scan again. |
| **Invalid goon.yml** | Check the reason. Use a readable regular file, check for symlinks and rescan after edits finish. |

Only configured Teams offer **Run CI/CD**. A scan checks the entrypoint’s
presence and identity. The actual work can still fail validation at launch.

### Runs → New shared run

1. If no Plans are saved, choose **Manage Plans** here or open **Plans**. In
   **Plan Builder**, expand **Create Plan from template**, pick a template
   and choose **Create and select Plan**. Saving a Plan starts no work.
2. Open **Runs → New shared run**, choose one **Saved Plan**, check its
   inputs and select the exact repositories. The saved `plan.yml` supplies
   the work for all of them. Their root Goons are ignored, even when missing
   or invalid. Filtering the list leaves your selection intact.
3. Wait for fresh backend verification and a matching `goon.lock` preview.
   Changing the Plan, inputs or repository set invalidates the earlier check.
   Verify the count on **Run on … repositories** before pressing it.
4. A single blocked repository stops the entire selection. The button can
   still be enabled to explain the refusal. **The run did not start** opens
   the problems without executing any repository. Fix the blocker or choose
   **Remove from this run** deliberately, then check the new result and count.

To compare this selection with a two-repository CLI workflow, see
[Saved Plan or run.yml?](QUICKSTART.md#saved-plan-or-runyml).

### Find the original result

Acceptance means the Run was submitted. For repository CI/CD, choose
**Open in Runs** on **Current run**. For a Shared Run, choose **Open run**
on a repository under **Run result**. Later, open **Runs** and select the
same Run ID. Check the recorded outcome in **Game Tape**, then open the
repository and Step for details. Missing live logs do not require a second
submission.

## The primary pages

### Explore code

Choose an included repository, enter a code query and press **Explore repository**.
Choose **Show calls** on a symbol to inspect that exact occurrence and the
file's available Git history. When several symbols match in a file or the
search is truncated, the file path alone cannot select one. If the source
changes, search again before selecting a symbol. Hashmarks reports search
limits separately from one-hop call and reference limits. Unknown freshness
or an empty result cannot establish absence.
The last Git commit author is separate from the catalog owner you choose.

Review all six catalog values, request **Preview catalog**, then explicitly approve
the displayed values for that observed source. **Generate catalog** starts one
original Run. Editing the candidate or selecting new evidence revokes approval;
source drift is refused by admission. No external AI provider is selected.

Open the original Game Tape to inspect status and retained outputs. In **Outputs**,
choose the recorded retained artifact and an absolute path to a new local file,
then explicitly export it. Existing files are kept. This does not commit, push or
register anything in Backstage. Native tools retain their network authority;
this flow does not establish network-isolation qualification. Use the
[synthetic example](../examples/private-code-catalog/README.md) for demonstrations.

### Schedules

Inspect time triggers. Each Schedule owns an explicit repository target set, one Plan, and wall-clock timing; it is not a workflow composer. Each repository target becomes its own canonical Run.

### Runs

Inspect active and historical execution through the canonical Run/Game Tape evidence path.

### Tools

Special-purpose maintenance and authoring tools. Advanced mode reveals lower-level diagnostics and maintenance capabilities without changing execution semantics.

### Settings

Manage League folders saved on this computer, language, browser notifications, and Standard/Advanced experience mode. Technical diagnostics are collapsed under Advanced.

### Help

Task-oriented explanations for checks, updates, issues, results, and review preparation.

## Standard mode is intentional

Standard mode hides information that is useful for debugging the application but unnecessary for normal dependency maintenance. It does not remove safety checks or change backend behavior.

Backend state remains canonical. The UI only changes presentation and selection of repositories for the next action.

## If oh-goon starts in degraded safe mode

oh-goon may keep the UI/API available while blocking mutations if startup reconciliation or invariant proof finds unsafe durable state. Open **Recovery** or inspect **Settings → Advanced** to see the invariant codes and repair-plan guidance. Reconcile/inspect the evidence; do not delete Journal facts or force-release a lease just to clear the warning.

Once the proof is healthy, manual operations can proceed. Restart oh-goon to resume periodic Schedule evaluation after a degraded startup. This restart requirement is intentional: recovery inspection never silently restarts background mutation behavior.

## If startup says the local database is from an older epoch

Normal startup refuses an incompatible SQLite generation and prints its exact path. Preserve that state and use its matching original runtime to settle active or unresolved execution ownership. After ownership is resolved, archive the old state and schema metadata read-only, then explicitly select a fresh generation. See [schema-mismatch recovery](TROUBLESHOOTING.md#local-database-schema-mismatch); choosing a new directory or confirming reset cannot clear an unresolved writer.

Inspect from the source checkout:

```bash
make local-state-check
make local-state-path
```

For compatible state with fully settled ownership, `make local-state-reset` can explicitly clear source-checkout history. The built-release equivalent is `oh-goon local-state reset --yes` from that exact release. Reset refuses incompatible, corrupt, active or unresolved state. A permitted reset removes only the selected SQLite database and sidecars; repositories and project files remain, and saved League folders stay in `league.yml`. Restart through `make dev` or that same release's `oh-goon app start` after the selected recovery completes.


## Reusable Shared Plans

Shared Plans live in local configuration and survive restarts and operational
database resets. Use [Plans to author one](#runs--new-shared-run) and
[compare the CLI choices](QUICKSTART.md#saved-plan-or-runyml) before moving
a multi-repository workflow to the terminal.

## Select and run a workflow

For a CLI example, follow the [Standard Atomic walkthrough](../examples/standard-atomic/README.md)
or [initialize a Python workflow](QUICKSTART.md#select-one-workflow-configuration).
For Agent or repair workflows, use `init --draft`, complete the selection and
prepare it as described in [Agent Skills](AGENT_SKILLS.md). Ordinary Run
results do not certify APP, release or privileged deployment requirements.

## Inspect an admitted Fleet Run (RUN-2)

After a `run run.yml --json` returns the `fleet_run_id`, query the
existing journal/Game Tape owners without re-running the Plan:

```bash
oh-goon runs show ENROLLED_RUN_ID --json
oh-goon runs events ENROLLED_RUN_ID --after 0 --json
oh-goon runs logs ENROLLED_RUN_ID --after 0 --json
```

For the next call to `events` or `logs`, pass the original `next_sequence` as
`--after`. `events` is the durable lifecycle journal; `logs` is retained
transient output and can return `state: UNAVAILABLE`. Never interpret missing
live output as missing execution or as proof of physical containment.

## Navigate archived Steps and outputs (RUN-4)

Agents can follow the same enrolled `fleet_run_id` from RUN-1/RUN-2/RUN-3
into the original archived Game Tape and its stable repository/Step identities:

```bash
oh-goon runs tape ENROLLED_RUN_ID --json
oh-goon runs steps ENROLLED_RUN_ID --json
oh-goon runs outputs ENROLLED_RUN_ID --json
```

These views are derived exclusively from `FleetRunDetail.game_tape` through
one `runtime.runs.get` read per request. Steps retain the original `why`,
`failure`, `step_execution_id`, and `issue_focus` fields; outputs retain the
original published output/artifact and stdout/stderr **hash/size evidence**.
`runs outputs` does not retrieve raw log bytes; `runs logs` is transient and
may be `UNAVAILABLE`. Nothing here replays a Run, grants admission, or certifies
physical containment. JSON `runs tape` can be large; use `runs steps` or
`runs outputs` for focused agent inspection. These views consume recorded
execution facts; they do not reacquire or reinterpret repository intelligence.

## Resume a bounded journal event page (RUN-3)

The original journal owner can bound the durable events returned in one page.
The Plan CLI defaults to 100 events, and `--limit` accepts 1 to 100:

```bash
oh-goon runs events ENROLLED_RUN_ID --after 0 --limit 50 --json
# When has_more is true, call again with --after <next_sequence>.
```

`has_more`, `next_sequence`, and `journal_revision` all come from the same
immutable journal read cut. For a nonempty page, `next_sequence` is the last
delivered event—not the final event the journal knows about. If `has_more` is
false, this read cut is exhausted; later commits can still create new events.
The HTTP Fleet Run event endpoint also accepts optional `limit=1..100`, but
omitting it preserves the previous unbounded behavior for existing clients.
This bounds the *returned event projection*, not total journal disk/index work.
