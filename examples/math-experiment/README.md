# Math experiment (modulo-maniac)

Classification: preview-only fixture (draft)

A project-owned, linear Plan that fits a modulo-maniac paired math
experiment onto existing Oh-Goon owners: read-only native hypothesis
review, a freeze Step, one bounded paired-run Step, a post-run
oracle-audit Step, and read-only claim review. It is a draft for
inspection and validation, not a completed Run and not a mathematical
result. See the
[fit assessment](../../docs/development/MATH_EXPERIMENT_FIT.md).

## Shape: two Goons, not five

Only two Goons exist — `math/review` (agent) and `math/command`
(command) — each imported multiple times with per-occurrence `with:`
bindings. The five phases differ only in evidence scope, Skill, and
wrapper path, so five near-identical Goon files would duplicate
logic, not responsibility. This matches the shipped
`agents/agentic-review-repair-loop`, which reuses `agents/review`
four times. Every Goon still has exactly `goon.yml` + `README.md`,
per the package rule; there is no inheritance or macro system to
share logic across Goons, so reuse happens through import bindings.

## Long-running problems: what this does and does not fit

This draft fits **bounded** paired experiments whose budgets live in
the native runner. It does not fit unbounded long-running searches
as-is:

- `run:` Steps deliberately use the backend default timeout — the
  authoring surface rejects per-Step `timeout_seconds` — so a Run
  longer than the default must budget and checkpoint inside the
  wrapper, and retain its own receipts.
- There is no resume: an interrupted Run does not silently restart
  work; a new Run re-executes the whole Plan. Checkpoint/resume
  belongs to the modulo-maniac runner (write-once receipts,
  predeclared budgets), not to this Plan.
- Agent review is one-shot per phase, with no attempt memory or
  loop; hypothesis iteration across days is a sequence of separate
  Runs, not a campaign.

If long-running search needs first-class support, that is a backend
design (authoring timeouts, checkpointed attempts), not more Goon
files.

## Why this shape

modulo-maniac's custody rules live inside its own runners: solver
children get only decimal `N` on stdin, run `python -I -S -B` with a
scrubbed environment, one thread, and `RLIMIT_AS`/`RLIMIT_CPU`
limits. Oh-Goon's `CommandPlanStep` models argv, timeout and
process-group supervision only, so the three command occurrences delegate
to operator-supplied executable wrappers around the native runners
instead of reimplementing those limits. There is no `uv:` environment:
modulo-maniac has no `pyproject.toml` or `uv.lock`, so the shipped
`python/*` Goons do not apply.

Ordering is the custody mechanism: the `oracle-audit` occurrence of
`math/command` is imported after the `paired-run` occurrence, and no
agent Step touches the oracle. The
Plan is deliberately sequential — one Run, one machine, one thread
per arm — because paired timing evidence is not comparable under
Fleet parallelism or Schedules.

## Prerequisites

- An initialized Oh-Goon installation and a registered modulo-maniac
  target repository.
- An installed native agent with an explicit compatible profile
  (the draft `run.yml` selects `codex` / `codex-service`).
- Three executable wrappers in the target repository, invoked
  directly with no appended arguments:
  - `scripts/oh-goon-freeze` — freeze checks
    (`check_crt_research.py`, `experiment_manifest.py`).
  - `scripts/oh-goon-paired-run` — the native paired runner, with
    its own preregistered budgets.
  - `scripts/oh-goon-oracle-audit` — post-run audit reading the
    private oracle outside Git.

## Inspect and validate (no model, no solver)

```sh
oh-goon workflow inspect ./run.yml --json
oh-goon workflow validate ./run.yml
```

Inspection and validation are read-only: they do not register the
target, prepare a lock, contact a model, or run a solver. The draft
is `NOT_READY` until `target.repository`, the agent profile and the
three wrapper paths are replaced with real selections, then prepared
explicitly with `oh-goon workflow prepare ./run.yml`.

Verification performed for this draft, in an isolated state
directory against a local clone of modulo-maniac with its existing
scripts as stand-in wrappers:

- `workflow inspect` and `workflow validate` pass for the full
  two-Goon, five-occurrence plan.
- `workflow prepare --register-target` writes `goon.lock`. The two
  agent Goons capture **scoped evidence** (`experiments/` and
  `reports/`), which is what makes prepare possible: whole-tree
  capture exceeds the 4,096-entry budget on modulo-maniac's 4,459
  files. A names-only blind scan still proves the rest of the native
  workspace contains no grader-only or live dotenv paths.
- Read-only native review requires a `codex_service` (isolated)
  profile; a local-login profile is refused at resolution.

No model or solver was run, and no Run was admitted. The draft is
`NOT_READY` until the three wrapper paths, target and profile are
real selections.

Note: `acceptance` belongs only in `agent.acceptance`; duplicating
it under `inputs:` is rejected by `RunAgentSelection`. Evidence
scopes are Plan literals (`with: repo: local:modulo-maniac/...`),
not caller inputs, so the scope is part of the reviewed Plan.

## What a real Run would retain

Admission, Step attempts, timeouts and terminal outcomes in the
Journal and Game Tape — alongside, not instead of, modulo-maniac's
write-once SHA-pinned receipts and independent audit scripts. A
model's claim is never verification proof.
