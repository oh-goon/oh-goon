# Implementation plan artifact

Status: design decision, first slice implemented. This document owns
the distinction between a handoff, an implementation plan, a repair
plan, and the executable `Plan` contract.

## Decision

An **implementation plan** is a separate, revisioned, planning
artifact. It is not an executable `Plan` and must not reuse the Plan
name for anything else. A plan selects existing executable Plans and
Goons for its phases; phase execution uses the existing
Plan → Goon → Step engine, Journal, and Game Tape. No new runtime,
scheduler, or execution model is introduced.

| Artifact | Owner | Meaning |
| --- | --- | --- |
| Handoff | Caller | Requirements, objectives, constraints, acceptance criteria |
| Implementation plan | `core/models/implementation_plan.py` | How to satisfy the handoff through ordered phases |
| Repair plan | Same model, `kind: "repair"` | How to address confirmed verification findings |
| Executable Plan | `templates/plans/`, `core/models/fleet_plan.py` | Ordered Goon imports admitted and executed |
| Campaign driver | `services/fleet_plan_repair.py` | Walks Plan-labelled phases as linked Runs |

## What already exists

- Campaign phases are Plan import labels (`phase:` on imports),
  validated by `core/agent_review_plan.py` and walked by
  `AgentReviewRepairCampaign` (review, adjudicate, repair,
  regression, verification).
- `AgentGoalIntent` carries the objective digest, regression and
  verification checks, and phase step membership; `AgentGoalPolicy`
  carries stop conditions.
- `runs campaign` aggregates campaign state; `runs timeline --chain`
  renders lineage iterations.

## First slice (implemented)

- Strict `ImplementationPlan` model: requirements, ordered phases,
  tasks with requirement traceability, dependencies, budgets, and
  acceptance evidence. Validation rejects duplicate IDs, unknown
  dependencies, dependency cycles, uncovered requirements, and
  dangling requirement references.
- Revision identity: a canonical digest over the plan content;
  revisions are explicit (`revision`, `supersedes`) and never
  rewritten silently.
- Read-only CLI: `oh-goon campaign plan validate <file>` and
  `oh-goon campaign plan show <file>` (text or `--json`). No state
  is written and no execution is admitted.

## Deliberately not built yet

- Plan generation by an agent (investigation + draft) — needs a
  reviewed prompt/skill contract first.
- Independent plan review as a Run — should reuse the review phase
  pattern once generation exists.
- Campaign-driver consumption of plan artifacts — phase Runs should
  stay ordinary Runs until plan acceptance semantics are qualified.
- Progress accounting from Runs against plan tasks — needs a stable
  task-to-Run binding, which the current campaign driver does not
  record.

## Entry points

| Campaign type | Starting point |
| --- | --- |
| Requirements handoff | Investigation and planning |
| Existing implementation plan | `campaign plan validate`, then review |
| Already implemented candidate | Independent verification |
| Known verified defects | Finding adjudication and repair planning |
| Interrupted campaign | Authorized recovery |
| Ordinary deterministic workflow | Existing direct execution |
