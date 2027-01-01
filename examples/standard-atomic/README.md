# Standard Atomic workflow

Classification: runnable-with-prerequisites

Run one trusted shell Step and reopen its result. The workload needs Git
and `sh` only. The copy commands below use Bash and sed on Linux or WSL.
Follow [CLI-only setup](../../README.md#cli-first--no-frontend-setup)
first. Start in the Oh-Goon checkout and keep this shell open. If using a
built release, replace `uv run --offline --frozen --no-sync --project "$src/backend" oh-goon`
with `oh-goon` in the commands below.

## Copy the workload

Use a fresh Git root outside the checkout. The substitution replaces
`REPOSITORY_PATH` with `.` in [run.yml](run.yml), so `target.repository`
means the directory containing the copied file. Its `repository-goon` source
selects that root’s [goon.yml](goon.yml), which runs `sh scripts/hello.sh`.

```bash
src=$(pwd -P)
work=$(mktemp -d) || exit 1
cp -R "$src/examples/standard-atomic/." "$work/" || exit 1
cd "$work" || exit 1
git init -q .
sed -i 's/REPOSITORY_PATH/./' run.yml
```

## Inspect, then prepare

The absolute `--project` path keeps uv pointed at the prepared CLI. Inspect
shows the workflow and its inputs without registering the target, creating a
lock or running the Step.

```bash
uv run --offline --frozen --no-sync --project "$src/backend" oh-goon workflow inspect ./run.yml --json
```

The example ships without `goon.lock`. Run requires a matching lock and a
registered target. Preparation explicitly registers this exact Git root if
needed and writes the lock, pinning the resolved work and selection to this
Oh-Goon version. Prepare again after changing the definition or upgrading.
Validation checks the prepared selection without executing it.

```bash
uv run --offline --frozen --no-sync --project "$src/backend" oh-goon workflow prepare ./run.yml --register-target --no-input
uv run --offline --frozen --no-sync --project "$src/backend" oh-goon workflow validate ./run.yml --json
```

## Run once and check the same ID

```bash
uv run --offline --frozen --no-sync --project "$src/backend" oh-goon run ./run.yml --no-input --json
```

The attached command waits for completion. Look for `status: COMPLETED` and
`outcome: SUCCESS`. Replace `RUN_ID` below with the returned `fleet_run_id`.

```bash
uv run --offline --frozen --no-sync --project "$src/backend" oh-goon runs tape RUN_ID --json
```

Match the ID and check Game Tape’s `status: PASSED`. The only Step, `hello`,
should be `PASSED` with `repositories[0].steps[0].attempts[0].returncode` equal
to `0`. The [script](scripts/hello.sh) prints `oh-goon-atomic-ok`. Live logs
can be `UNAVAILABLE` after completion. The recorded result still works without
raw stdout or a second Run.

## Contributor checks

From the Oh-Goon source checkout, the native integration checks copy these
actual files and cover subprocess success, nonzero exit, cancellation, timeout
and changed Goon definitions.

```sh
uv run --project backend --offline --frozen --no-sync pytest -q backend/tests/integration/test_exec01_standard_atomic_linux.py
```

The separate [canonical example regression](../../backend/tests/integration/services/test_example_workflows.py)
uses the relative target and `workflow prepare ./run.yml --register-target`.
It follows the installed CLI through locking, Fleet completion and durable
Game Tape readback. The direct Step tests cover the child process. Neither
path establishes privileged containment or APP certification.
