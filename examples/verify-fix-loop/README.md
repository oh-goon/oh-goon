# Verify and fix

Classification: preview-only-fixture

Select a registered target, the matching repository root and Skill, an
isolated native profile, an executable project check, and explicit write
roots. This draft uses the shipped [implementation and review Plan](../../templates/plans/agents/implement-review/README.md).

```sh
oh-goon workflow prepare run.yml
oh-goon run run.yml --authorize-repair --json
oh-goon runs campaign CAMPAIGN_ID --json
```

The existing campaign controller admits one implementation Run, captures
the resulting source, then verifies and reviews it in separate Runs.
Only the committed campaign decision establishes convergence.
