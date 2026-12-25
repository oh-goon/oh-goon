# python/verify-until-clean

Run a Hashmarks navigation profile, fix every reported issue with a native
agent, and re-run from a fresh state until a round passes clean.

**Status:** runnable with prerequisites. **Effects:** Runs the check, invokes
the selected native agent to fix reported issues, and re-runs the check up
to `max_rounds` times. The loop exits non-zero when no round passes clean,
including when a fix stops changing the issue set (stalled).

**Prerequisites:** The selected locked group must supply `hashmarks` and
`oh-goon-verify-clean`; the agent must be available to `oh-goon ai`.

```sh
oh-goon init --template python/verify-until-clean --kind goon --output ./workflow --draft
```

This explicit draft is NOT_READY and has no lock. Complete
`target.repository` and required inputs or Agent/repair fields, then
prepare it. For a complete first run, use [normal initialization](../../../README.md).

Set `target.repository` and caller choices in `workflow/run.yml`.
[`goon.yml`](goon.yml) owns the input contract; omitted choices keep its
defaults. Then [inspect, validate, lock and run](../../../README.md#first-local-python-run).

**Expected outputs:** A durable JSON receipt at
`verify-until-clean-receipt.json` recording every round, its issues, and
whether the loop finished clean.

## Inputs

`project` selects the repository-relative uv project directory;
`dependency_group` selects its locked tools. `path` scopes the navigation
profile, `limit` bounds its targets, `max_rounds` bounds fix rounds, and
`agent` selects the native fix agent (default `codex`).

## Result

The check reports only defects: coverage exclusions (such as
`parse-failed` files) and overlap sample omissions. Qualified bounds —
unresolved callers, call-limit truncations, previews — never block clean.
Each fix round receives the issue report bound to the producing packet's
evidence identity and freshness. Native diagnostics and exit codes are
recorded in the Run; no host-specific output format is imposed.

Artifact retention follows the [retention contract](../../../../docs/development/TEMPLATE_ARTIFACT_RETENTION.md).
