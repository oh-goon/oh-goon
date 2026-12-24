# Verify-until-clean

`oh-goon-verify-clean` runs a check command, fixes its reported issues,
and re-runs the check from a fresh state directory until a round passes
clean. It exits 0 only on a clean round; otherwise it exits 1 after
`--max-rounds` (default 5) and prints a JSON receipt with the round
history.

```sh
oh-goon-verify-clean --workspace . --path backend/src --limit 16
```

With no `--check`, the default check is a full-sample Hashmarks
navigation profile:

```sh
hashmarks --workspace {workspace} --state-dir {state_dir} navigation-profile \
  --path <path> --limit <limit> --overlap --overlap-file-limit 4096
```

`{workspace}` and `{state_dir}` are substituted per round; each round gets
a fresh state directory so re-runs never observe cached results.

## What counts as clean

The built-in `navigation-profile` extractor reports only defects:

- `excluded-files` — any `coverage.excluded_files` entry (for example
  `parse-failed` files the runtime grammar cannot parse).
- `overlap-files-skipped` — sampled files skipped for any reason.
- `overlap-files-unscanned` — files beyond the overlap file limit.

Qualified bounds — unresolved callers, call-limit truncations, previews,
and `negative_evidence_admissible: false` — are never issues. A clean
profile admits every indexed file and scans its whole overlap sample.

## Fix step

The fix command is arbitrary. It receives the issue report JSON on stdin
and via `OH_GOON_VERIFY_CLEAN_ISSUES_FILE`. When it contains
`--prompt-file -`, it receives a rendered prompt instead. The default fix
is a native agent run:

```sh
python -m oh_goon ai --agent codex --headless --workspace <root> --prompt-file -
```

Custom checks and fixes use `--check` and `--fix` (shlex-split argv).
Built-in extractors: `navigation-profile` (coverage exclusions and
overlap omissions), `ruff-json` (`ruff check --output-format json`, one
issue per diagnostic), and `exit-code` (free-text checks such as `ty`
or `pyright`, gated on the exit status alone). Custom extractors register
in `EXTRACTORS` in
`backend/src/oh_goon/repository_tooling/verify_until_clean.py`. The loop
owns only orchestration: check authority stays with the check command,
fix authority stays with the fix command, and Hashmarks remains the sole
repository-intelligence producer.

## Experiment mode

The same loop runs long autonomous experiments where clean is not
guaranteed. Stop conditions are checked in order: **clean** (total issue
count at or below `--target-issues`, default 0), **stalled**
(`--stall-rounds` consecutive rounds without a strict total-count
improvement), **time-budget** (`--max-seconds` of wall clock), then
`--max-rounds`. The receipt always reports `termination`, `best_round`,
and `best_issues`, so an experiment that never reaches clean still
yields its best observed result. `--experiment NAME` records the
experiment name in the receipt; `--receipt PATH` writes the durable JSON
receipt. Different experiments differ only in check/fix commands,
extractor, and stop policy — the loop itself stays generic.
