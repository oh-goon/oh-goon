# Verify-fix loop

Classification: preview-only fixture (draft)

A generic nested loop for "run a check, fix it, rerun":

- **Inner loop (default 6 min):** one `oh-goon loop verify` iteration
  admits this Plan once — verify (tolerant), fix agent, verify-retry.
  If the retry Step passes, the inner loop ends.
- **Outer loop (default 2 h):** while the campaign deadline remains,
  a fresh inner deadline starts.

Oh-Goon owns both deadlines and every re-admission (each iteration is
a fresh `oh-goon run`, never a replay). The native harness only
executes one admitted Step at a time. The loop driver is
`oh-goon loop verify run.yml --verify-step verify-retry.run`, with
`--inner-seconds` / `--outer-seconds` overrides.

The Plan is content-agnostic: point `command` at any executable
verify script and use the fix Skill. Draft only — no Run is
established by this example.
