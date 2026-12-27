# Agentic Review–Repair Loop

Classification: runnable-with-prerequisites

Run four ordered pinned agentsCookbook reviews, adjudication, proposal, scoped native apply, regressions and final verification. Repository evidence is disclosed to the configured model; admitted repair can write only the explicitly selected roots.

**Prerequisites:** an initialized Oh-Goon installation, registered workload repository, explicit approved repository root, configured provider/model profile and captured Skills. The project must supply executable regression and verification scripts. Keep the workflow outside that workload source. A native campaign additionally needs an installed supported agent and qualified compatible profile. External/native availability is not established by this example.

Initialize a new workflow using the shipped Plan:

```sh
oh-goon init --template agents/agentic-review-repair-loop --kind plan --output ./workflow --draft \
  --repository /absolute/path/to/registered-repository
```

For a new draft, [configure an OpenCode or Pi review profile](../../docs/AGENT_PROVIDERS.md#opencode-and-pi-campaign-defaults)
with `--make-default` to start with that harness and profile. Sign in through
the selected CLI. Use `agent.native_model` for an explicit per-workflow choice.
The initializer writes the Skill registry, local phase Skills and an
unlocked workflow. Choose the [native selection](run.yml) or one explicit
managed model profile, then set the check paths and write roots. Keep
credentials in their original owner. The [registry](.goonskills.yml)
selects the cookbook and `goon.lock` pins the captured commit.

| Caller selection | Required choice and path base |
| --- | --- |
| `target.repository` | The registered workload directory. Relative paths resolve from `run.yml`'s parent; prefer an explicit absolute path for this separate workflow. |
| `inputs.repo` + `agent.repository_root` | `local:my-project` means `my-project` beneath the absolute approved repository root; it must select the same directory as `target.repository`. It is a source path, not an internal repository ID. |
| `inputs.regression_command`, `inputs.verification_command` | Required executable script paths relative to the workload repository, not the workflow. The existing check Goons invoke each script directly, without appending arguments. |
| Agent selection | Choose `agent.implementation` and `agent.profile` for a native harness or `agent.model_profile` for a direct provider. Both use the same Plan and Goons. |
| `agent.acceptance`, `agent.skill_root` | Required acceptance and workflow-contained Skill root. Keep acceptance out of `inputs`; `skill_root: .` keeps the registry and local phase Skills together. |
| `repair` | Required explicit review-pass, write-root and timeout choices for this invocation. Write roots are relative to the workload repository. The values in the example are selections, not defaults imposed on other projects. |

The Plan/Goon declares input types and defaults. Inspection reports the default
designation and declaring owners for optional `goal`, `adjudication_skill` and
`repair_skill` inputs; override them through
`inputs` only when needed. Keep ordinary omitted defaults in their declaring
Goon rather than copying another schema into `run.yml`.

```sh
oh-goon workflow inspect ./workflow/run.yml --json
oh-goon workflow prepare ./workflow/run.yml
oh-goon workflow validate ./workflow/run.yml
oh-goon run ./workflow/run.yml --authorize-repair
```

Preparation explicitly acquires the selected remote Skills and writes the lock.
On a fresh cache, do that before validation. Inspection and validation are
read-only; neither executes the regression scripts or contacts a model.

The [shipped Composite](../../templates/goons/agents/agentic-review-repair-loop/goon.yml) owns phase order. Every review pass runs all four reviews over one captured candidate. Incomplete execution/evidence stops the phase. Findings lead to adjudication, proposal, native scoped apply and regressions; the next pass restarts at the first reviewer. Five passes allow at most four repairs. Completion requires fresh accepted CLEAN records from all reviewers with exact scope accounting and successful final verification on that same candidate.

The `--authorize-repair` action grants fresh consent for this invocation; it is required on each effectful run and is never stored in `run.yml`. A checked-in selection grants no fresh write consent. Interrupted/expired runs do not silently resume writes. Lock/source/provider/Skill changes need explicit refreshed authority. Native checks own their result; a model’s test claim is not regression proof.

Read the returned Run IDs with `oh-goon runs handoff RUN_ID --json`, `oh-goon runs steps RUN_ID` and `oh-goon runs tape RUN_ID`. Earlier findings, failures and candidate identities remain in their original Runs. Every phase uses the same FleetRun admission, claimed Run worker and existing Step/harness path; a campaign or native session is not another execution owner. These outcomes do not grant APP certification.

To choose a different reviewer roster, initialize a fresh workflow with explicit ordered authoring choices:

```sh
oh-goon init --template agents/agentic-review-repair-loop --kind plan --output ./custom-workflow --draft \
  --review authority=cookbook/single-source-of-truth-review \
  --review consumers=cookbook/canonical-consumer-contract-review
```

This writes an ordinary project-owned Composite at `goons/agents/review-repair/`, a Plan selecting it and a `run.yml` selecting that contained Plan. The Composite owns the ordered `phase: review` imports and retains the canonical adjudicate/repair/regression/verification edges. Initialization includes the local phase fixtures and the existing cookbook registry when selected. Custom review Skill resources remain caller-owned. `.goonskills.yml` remains the sole Skill-source registry; no cookbook Skill bodies are generated.

Edit the ordinary imports to replace, append or reorder reviews. Duplicate/missing aliases and invalid Skill references reject before publication. There is no runtime reviewer array or second scheduler. The entire draft is published exclusively as one directory. It remains NOT_READY without a canonical lock; complete its missing fields and prepare it explicitly.

## Direct OpenAI API campaign

Use the same `run.yml` above with the shipped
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

## Native review and correction

Use the same [run.yml](run.yml) and the [shipped Plan](../../templates/plans/agents/agentic-review-repair-loop/plan.yml).
Keep the registered target and approved repository root aligned. Select an
installed read-only harness profile in the [provider catalog](../../docs/AGENT_PROVIDERS.md).
The resolver binds each role to the chosen implementation and disclosure
recipient before capture. The native batch apply Step alone can publish
the proposed changes inside the admitted roots.

For a bounded dogfood pass, start with a disposable repository and a small
observable defect. Keep the regression and verification scripts outside
the write roots. Verify the baseline, introduce the defect and confirm the
regression fails before submitting the workflow. Retain the original failed
check. Compare the candidate IDs and results in `runs campaign` after execution.
A valid correction has a fresh candidate, a passing regression, a complete
clean review and successful verification. An incomplete phase stays visible.
Correct its owning machinery before authorizing more work.

Choose a complete supported public Codex installation outside private native state. Configure it through the [native service profile](../../docs/AGENT_PROVIDERS.md#native-service-adapter-design); do not copy or read personal auth/config stores. Native preflight and per-thread tool restrictions remain mandatory under that owner. Use the inspect/prepare/validate/run commands above with `./native-workflow/run.yml` as the single selection, including fresh `--authorize-repair` on execution.

Set `inputs.goal` to the task’s actual scope and phase contract: reviews apply only the selected Skill and report proven in-class findings; adjudication accounts for those findings; proposal supplies scoped repair data with behavioral regressions. The read-only phases never apply edits.

Keep the workflow and report outside the source checkout. The invocation's JSON
result includes the controller stop reason and structured campaign view.
`oh-goon runs campaign CAMPAIGN_OR_RUN_ID --json` reopens the committed intent,
linked Runs and controller decisions from the original Journal after restart.
The campaign ID also works when initial admission was refused and no Run exists.
The browser's campaign route uses the same durable read owner through
`GET /api/fleet/runs/campaigns/{campaign_id}`. Successful child verification without
a committed controller decision remains incomplete. Readback never resumes work
or authorizes PR publication.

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
