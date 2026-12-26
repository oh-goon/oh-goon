# Bounded verification and correction

Use `oh-goon run workflow/run.yml --json` with a prepared workflow. The normal
Run owner admits all selected repositories and settles every Step. The Run
outcome accounts for every target. A tolerant Step can allow further
diagnostics without erasing its recorded failure. The optional verification
Plan timeout is measured from the original Run admission across all targets.
Inspect the returned identity with `oh-goon runs handoff RUN_ID --json`.

For changes across captured Agent sources select a review and repair campaign.
Its controller owns candidate recapture, review, adjudication, retries and
acceptance. Choose an explicit native profile using `oh-goon agent warmup`.
Prefer OpenCode, then Pi, then Codex when the workflow has no existing choice.
Use registered targets. Select each writable Agent campaign independently.

## Native checks

Use `python/ruff` for Ruff and a command Step for native exit-code checks.
The `python/navigation-check` Goon uses the same Hashmarks observation as
repository exploration. A single index sync provides the repository-wide
parse error count and the selected path’s overlap sample. A skipped file,
empty sample or file bound leaves the observation incomplete. A passing
observation establishes only these measurements. The original Fleet Step
owns execution and the recorded result.

The standalone experiment loop, directory discovery and implicit fix process
have been retired. No numeric experiment threshold grants verification.
Use the normal affected-check owner, `make check VERIFY_BASE=BASE`, for
repository changes, including committed frontend work. Missing required
tooling leaves that proof unavailable.
