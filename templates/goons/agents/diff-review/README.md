# agents/diff-review

Fast, diff-scoped native review: inspect only the working-tree changes
in the working workspace, not the whole repository. Intended for
implement-first loops where a preceding native-coding Step has already
changed the workspace; the review judges the change, not the codebase.

**Status:** runnable with prerequisites. **Effects:** Sends admitted
evidence to the native agent with read-only repository access.

**Prerequisites:** Installed Pi/OpenCode/Codex, a compatible isolated
managed profile, captured repository/Skill sources and admitted scope.

```sh
oh-goon init --template agents/diff-review --kind goon --output ./workflow --draft
```

This explicit draft is NOT_READY and has no lock. Complete
`target.repository` and caller choices in `workflow/run.yml`, then
[inspect, validate, lock and run](../../../README.md#first-local-python-run).

**Result:** A typed native review verdict scoped to changed files.
Whole-repository review remains the job of `agents/native-review` and
the review-repair campaign loop.
