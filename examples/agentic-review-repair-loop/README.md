# Agentic Review–Repair Loop

Classification: runnable-with-prerequisites

Run four ordered pinned agentsCookbook reviews, adjudication, proposal, scoped native apply, regressions and final verification. Repository evidence is disclosed to the configured model; admitted repair can write only the explicitly selected roots.

You need an initialized Oh-Goon installation, a registered workload with
executable checks, an approved repository root and a compatible provider
profile. Native campaigns also need the selected supported CLI. The example
does not establish live provider access.

## Native review and correction

Start outside the registered workload. In this example the approved root is
`/approved/repositories` and the workload is `/approved/repositories/my-project`.
Substitute your actual paths throughout. If using a nondefault catalog, set
`OH_GOON_PROVIDERS_FILE` to its absolute path for setup and this walkthrough.
Select a [native profile](../../docs/AGENT_PROVIDERS.md#opencode-and-pi-campaign-defaults)
with `--make-default` **before** creating the draft, or edit the generated
selection below. Keep sign-in and refresh in the selected native CLI.

```sh
oh-goon init --template agents/agentic-review-repair-loop --kind plan --output ./workflow --draft \
  --repository /approved/repositories/my-project
```

Open `./workflow/run.yml`. The initializer writes the [shipped Plan](../../templates/plans/agents/agentic-review-repair-loop/plan.yml)
selection, Skill registry and local phase Skills, leaving the draft unlocked.
It reads the saved native default once. For example, a default restricted to Pi
named `pi-review` produces `implementation: pi` and `profile: pi-review`.
With no saved default, the draft selects OpenCode and `isolated-managed`.
Changing the default later leaves the draft unchanged.

Check or edit these two fields **inside the existing** `agent` mapping.
The [checked-in sample](run.yml) selects `implementation: opencode` and
`profile: opencode-managed`. That profile must exist in the selected catalog.
If you configured the native `local-review` example instead, keep `opencode`
and set `profile: local-review`. For a supported Codex installation, configure
the [Codex service profile](../../docs/AGENT_PROVIDERS.md#native-service-adapter-design)
with the approved workspace root. Set `implementation: codex` and
`profile: native-service` for that example. Keep the public installation
separate from native state and retain service preflight and tool restrictions.

Complete the other fields in the same file.

| Field | Example and checks |
| --- | --- |
| `target.repository` | Keep the generated path to `/approved/repositories/my-project`. Relative paths resolve from the directory containing `run.yml`. |
| `inputs.repo`, `agent.repository_root` | `local:my-project` under `/approved/repositories` must select that same workload. |
| `inputs.regression_command`, `inputs.verification_command` | Use `scripts/regression` and `scripts/verify`. Both files must be executable under `/approved/repositories/my-project`. The check Goons call them directly without arguments. Keep them outside the write roots. |
| `agent.acceptance`, `agent.skill_root` | Keep `agentic-review` and `.` for this example. The Skill root holds the registry and local phase Skills. |
| `repair` | Check the review and timeout budgets. Add `write_roots` relative to the workload, such as `[src, tests]` if both exist and are approved. |

Inspection shows which Goon supplies each default. Override optional
`goal`, `adjudication_skill` or `repair_skill` in `inputs` only when needed.

Inspect the completed selection locally. Stop if the target, disclosure
recipient or allowed write roots differ from what you approved.

```sh
oh-goon workflow inspect ./workflow/run.yml --json
```

Preparation can acquire the remote Skills named by the [registry](.goonskills.yml)
and writes `./workflow/goon.lock` with the selected commit. Validate after
preparation. Inspection and validation as shown do not run the checks or send
a model request. Repeat preparation and validation after changing the Plan,
agent, profile, inputs, write roots or Skills. Use `--refresh skills` on
`workflow prepare` only when intentionally refreshing the pinned Skill selection.

```sh
oh-goon workflow prepare ./workflow/run.yml
oh-goon workflow validate ./workflow/run.yml
```

Run only after approving disclosure of task, Skill and repository evidence to
the selected model and the possible charge. Review and proposal are read-only.
The native apply Step can publish proposed edits inside `repair.write_roots`.
Every effectful repair invocation needs fresh `--authorize-repair`, including
after interruption. The workflow and lock never supply that consent.

```sh
oh-goon run ./workflow/run.yml --authorize-repair --json
```

Save the returned `repair_id` (campaign ID) and any `admitted_run_ids` outside
the workload. Replace the placeholder below with the campaign ID or any linked
Run ID to read the original Journal after restart.

```sh
oh-goon runs campaign CAMPAIGN_OR_RUN_ID --json
```

Check `result`, `controller_result` and `runs`. If initial admission was refused
after intent was recorded, use the campaign ID even when `runs` is empty.
If preparation stopped before intent was committed, there is no retained
campaign. A successful child verification without a committed controller
decision is still incomplete. Readback starts no work and grants no writes.
Use `oh-goon runs handoff RUN_ID --json`, `oh-goon runs steps RUN_ID` and
`oh-goon runs tape RUN_ID` for details of an admitted Run.

The [shipped Composite](../../templates/goons/agents/agentic-review-repair-loop/goon.yml) owns phase order. Every review pass runs all four reviews over one captured candidate. Incomplete execution/evidence stops the phase. Findings lead to adjudication, proposal, native scoped apply and regressions; the next pass restarts at the first reviewer. Five passes allow at most four repairs. Completion requires fresh accepted CLEAN records from all reviewers with exact scope accounting and successful final verification on that same candidate.

Each phase uses FleetRun admission, the claimed Run worker and the existing
Step and harness. Native checks own the regression verdict. A model's test
claim cannot establish it. These outcomes do not grant APP certification.

## Customize the reviewer roster

To choose a different reviewer roster, initialize a fresh workflow with explicit ordered authoring choices:

```sh
oh-goon init --template agents/agentic-review-repair-loop --kind plan --output ./custom-workflow --draft \
  --review authority=cookbook/single-source-of-truth-review \
  --review consumers=cookbook/canonical-consumer-contract-review
```

This writes an ordinary project-owned Composite at `goons/agents/review-repair/`, a Plan selecting it and a `run.yml` selecting that contained Plan. The Composite owns the ordered `phase: review` imports and retains the canonical adjudicate/repair/regression/verification edges. Initialization includes the local phase fixtures and the existing cookbook registry when selected. Custom review Skill resources remain caller-owned. `.goonskills.yml` remains the sole Skill-source registry; no cookbook Skill bodies are generated.

Edit the ordinary imports to replace, append or reorder reviews. Duplicate/missing aliases and invalid Skill references reject before publication. There is no runtime reviewer array or second scheduler. The entire draft is published exclusively as one directory. It remains NOT_READY without a canonical lock; complete its missing fields and prepare it explicitly.

## Direct OpenAI API campaign

For a direct provider, edit `./workflow/run.yml` with the shipped
`agents/agentic-review-repair-loop` Plan and
`agent.model_profile: openai-sol-low`. Add this profile to a private copy of the
[provider catalog example](../agent-providers/providers.toml), which already defines
the OpenAI Responses provider and `OPENAI_API_KEY` reference.

```toml
[models.openai-sol-low]
provider = "openai"
model = "gpt-6.1-sol"
max_output_tokens = 8192
parameters = { reasoning = { effort = "low" }, store = false }
```

To authenticate from a file, replace the provider's `api_key_env` with
`api_key_file` in the private catalog. Keep credentials outside the repository
and Skills. [Credential configuration](../../docs/AGENT_PROVIDERS.md#choose-a-protocol) ·
[GPT-6.1 Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol)

For a direct connection, replace the `implementation` and `profile` fields
with `model_profile`. Leave the Plan, check commands and reviewer order intact.
Prepare a new lock for each changed selection. Start a new Run when changing
providers or implementations. A previous native session grants no access to
the new execution.

## Check a bounded repair

For a bounded dogfood pass, start with a disposable repository and a small
observable defect. Keep the regression and verification scripts outside
the write roots. Verify the baseline, introduce the defect and confirm the
regression fails before submitting the workflow. Retain the original failed
check. Compare the candidate IDs and results in `runs campaign` after execution.
A valid correction has a fresh candidate, a passing regression, a complete
clean review and successful verification. An incomplete phase stays visible.
Correct its owning machinery before authorizing more work.

Set `inputs.goal` to the task’s actual scope and phase contract: reviews apply only the selected Skill and report proven in-class findings; adjudication accounts for those findings; proposal supplies scoped repair data with behavioral regressions. The read-only phases never apply edits.

The browser's campaign route uses the same durable read owner through
`GET /api/fleet/runs/campaigns/{campaign_id}`. Readback does not authorize PR
publication.

For a controlled Hashmarks workload, start from a disposable public-source
export with an independent Git database. Exclude native project configuration
by path before reading or copying source: `.codex/`, `.opencode/`,
`opencode.json` and `opencode.jsonc`. Record the included source, exclusions and
original commit; the exported scope is the admitted review scope. Preserve the
original tree. If a full repository review exceeds the selected budget, declare a
new focused, runnable export before capture and establish its passing baseline.
Do not reduce an admitted scope after a finding or treat bounded orientation as
proof that the whole scope was reviewed.

The four selected Skills review architectural authority and consumer contracts.
A shared classifier that simply omits `?` is a correctness defect, but does not
by itself prove competing authority. Use an explicitly intentional architectural
mutation in the disposable candidate instead: leave
`hashmarks/paths.py::has_glob` correct and replace the `resolve_inputs` call to
that owner in `hashmarks/inputs.py` with a second, stale classifier such as
`if not any(ch in pattern for ch in "*["):`. The public `Glob("?.py")` contract
then accepts the canonical classification while input resolution treats the same
pattern as literal. Establish the original passing baseline and demonstrate that
the question-mark behavior now fails; Codex must still prove any finding from
source and public API evidence.

For this mutation, authorize `hashmarks/inputs.py` and
`tests/test_hardening.py` as write roots. Tailor `GOAL` to that input-classification
question while preserving phase roles: review applies only the selected Skill;
other reviewers may return CLEAN after completing their in-class review without
finding a defect. Adjudication accounts for the actual findings, and only the
proposal phase supplies repair data. Repository-relative write roots authorize
the later batch apply; they do not grant write tools to a reviewer or proposal
agent. Do not require a finding from every Skill or invent one to force a repair.

Both native check scripts should use Hashmarks' committed uv lock and run against
the declared export. Include task-evidence and post-change checks in final
verification when those contracts are part of that runnable source scope. Fresh
review obtains fresh Hashmarks evidence from the newly admitted candidate.
Hashmarks' same-repository `post_change` delta cannot replace that capture
boundary. This recipe defines qualification inputs; it does not establish that
a live campaign has converged.
