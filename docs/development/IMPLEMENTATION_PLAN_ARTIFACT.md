# Implementation plan artifact

An implementation plan is a revisioned handoff. Its phases identify ordered
tasks, requirements, dependencies, scope, verification inputs, outputs, checks
and budgets. A repair plan has the same structure with `kind: repair`.
Only an executable Plan selects Goons and Steps. The existing Fleet campaign
controller admits the linked Runs, and the Journal commits their decision.

## Inspect and execute

Use `campaign plan validate` for structural validation, `show` for the
declarations and `review` for gaps in scope and executable check declarations.
None of these inspections establishes that an implementation works.

Prepare an ordinary v2 workflow with explicit repository, Agent selection,
write roots and repair budget. A phase selects the exact catalog Plan or the
ordered verification Goon imports in the selected campaign. The workflow
budget must fit the declared phase budget. The caller authorizes repair for
each invocation. A final phase additionally needs `--allow-final-qualification`
and all other phases accepted for its candidate.

```sh
oh-goon workflow prepare workflow/run.yml
oh-goon run workflow/run.yml --implementation-plan implementation.yml --phase P1 --authorize-repair --json
oh-goon campaign plan status implementation.yml --campaign-id CAMPAIGN_ID --json
oh-goon campaign plan validate implementation.yml --require-accepted --phase P1 --campaign-id CAMPAIGN_ID
oh-goon campaign plan validate implementation.yml --require-accepted --campaign-id CAMPAIGN_ID
```

Shared Plan repair requests carry the same typed selection in
`repair.milestone` with `plan`, `phase_id` and explicit final authorization.
The API accepts the declaration as data. The local Run command may read it
from the selected implementation plan file.

Use the returned `repair_id` as `CAMPAIGN_ID`. A successful campaign binds
the verification Run, nonempty named outputs or present artifacts, and the
independent complete review to the same captured candidate. The existing
campaign decision is the acceptance record. `validate --require-accepted` checks that decision
without writing another one. Omitting `--phase` requires all phases.
Without a selected campaign the CLI has no verified candidate to report.

## Evidence applicability

Readback describes the recorded repository and candidate. It does not assert
that a working directory still has those bytes. A new verification request
resolves the selected workflow and current candidate, checks its lock and
reuses the settled result when the execution digest and milestone binding
match. After a candidate edit, prepare the changed lock before requesting
verification again. The Journal records the post-edit execution digest.

Changes to relevant requirements, task acceptance, selected checks, scope,
inputs, outputs or prerequisite decisions invalidate the affected proof.
Independent sibling wording does not invalidate unrelated evidence.
The implementation plan digest still identifies the complete document.
Historical declaration and acceptance JSON files have no execution authority.

The implementation-first sequence uses the same campaign as review-driven
repair. A scoped writer runs once. The capture owner then freezes the changed
source for the verification and review Runs. A finding or inconclusive verdict
leaves this pass incomplete. The review-driven sequence permits adjudication
of a proven finding when a different reviewer is inconclusive, and still
requires a unanimous clean final review and successful verification.
