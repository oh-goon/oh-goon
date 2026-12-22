# Math-experiment fit: modulo-maniac on Oh-Goon

Assessment of running `modulo-maniac` (exact modular arithmetic, roots and
factorization research) as Oh-Goon Plans/Goons, checked against both
repositories at the time of writing. This is a fit assessment, not a
qualification: no Run in this document establishes a mathematical result,
a native factoring result, or a performance claim.

## What modulo-maniac actually does

- **Freeze before work.** Cohort, protocol, source pins (SHA-256) and
  resource budgets are committed before a solver runs
  (`experiments/fixtures/blind_v76_protocol.json`,
  `scripts/benchmark_blind_semiprimes.py` hard-codes frozen protocol/cohort
  digests).
- **Blind, bounded children.** Solver children receive only decimal `N`
  on stdin, run as `python -I -S -B` with a scrubbed environment, one
  thread, and `RLIMIT_AS` / `RLIMIT_CPU` / file-size limits set in
  `preexec_fn` (`scripts/run_fixed_rsa2048_benchmark.py`).
- **Post-run oracle only.** The private `p/q` oracle stays outside Git,
  is read only after all children terminate, and is verified against its
  preregistered SHA-256 before factor products are considered.
- **Full denominator, write-once receipts.** Every planned method
  attempt is reported (found / bounded non-success / timeout / malformed);
  paired receipts are SHA-pinned and independently audited
  (`scripts/verify_fixed_rsa2048_run.py`,
  `scripts/compare_fixed_rsa2048_runs.py`).
- **No Python project, no hosted CI.** There is no `pyproject.toml`,
  `uv.lock` or `Makefile`; tests are stdlib `unittest`
  (`python -m unittest discover -s tests`). `experiments/requirements-crt.txt`
  is the only dependency pin. GitHub Actions are banned by policy
  (`docs/NO_GITHUB_ACTIONS_POLICY.md`).

## Hypotheses investigated

| # | Hypothesis | Verdict | Evidence |
| --- | --- | --- | --- |
| H1 | Oh-Goon can supervise the paired bounded runs as ordinary command Steps. | **Partial** | Timeout and process-group termination exist (`runtime/local_launch_supervisor.py`, `runtime/process_group.py`); Plans are linear. But `CommandPlanStep` (`core/models/fleet_plan.py`) has argv only — no stdin payload, no per-Step `RLIMIT_AS`/`RLIMIT_CPU`, no env-scrub contract. Those guarantees live inside modulo-maniac's runner. **Delegate to the runner; do not reimplement it in Oh-Goon.** |
| H2 | The shipped `python/*` Goons fit modulo-maniac tests. | **No** | `templates/goons/python/test/goon.yml` requires a `uv` project (`pyproject.toml` + `uv.lock`, dependency group). modulo-maniac has none. Use plain `run:` command Steps (no `uv:`) that invoke its `unittest` / script entry points. |
| H3 | The `agents/agentic-review-repair-loop` fits math hypothesis work. | **Partial** | Read-only native review with captured Skills fits hypothesis and claim review. The loop itself is code-repair: adjudicate → proposal → scoped write → regression → verification, requiring all reviewers `CLEAN`. Math work needs freeze-before-run, a paired denominator, post-run oracle audit and claim-scope review — none of which the loop models. A math-specific composite is needed; it is a project-owned example, not a shipped category. |
| H4 | Hashmarks evidence can carry mathematical truth. | **No** | Hashmarks owns repository-evidence identity/freshness only. Factor truth (the private oracle) is grader-only / `EvalShot` territory per `AGENTS.md`; an agent must never receive it, and Hashmarks cannot check exact division or factor products. Agent prompts may carry frozen protocol/cohort hashes and repository facts — never the oracle. |
| H5 | Local-only execution fits modulo-maniac's no-Actions policy. | **Yes** | Oh-Goon's FleetRun lifecycle is local and needs no hosted prerequisite. Running a modulo-maniac experiment through Oh-Goon adds no GitHub Actions workflow. |
| H6 | Fleet parallelism / Schedules improve experiment throughput. | **Caution** | Paired timing evidence requires one thread, the same machine and sequential arms. Parallel Fleet execution or periodic Schedules would break comparability. Use one linear Plan, one Run, sequential arms. |
| H7 | Oh-Goon Journal/Game Tape replaces modulo-maniac receipts. | **No** | Journal/Game Tape record admission, attempts and outcomes; modulo-maniac's write-once SHA-pinned receipts plus independent audit scripts remain the scientific evidence. The two complement each other; neither substitutes for the other. |

