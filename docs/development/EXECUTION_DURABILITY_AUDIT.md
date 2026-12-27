# Execution durability audit (LOOP067–085)

This is a historical audit of the earlier experiment. Its command examples
and acceptance observations predate the unified Run flow. Use the
[current execution owner map](AGENT_RUNTIME_OWNERS.md#current-execution-path),
[supervision](EXECUTION_SUPERVISOR.md) and
[milestone contract](IMPLEMENTATION_PLAN_ARTIFACT.md) for current behavior.

## Supported by existing owners

| Requirement | Owner | Evidence |
| --- | --- | --- |
| Process-tree custody | `runtime/process_group.py`, `runtime/local_launch_supervisor.py` | Process-group/session quiescence before settlement |
| Orphan settlement | `runtime/process_group.py`, execution supervisor | `DESCENDANTS_QUIESCENT` journal events |
| Stalled-work detection | `AgentGoalPolicy` + campaign driver | `max_stalled_attempts`, `max_seconds_without_progress` |
| Protected paths | `AgentGoalPolicy.protected_paths`, bubblewrap isolation | Live-checkout protected paths; goal-enforced exclusions |
| Campaign checkpoints | `AgentCampaignRecord` / campaign journal | Revisioned durable records; `runs campaign` readback |
| Structured failure evidence | Game Tape failure fingerprint, `runs explain` | Exit code, reason code, attempt, evidence stream identity |
| Timeout diagnostic retention | Game Tape step projection | Timeout recorded as FAILED with exit 124; bounded retained streams |
| Host interruption recovery | Journal + recovery owners (`dev reconcile-effect`, repair recovery) | Durable checkpoint recovery; uncertain effects reconciled |
| Observer independence | `runs timeline --follow` | Observer is disposable; Ctrl-C exits without cancellation |
| Baseline before repair | Campaign phase order | Review phases precede repair; verify precedes fix in the loop |

## Partially supported

| Requirement | Gap |
| --- | --- |
| Preflight inside isolation | `doctor --all` probes host tools and state compatibility, but does not execute inside the isolation policy. State writability is now probed (`state.writable`); tool availability inside the sandbox is not yet established. |
| Separate diagnostic/repair budgets | `AgentRepairBudget` has one campaign timeout and one step timeout; phases do not carry separate investigation/planning/implementation limits. |
| Root-cause acceptance before repair | Failure fingerprints exist, but there is no structured "confirmed cause" gate between diagnosis and repair authorization. |
| Meaningful-progress observation | Stalled detection exists (attempts/time without progress); per-phase progress evidence is not surfaced in the timeline. |

## Genuinely missing (fixed here)

| Requirement | Fix |
| --- | --- |
| Nested deadline compatibility | `AgentRepairBudget` now rejects `step_timeout_seconds > timeout_seconds` at validation. |
| State writability preflight | `doctor --all` reports `state.writable` and requires it for `ready`. |

## Implemented since this audit

- Outer deadline binds in-flight iterations: `cli_loop` caps each
  `_run_once` by `min(remaining_inner, remaining_outer)`.
- In-isolation prerequisite preflight: the existing Bubblewrap
  namespace preflight is extended with a request-derived probe
  (working directory, absolute executable, write capability when
  not read-only) executed inside the prepared namespace; failure
  is a preflight refusal, not a workload failure.
- Structured diagnosis contract (`core/models/diagnosis.py`):
  `DiagnosisRecord` with strict disposition rules, plus the
  controller gate `diagnosis_authorizes_repair` requiring a
  confirmed, failure-bound, in-scope diagnosis.
- Separate diagnostic budget: `AgentRepairBudget.diagnostic_budget_seconds`
  is validated statically against the campaign deadline together
  with the step timeout and both reserves.

## Detached campaign ownership

- `oh-goon loop verify --detach` admits the loop under a named
  `systemd --user` unit (`oh-goon-loop-<digest>`, `Restart=no`)
  and returns immediately with status/log reconnect commands.
  Admission is fail-closed: without `systemd-run` it refuses
  rather than running foreground. The child runs the same
  command without `--detach`; configuration pre-validation still
  happens in the launching terminal (fail-fast), then custody
  transfers to the service manager.
- Mechanism qualified live: a `systemd-run --user` unit ran
  independently of the launching shell and its journal retained
  start/end output after completion. A live `--detach` Run proof
  against a prepared target remains unverified; the shipped
  example's unregistered target rejects at pre-validation.
- The interrupted `self verify` process survived terminal
  closure on its own; its final result is still pending under
  its 900s wrapper timeout.
- End-to-end qualification (2026-12-24, durable state under
  `~/durability-proof`, no `/tmp`): a disposable registered Git
  repository with a deterministic 10s-per-step Plan passed
  foreground (`fleet-31248cd1…`, 29.4s) and detached
  (`fleet-286eff79…`, 27.9s). The launching subshell was killed
  3s after admission; the `systemd --user` unit continued and
  completed `pass`. A fresh observer reconnected via
  `runs timeline` (COMPLETED, both steps PASSED), `--chain`
  (one iteration; fixed an empty-lineage chain-walk defect
  found by this proof), and `--html`. Detached `--json`
  admission emits one JSON value. Environment forwarding is an
  explicit allowlist; unit collisions and missing `systemd-run`
  fail closed.
- Worker termination (2026-12-24, same fixture, `sleep 45`
  workload): SIGKILL of the `oh-goon run` process left no
  orphaned descendants (namespace `die-with-parent` custody),
  produced no false success and no duplicate Run; the loop
  stopped incomplete. Defect found: the interrupted Run
  (`fleet-a7b0e96a…`) remains `IN_PROGRESS` — no existing owner
  reconciles a killed Run to a settled outcome. The loop driver
  now classifies signal deaths as `worker_interrupted` instead
  of `admission_rejected`; Run-level reconciliation is still
  open.
- Durable evidence: with the workflow source removed entirely,
  `runs timeline` and `runs list` still read the completed Run
  from durable state alone.
- Isolation preflight: a missing absolute executable now has
  regression proof that the prerequisite probe refuses before
  any workload launch.
- `self verify --json` previously always failed with
  `CLI_OUTPUT_INVALID` because human progress lines shared
  stdout with the one-JSON-value presentation contract. Fixed:
  progress goes to stderr under `--json`, one summary value on
  stdout. A full `self verify` execution re-run is still
  pending (the Plan itself was never reached by this defect's
  presentation layer, but its outcome was unrecorded).
- Still unverified: logout survival, host reboot recovery,
  interrupted-Run reconciliation, OpenCode termination
  mid-campaign, and independent review. The historical
  verify-all outcome remains `stop_incomplete / bound_scope_changed`.

## Execution liveness and milestones (2026-12-25)

- M1 audit: Runs carry no owner PID; Step process events carry
  `pid` + `process_identity` (`boot_id:start_ticks`). Run
  settlement still requires `FleetRunLifecycle` custody proof.
- M2 detection: `oh-goon runs liveness` audits non-terminal
  Runs by identity-safe process liveness of the last journal
  event — `owner_alive`, `owner_dead` (exit 2), or
  `unverifiable` (never reported healthy). It is read-only and
  never terminalizes. Live proof: the SIGKILLed
  `fleet-a7b0e96a…` is detected as `owner_dead`. Settlement of
  abandoned Runs remains open pending custody-proof recovery.
- M6: `PlanPhase` now requires `owner` and `verification`, with
  optional `scope`, `non_scope`, and `stop_conditions`;
  dependencies must name earlier phases only. Plans without
  measurable acceptance are rejected at validation.

## Liveness milestones M2a–M3 (2026-12-25)

- M2a: liveness now distinguishes Step-process evidence from
  Run ownership. Completed Steps classify as `between_steps`;
  only a dead process on `PROCESS_STARTED`/`TERMINATION_REQUESTED`
  escalates as `step_owner_lost`.
- M2b: `RUN_STARTED` now records the Run owner's `owner_pid` and
  `owner_process_identity`. Liveness checks owner identity first
  (`run_owner_active` / `run_owner_lost`), falling back to Step
  evidence only for pre-identity Runs. Live-qualified on a fresh
  state.
- M3: the custody-proof recovery owner (`EffectRecoveryService`)
  already terminalizes dead workers after quiescence checks;
  it was only invoked on graceful shutdown. `oh-goon runs
  reconcile <id>` now exposes it as an explicit operator action.
  Live-qualified: the SIGKILLed `fleet-a7b0e96a…` settled to
  `FAILED` with journal sequence `RECONCILIATION_STARTED →
  PROCESS_STATE_UNKNOWN → OUTPUT_QUARANTINED →
  DESCENDANTS_QUIESCENT → RUN_FAILED → RECONCILIATION_COMPLETED`.
  No terminal outcome was manufactured; the Run is recorded as
  failed, not succeeded.

## Phases 1–5 progress (2026-12-25)

- Phase 1: M4a startup discovery (owner-identity), M4c/M4e
  (live-custody refusal, terminal idempotency), M4f (zombie →
  effect quarantine → reconcile + acknowledge unblocks
  admission), M5a/M5b/M5c (startup recovery, durable evidence,
  chain consistency). M4d periodic detection deferred:
  detection is available at any runtime build and at startup;
  custody-sensitive recovery stays explicit.
- Phase 2: Game Tape liveness projection (`core/game_tape_liveness.py`)
  is the canonical readback; CLI/JSON/HTML present it.
- Phase 3: repair `bind_admission` requires an accepted
  `DiagnosisRecord` authorizing the failed Run within write roots.
- Phase 4: detached canonical self-verify ran to execution
  completion; Goon 1 (backend-p0, 3,454 tests) passed. Goon 2
  failed on one tooling test under full-suite load; the same
  file passes 417/417 in isolation — recorded as a load flake,
  not a defect. Stale generated contracts (from the
  `RUN_STARTED` owner-identity change) were the first failure
  and are regenerated.
- Phase 5: `campaign plan review` adds semantic milestone
  quality findings on top of structural validation.
- Extension points: `core/models/liveness.py` typed probe
  contract injected into startup recovery discovery;
  substitution proven by a deterministic fake probe.

## Small-milestone campaign progress

- Track A (findings): V1a audit — `ReviewFinding` /
  `AgentReviewRecord` / `AgentAdjudicationRecord` already bind
  findings to candidate and scope with exactly-once adjudication.
  V1b/V1c: optional `requirement_id` binding and candidate-
  independent `finding_stable_id`. V2a/V2b covered by existing
  adjudication validation.
- Track B (zombie protection): Z1 audit — `RunExecutionSupervisor`
  is process-local; `runtime/watchdog.py` is the runtime
  observation entry; cross-process detection is startup recovery.
  Periodic runtime detection is blocked on a long-lived runtime
  (no daemon exists); detection is available at any runtime build.
- Track C: D3a diagnostic budget is statically validated;
  D4/D6 reuse the diagnosis gate, `AgentGoalPolicy.protected_paths`,
  and Hashmarks verification-membership identity checks.
- Track D: P4a — `campaign plan accept` records digest-bound
  acceptance; `validate --require-accepted` rejects unaccepted
  revisions. Deterministic verify loop passes clean (51.0s).

## Native incremental verification (IV2/IV3, P4b)

- `PlanPhase` declares `verification_scope` (task, milestone,
  iteration, integration, final) and `verification_checks`
  referencing existing Plans/Goons. Milestone, integration, and
  final scopes require declared checks; scopes are distinct and
  a new iteration never implies final qualification.
- Acceptance is per phase: `campaign plan accept --phase`
  requires dependencies accepted first; `campaign plan verify
  --phase` admits only the accepted revision's declared checks
  and emits admission evidence bound to plan digest and phase.
  Execution remains delegated to `oh-goon run`.

## Verification efficiency campaign (2026-12-25)

- Tooling failures reduced from 141 to 1 (load-sensitive scout
  DB race, passes 3/3 isolated; 4316 passed in the full run).
  Root causes fixed at their owners: npm 12 unquoted `pkg get`
  output, pytest-config anchoring when CWD is `backend/`,
  authority-inventory drift (`control_agent_campaign`), and
  template documentation gaps.
- Verification scope is explicit and enforced: `loop verify`
  requires `--allow-final-qualification` for `final` scope;
  `campaign plan verify` requires justification for escalation
  above the declared scope. Milestone acceptance never implies
  full qualification.
- Evidence applicability is phase-scoped via `phase_digest`;
  unaffected evidence is preserved across sibling changes.
- `milestone-authoring` skill added to AgentsCookbook
  (generic, tracker-independent; INVEST + DoR/AC/DoD).

## Viewer campaign (bounded, 2026-12-25)

- Preflight: authorization enforcement confirmed live
  (`self verify` unauthorized → rc 2; `--plan` free).
- Ownership audit: CLI/HTML renderers consume the canonical
  `build_run_timeline` projection; Game Tape owns lifecycle
  semantics; no competing status/timing interpretation found.
- Phase E dogfood: standalone HTML event history now shows
  chronological relative offsets and failure highlighting,
  reusing the existing event list (no new event authority).
- Phase F: unknown timing already preserved — missing
  timestamps yield `duration_seconds: None` rendered as `—`;
  no fabricated intervals. Attempt intervals, waiting gaps,
  and overlap remain presentation-only gaps for later work.
- Final product qualification remains outstanding pending
  explicit user authorization.

## Pre-long-run blockers (2026-12-25)

1. **Interrupted-Run reconciliation (P0, open).** A SIGKILLed
   `oh-goon run` leaves its Run `RUNNING`/`IN_PROGRESS` with no
   terminal journal event. Terminalization requires custody
   proof owned by `FleetRunLifecycle`; no safe reconciler
   exists yet. Mitigation until fixed: run detached with short
   inner deadlines so interruptions stay bounded and visible;
   treat any `IN_PROGRESS` Run as unsettled evidence, never as
   a result.
2. **Full `self verify` re-run (P0, pending).** Presentation
   defect fixed; the canonical Plan outcome is unrecorded.
3. **Diagnosis gate wiring (P0, open).** `diagnosis_authorizes_repair`
   is a validated pure contract; the campaign controller does
   not yet consume it before repair write authority.
4. **Logout/reboot recovery and independent review (open).**

## Still open (no owner yet)

- Verification baseline readiness distinction (LOOP068): classify
  "environment blocked" vs "candidate defect" before agent edits.
- Diagnosis-to-campaign wiring: the gate exists as a pure contract;
  the campaign controller does not yet consume `DiagnosisRecord`
  before authorizing a repair Run.
- Short fault-injection qualification (LOOP084): hostile
  experiments for terminal loss, worker kill, and state denial
  remain to be scripted as repeatable tests.

## Rules preserved by this audit

- The Journal and Game Tape remain the only execution authorities.
- Workload-reported success never overrides native timeout or
  completion evidence.
- No new runtime, scheduler, or health-state authority was added.

## Workspace safety and blind verification audit (M00, 2026-12-25)

Audit of the Phase O dogfood findings against `muse/improve-local-loop`
at `f28b93eb`. No implementation changes in this milestone.

Owner map:

- Workspace authorization: `NativeAgentProfile.workspace_roots` +
  `require_native_workspace_scope` (fleet_plan_process_isolation);
  durable candidate workspaces: `RepositoryWorkspaceAuthority`.
- Git discovery: `engine/git.py` (`rev-parse --show-toplevel`),
  `runtime/workspaces.py` (`--git-common-dir`), parallel-branch
  advance. No `git worktree list` discovery exists.
- Blind capture: `services/agent_authoring_sources.py` — names-only
  working-tree scan; `.git` excluded. Grader-private namespace is
  `docs/certification/answers` (core/source_tree_policy).
- Profiles: one catalog owner; setup refuses an existing profile
  name; harness definition and inference profile are reused by a
  second profile (only `workspace_roots` differ).
- Verification/acceptance: `campaign plan accept` records phase
  acceptance with no evidence requirement; `campaign plan verify`
  only admits declared checks as evidence (it does not execute
  them); `oh-goon run` executes. `status` reports evidence as
  missing/stale/current via phase digest.
- Isolation: Bubblewrap owner + private-config fallback
  (attempt-owned scratch when `--overlay-src` is absent).
- Evidence reuse: phase-digest-scoped applicability; no
  candidate-bound evidence store beyond the acceptance/verification
  records beside the plan file.

Finding classifications:

- **F01 — confirmed defect (P0).** Working-tree deletion of
  `docs/certification/answers` does not blind a clone: answers
  remain retrievable via `git show HEAD:...` and full history.
  Blindness is enforced by names only; Git objects/refs/history
  are outside the scan.
- **F02 — confirmed ambiguity (P1).** Acceptance is recorded
  before verification evidence; `verify` admits but does not
  execute checks. Lifecycle order is accept → evidence admission
  → run, so "accepted" does not imply verified.
- **F03 — intentional restriction (P1).** `_require_standard_git_layout`
  rejects linked worktrees because shared Git metadata has no
  scoped workspace-authority mount; a narrow `native_namespace_scope`
  exception exists. Extension needs a metadata-scoped mount proof.
- **F04 — partially intentional (P1).** Workspace roots are
  profile-bound authorization; a second profile reuses harness
  definition and inference profile. Friction is only the absence
  of a root-extension path in setup.
- **F05 — already mitigated (P1).** Native `retire_worktree` is
  identity-pinned, state-version-checked and refuses dirty
  candidates. The observed `--force` was a manual operator
  action, not an OH-Goon path.
- **F06 — confirmed gap (P1).** Nothing prepares a blind target's
  verification environment (venv sync, tool PATH). The Phase O
  verification Step failed rc 127 in a fresh clone.
- **F07 — partially implemented (P1).** Verification is declared
  (phase `verification_checks`, scope, Goon script path) and
  enforced only by exit code; no declarative input/output
  contracts or output validation exist.
- **F08 — consequence of F03 (P2).** Standalone cloning is the
  only blind-target shape currently admitted; overhead follows
  from the F03 restriction, not a separate defect.
- **M00.8 — unverified.** `gh` is unauthenticated in this
  environment; open PRs/issues could not be inspected. Audit is
  against local branch state only.

## Extension review (M10, 2026-12-25)

Scenario-to-owner mapping after M01–M09; no new loop, workspace
manager or acceptance authority was introduced:

| Scenario | Existing owner |
| --- | --- |
| Ordinary repository execution | FleetPlanService / native Goon admission |
| Linked worktree execution | Deferred (M04): native Git discovery only; shared commondir never mounted |
| Read-only repository review | Read-only native profiles and capture owners |
| Blind code certification | Blind snapshot preparation (M06/M08) from frozen capture |
| Independent benchmark evaluation | Blind snapshots + declarative verification contracts (M07) |
| Held-out dataset evaluation | Grader-private namespace policy + blind capture |
| Artifact verification | Verification Goon + phase verification contracts |
| Interrupted verification | `runs reconcile`, effect quarantine, Run settlement |
| Failed output validation | Campaign-plan acceptance gate (M01/M07) |
| Repeated verification | Phase-digest evidence applicability (M09) |

Adding another verification scenario requires a Plan/Goon
selection and, where blindness is required, a blind snapshot —
not another agentic loop or acceptance authority.

## Experimental simplification inventory (A00, 2026-12-25)

Campaign state at inventory:

- Workspace safety M01–M12: verified. Lifecycle L01–L08:
  verified. Observation O01–O06: verified. Visualization H–Q
  admitted (Q Run in flight); R unaccepted.
- Native lifecycle proven live: detached single Runs, discovery
  handles, bounded follow, live elapsed correction, blind
  snapshot preparation, lock implementation identity.
- Known simplification targets: phase digests recompute over
  the whole phase model, so any model change stales all evidence
  (M07 model change staled H–P and M01–M08); lock version is
  fixed at 2 with no migration path; several CLI paths retain
  pre-detachment presentation branches.

No speculative implementation in this milestone.
