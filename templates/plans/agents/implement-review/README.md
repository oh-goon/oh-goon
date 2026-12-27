# agents/implement-review

Three linked Fleet Runs execute one writable native Agent, then the project's
explicit targeted verification, then a scoped candidate-bound native review
of the resulting change. Review happens after implementation, against the
actual candidate, instead of as an upfront review preamble.

**Status:** runnable with prerequisites. **Effects:** Sends admitted evidence
to the native agent and permits scoped writes before native verification and
read-only review.

**Prerequisites:** An authorized repository root, captured Skill resources
and an installed native agent with an explicit compatible profile.

```sh
oh-goon init --template agents/implement-review --kind plan --output ./workflow --draft
```

This explicit draft is NOT_READY and has no lock. Complete
`target.repository` and required inputs or Agent/repair fields, then prepare
it. For a complete first run, use [normal initialization](../../../README.md).

```yaml
version: 2
source: {kind: catalog-plan, name: agents/implement-review}
target: {repository: /absolute/path/to/project}
inputs:
  repo: local:repo
  skill: local:skills/repair
  verification_command: scripts/verify
agent:
  implementation: opencode
  profile: opencode-managed
  acceptance: native-coding
  repository_root: /approved/repositories
  skill_root: .
repair:
  review_passes: 1
  write_roots: [src, tests]
  timeout_seconds: 1800
  step_timeout_seconds: 480
```

```sh
oh-goon workflow inspect ./workflow/run.yml
oh-goon workflow validate ./workflow/run.yml
oh-goon workflow prepare ./workflow/run.yml
oh-goon run ./workflow/run.yml --authorize-repair
```

The controller captures the post-edit candidate before verification. Review consumes that exact scope, including new files. A finding or incomplete review stops the campaign.

**Expected outputs:** Native Agent report, actual verification Step outcome,
and a candidate-bound native review verdict. Verification and review retain
result authority; the implementation report is a claim.
