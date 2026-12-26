# Run observability plan

Status: plan only. No new store, daemon, or projection framework; every
item lands in an existing owner.

## Current shape

One projection, two renderers — the timeline:

- `runs timeline` is the single entrypoint. `build_run_timeline`
  (`backend/src/oh_goon/cli_timeline.py`) produces one validated
  projection from the Game Tape step rows plus journal events;
  `render_run_timeline` (text) and `render_timeline_html` (HTML,
  `--html`/`--open`) render that same dict. `--follow` re-pages the
  journal cursor; observing never cancels or replays work.

Separate projections — the status surfaces:

- `runs show` (`_status`), `runs steps` (`_steps`), `runs campaign`
  (`_campaign`), `runs tape` (`_tape`) in
  `backend/src/oh_goon/cli_plan_run_readback.py` read FleetRunDetail,
  Game Tape, and the campaign projection independently. Mid-run they
  disagree: `show` reports `Progress: 0/1` with no current Step,
  `steps`/`tape` show `attempts: 0` and no `finished_at` until the
  OperationReport commits, and verdicts appear only after settlement.

## Gaps found (evidence)

1. **Generic rejection diagnostics.** `NATIVE_PHASE_OUTPUT_REJECTED`
   carried no reason; diagnosing the `repo/`-prefix defect required
   journal forensics. Fixed: acceptor reason is now retained in the
   diagnostic (`fleet_plan_native_steps.py`).
2. **`runs show` / `runs steps` under-report.** Fixed: `show` names the
   current Step and total elapsed; `steps` renders elapsed/limit/
   remaining (and rc/attempts when settled) from journal-derived
   `started_at`/`timeout_seconds`.
3. **Mid-run verdict invisibility.** Step observations and verdicts
   live only in the OperationReport at settlement; PASSED Steps show
   `attempts: 0, obs: 0` in tape until then. M01 partial preservation
   makes them survive cancellation, not visible earlier.
4. **Live logs unavailable for candidate Runs.** `runs logs` reads a
   process-local `GameTapeLiveOutputStore`; the worker subprocess owns
   execution, so a separate CLI process sees `UNAVAILABLE`.
5. **Raw stdout/stderr are hash-only.** `output_evidence` retains
   sha256/counts; bytes are discarded by design. Retained native
   final summaries (bounded, in observations) are the debug surface.
6. **Provider failures are bounded by design.** Evidence records
   origin/kind/stage/HTTP status only; upstream error bodies are never
   retained.

## Plan

| ID | Work | Owner | Definition of done |
| --- | --- | --- | --- |
| O01 | `runs show`/`runs steps` render from the timeline step projection fields already present (`started_at`, `timeout_seconds`, `exit_code`, `attempts`) | `cli_plan_run_readback.py` | Done (see gap 2). |
| O02 | Freeze `elapsed` for terminal Steps at their `STEP_SUCCEEDED` journal timestamp instead of counting to now until settlement | `cli_timeline.py` / step projection | PASSED Steps show their true duration mid-run; timeline and `steps` agree. |
| O03 | Durable per-Step outcome journaling: record accepted Step outcomes (verdict, observations) as journal facts at Step completion, not only in the settlement OperationReport | Settlement/journal owners (`runtime/journal.py`, `services/repository_effect_settlement.py`) | Verdicts and observations visible in `runs steps`/`runs campaign` while the Run is still active; cancellation preservation becomes a consequence, not a special path. |
| O04 | Cross-process live output: worker writes live-output batches to the shared state store the CLI already reads, or document `runs logs` as CLI-owned-Run only and point operators at `timeline --follow` | `runtime/game_tape_live_output.py`, `_application_worker.py` | `runs logs` works for candidate Runs, or the limitation is stated in the command help and docs. |
| O05 | Rejection diagnostics for adjudication/proposal carry the same bounded reason as review (verify parity) | `fleet_plan_native_steps.py`, `agent_review_execution.py` | Every `*_REJECTED` diagnostic states the acceptor's reason. |

## Internal observability audit (2026-12-26)

States and methods that exist internally but do not reach the agent
or the operator:

- **Next-Step context.** Plain Plan Steps receive only their handoff
  and the working workspace; the previous Step's accepted report and
  observations are not transported as machine-readable context.
  `review_context` is populated only by the review-repair campaign
  controller. Diff-scoped review compensates by reading the working
  tree diff, which is the change summary.
- **Native observations.** Readbacks project only the last eight
  controller context events (`event_projection_scope`); the rest is
  counted in `omitted_observations` but not surfaced. The full event
  stream is retained in the OperationReport observations.
- **StepRuntime diagnostics.** `DiagnosticEmitter` events land only
  in `diagnostics.jsonl`; they never appear in tape, campaign, or
  handoff readbacks. `retained_diagnostics` in run feedback covers
  only declared regression-feedback outputs.
- **Hashmarks evidence.** The agent receives task-evidence bundles;
  operators see only `input_identity` and `source_identity`. Bounds,
  omissions, and producer qualifications are not projected.
- **Liveness.** `project_game_tape_liveness` is surfaced only in the
  timeline header; `runs show`/`runs steps` do not carry it.
- **Supervision incidents.** `supervision_incident` outcomes commit
  as campaign `SupervisionChange` facts and are visible in campaign
  decision history, not in per-Step readbacks.
- **Provider failures.** Bounded by design (origin/kind/stage/HTTP
  status only; upstream bodies never retained).

Review scope principle: handoff-driven work reviews the handoff's
change set only (diff-scoped review); whole-repository review runs
only when explicitly requested (`agents/native-review` and the
review-repair campaign loop). Step deadlines remain Run-budget
safety limits, not review gates; duration is managed by scope, not
by cutting reviews off.

## Explicitly out of scope

- Retaining full stdout/stderr streams (hash-only is the evidence
  boundary; bounded retained summaries are the debug surface).
- Retaining upstream provider error bodies (privacy/safety boundary).
- A unified status dashboard or new event store. Timeline remains
  the single live entrypoint; `show`/`steps`/`campaign`/`tape` stay
  settlement-authoritative readbacks.