## Agentic work that needs a better fit

Implemented here as a **draft, preview-only project-owned example**
(`examples/math-experiment/`), on existing owners only — no backend
change, no shipped `math`/`research` category (unknown categories fail
catalog classification), and no copy of modulo-maniac code:

1. **Hypothesis review (read-only).** A native agent reviews the
   mathematical claim, domain, assumptions and stop criterion before any
   freeze or run, using the local `skills/hypothesis` Skill.
2. **Freeze as a Step.** An operator-supplied executable wrapper runs the
   native freeze/manifest checks (`check_crt_research.py`,
   `experiment_manifest.py`) *before* the paired run. Oh-Goon does not
   append arguments or invent the freeze semantics.
3. **Paired run as one bounded command Step.** The wrapper invokes
   modulo-maniac's own runner, which retains stdin-only-`N`, `RLIMIT_*`
   and env-scrub semantics. The Step timeout is a Plan input; the
   runner's own budgets remain authoritative.
4. **Oracle audit ordered after the run.** A separate command Step runs
   the post-run audit wrapper only after the paired run terminates.
   Ordering is the only custody mechanism the Plan expresses; the audit
   wrapper itself owns oracle access outside the repository.
5. **Claim review (read-only).** A second agent reviews the receipt
   against the frozen protocol: full denominator, exact-division checks,
   negative controls, and claim scope (bits vs decimal digits, probable
   vs certified primality, bounded non-success ≠ unfactorability).

## Backend gaps — deferred, not implemented

These were identified but **not** built, because the delegation pattern
above preserves the semantics without them:

- Per-Step stdin payload, `RLIMIT_AS`/`RLIMIT_CPU` and environment-scrub
  fields on `CommandPlanStep`.
- A first-class "read-after-termination, outside-workspace" oracle
  custody step kind.
- A math acceptance profile with freeze/denominator/oracle rules.
- **Scoped agent evidence capture for large repositories (implemented).**
  Agent source capture previously required the evidence tree to equal
  the native workspace and rejected closures over
  `MAX_SOURCE_ENTRIES = 4096` (`core/models/agent_source.py`), so
  `workflow prepare` of the full draft failed on modulo-maniac's
  4,459 non-`.git` files. The capture now accepts a contained
  subdirectory of the native workspace as the evidence scope, with
  three guards: (1) the scope must be contained in the workspace
  (outside scopes are refused before any read); (2) a names-only,
  fd-anchored, bounded blind scan proves the *rest* of the workspace
  contains no grader-only or live dotenv paths, preserving the
  blind-workspace guarantee that whole-tree capture used to give;
  (3) the capture budget applies to the selected scope only.
  Native occurrences may use different contained scopes (each is
  bound to the one explicit workspace); non-native occurrences still
  share one candidate repository reference. Read-only native reviews
  additionally require a `codex_service` (isolated) profile, not a
  local login. Verified: the full two-Goon, five-occurrence draft
  prepares and writes `goon.lock` against a registered modulo-maniac
  clone with `experiments/` and `reports/` evidence scopes. No Run
  was executed; native execution against a real model remains
  unqualified.

Adding any of these requires a separately admitted design with focused
negative proof (e.g. an agent-visible oracle must fail before work).
Until then, treat the absence as `INCOMPLETE`, not as a reason to
weaken modulo-maniac's own runner.

## Non-goals

- Do not move modulo-maniac scripts, fixtures or receipts into Oh-Goon.
- Do not let an agent run a solver, see the oracle, or claim a speedup
  from three samples.
- Do not add a shipped `math`/`research` catalog category or a second
  scheduler/selector for experiments.
- Do not introduce a `pyproject.toml`/`uv.lock` into modulo-maniac just
  to satisfy `python/*` Goons.
