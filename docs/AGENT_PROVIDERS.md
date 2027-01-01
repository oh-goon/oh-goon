# Agent provider configuration

Choose an execution profile and a permitted harness. For an unspecified harness
the preference is OpenCode, Pi, then Codex. An explicit selection or a profile
limited to one harness takes precedence. Selection happens once before execution.
Changing a harness requires a fresh admission.

OpenCode and Pi setup default to their own CLI for implementation and review campaigns.
The CLI selects the provider from its built-in catalog and handles the request.
A native executable, its login and an HTTP provider are separate choices.
A managed profile uses the connection selected in the provider catalog. A
[Codex sign-in profile](#use-an-existing-codex-sign-in) uses Codex-owned
authentication. Neither choice gives an Agent access to the other's secrets.

Native selection resolves before FleetRun admission and remains frozen through
the original Step/Attempt. CLI and owned-service transports share the same
FleetRun lifecycle; a native thread, daemon or saved session cannot authorize a
Run or its recovery. Owned native daemons remain Step resources under the
original command owner. Readiness of an external server grants no execution
or process-termination authority.

The [supervisor contract](development/EXECUTION_SUPERVISOR.md) puts a fresh,
atomically claimed Run worker beneath the same admission and above the existing
Step/harness owners. HUG-181/HUG-183 retain broader qualification; no profile
selects a second Run path or parent fallback.
The [runtime owner map](development/AGENT_RUNTIME_OWNERS.md#run-custody-and-native-sessions)
shows the chain and current qualification limits.

Repository evidence is mandatory and enters through the public
[`oh_goon.integrations.hashmarks` API](../backend/src/oh_goon/integrations/hashmarks/__init__.py).
Hashmarks owns repository meaning and its qualifications; Oh-Goon binds that
evidence to the admitted Run and owns execution/results. Missing producer
precision never authorizes native or local repository-intelligence replacement.

## Which setup do I need?

| What you want | Setup and credential owner |
| --- | --- |
| Use an installed OpenCode or Pi CLI | [Select a native profile](#opencode-and-pi-campaign-defaults). The CLI owns its user settings and sign-in. Refresh access there. |
| Use an existing Codex sign-in | [Select a Codex login profile](#use-an-existing-codex-sign-in). Codex manages authentication and refresh in the selected native home. |
| Route an agent through an approved HTTP provider | [Bind a managed connection](#explicit-managed-connection) or [select the managed OpenCode model](#managed-opencode-model-selection). The catalog holds a credential reference. The host broker resolves it at execution. |
| Send only an explicit text prompt | [Configure a model](#configure-once) and [request it directly](#validate-offline-connect-explicitly). The host HTTP client resolves the managed credential. No agent sign-in or repository access is needed. |

Use [`oh-goon ai`](#run-a-native-coding-agent) for one coding task. Choose a
[review and repair campaign](../examples/agentic-review-repair-loop/README.md#native-review-and-correction)
for ordered reviews, bounded changes and independent checks. Setup and
[`agent warmup --json`](#warm-up-discover-what-is-usable) check local
prerequisites. They cannot establish provider acceptance. A direct `request`
sends the prompt. An `ai` task or campaign can send the task, selected Skills
and repository evidence when a model runs. Either may incur charges.

## Profile names and defaults

One catalog holds separate selections:

| Selection | Catalog meaning |
| --- | --- |
| `ai --profile NAME` or `agent setup --profile NAME` | A native execution policy in `native_profiles`; setup creates that entry. |
| A native profile's `inference_profile` or setup's `--inference-profile NAME` | A managed HTTP connection in `models`, whose `provider` names an entry in `providers`. |
| `agent providers request --model NAME` | An existing `models` entry. |
| Setup's `--model MODEL_ID` | An explicit `provider/model` for native OpenCode or Pi, a Codex model ID for login/service setup, or the provider model ID for `agent providers setup`. |

`default_native_profile` selects only native execution; `default_model` selects
only a managed model connection. A model profile name is not automatically a
native profile name. The signed-in example below sets the native default once;
the HTTP-only sample requires an explicit model profile.

## Warm up: discover what is usable

Before configuring anything, run a read-only discovery:

```sh
oh-goon agent warmup --json
```

It reports, for each of `codex`, `pi` and `opencode`: the executable
(catalog definition first, then `PATH`), a bounded `--version`
observation, configured profiles, and whether `bwrap` supports
`--overlay-src` (overlay capability only). It also
reports the configured defaults (`default_model` resolved to its
provider and base URL, `default_native_profile`), per-profile auth
*presence* — credential references (env var set, key file exists)
and native-home `auth.json` existence, never values or contents —
host hardware (CPU count, total/available memory), the loaded
Hashmarks version and producer identity (startup gates on it), the
identity-daemon status for the current workspace (pid, generation,
capabilities, socket) and — when the daemon is down — the
daemon-backed capabilities that are missing (`find`, `refs`,
`affected`, `tests`, `verification-relevance`, `map`) with the exact
start/sync commands, whether the
observed version matches the service qualification pin
(`service_version_qualified`; Codex service `0.172.0`, OpenCode
service `2.1.2`), and a presence-only readiness verdict per harness:
`ready` checks the executable, version and local credential prerequisites.
A key file can exist while the provider refuses the key. Warmup sends no
provider request. Bubblewrap overlay support is a capability observation.
The isolated execution owner can use its private copy when overlay support
is unavailable. Each harness lists supported `modes` and `blockers`. Both
commands lead with a single `DECISION` verdict — `run`, `fix`,
`setup`, or `install` — naming the harness, profile, and exact
next command. It never
submits a task, connects to a model, or admits execution, and it
never qualifies a harness — every entry reports `NOT_QUALIFIED`.
Use it to pick a harness and mode, then configure with
`oh-goon agent setup`. For one generic startup report — tools, local
state, provider catalog, and the native warmup above — use
`oh-goon doctor --all`; it calls the same owners and adds no new
checks. The same report is available from startup:
`oh-goon doctor --native` adds the native-agent section (plus
Hashmarks) to the basic tool check without initializing state;
harnesses are optional, so only a missing Hashmarks runtime blocks
its readiness.

## Set up a native execution profile

`oh-goon agent setup <codex|pi|opencode>` authors one profile in the existing JSON
provider catalog. It resolves the selected installed executable, validates the
original native execution policy and observes only its bounded `--version`
command. It does not submit a task, connect to a model or inspect native login
files. Setup reports `configured_not_qualified`: a version observation is not
installed-mode, authentication or independent-verifier qualification.

For the existing typed Codex sign-in connection, select its home, model and
reasoning explicitly:

```sh
oh-goon agent setup codex --config providers.json --profile signed-in \
  --mode codex-login --executable /public/bin/codex \
  --workspace-root /path/to/projects --home /path/to/existing/.codex \
  --model YOUR_NATIVE_MODEL --reasoning-effort low --make-default --no-input
```

`codex-service` selects the existing native service connection with the same
explicit home/model/reasoning inputs. The original execution owner still checks
its qualified service version and grants when a Run is admitted. Setup retains
the current native model/configuration contract; it does not read settings to
guess these protected connection choices.

### OpenCode and Pi campaign defaults

Use the installed CLI for `agents/implement-review` or
`agents/agentic-review-repair-loop`. Choose one
profile as the default for new drafts. Run these examples independently.

```sh
oh-goon agent setup opencode --profile local-review --make-default \
  --workspace-root /approved/repositories --no-input
```

For Pi, select the public package containing the CLI and its runtime
resources. Keep personal configuration and session directories outside it.
The resolver binds Node from the caller’s `PATH` at admission. The worker
verifies the selected executable and mounts it at the CLI’s interpreter
path. A Node installation under the target workspace is ineligible.

```sh
oh-goon agent setup pi --profile pi-review --make-default \
  --executable /public/pi-coding-agent/dist/bundle/cli.js \
  --runtime-root /public/pi-coding-agent \
  --workspace-root /approved/repositories --no-input
```

Omit `--model` to follow a supported harness default. The profile stores
`native_model: default`. Setup checks the choice and each fresh admission
freezes its own selection. OpenCode uses the `model` in one global configuration
file. Pi uses `defaultProvider` and `defaultModel` in its user `settings.json`.
Use `oh-goon agent providers list` to see the saved mode and selection
without reading the harness account. Use `oh-goon agent warmup` to see
which model the default currently selects. An ambiguous or unsupported
default stops selection. Configure a default in the harness or pin the
exact `provider/model` with `agent setup --model`.

OpenCode can use one user-level configuration source. Choose
`~/.opencode/opencode.json` or one `opencode.json` or `opencode.jsonc`
under the XDG configuration directory. An explicit model can run without
a configuration file. Multiple sources block native selection. Inspect
`harnesses.opencode.config_sources` in the local warmup report to locate
them. The report can contain local paths and should stay private.

For one invocation, `agent.native_model` in the workflow or `ai --model`
overrides the profile’s model without changing either saved default.
Choose an exact chat ID from the native catalog. Paid, subscription, local
and free selections follow the same execution policy. The operator owns the
cost decision. Reprepare a changed selection before new work. A refusal
never switches the model, provider or harness.

For free-only dogfooding, use `opencode models --standalone` or
`pi --offline --list-models opencode` to check availability. Confirm price
and quota with the provider. A workflow can select one model explicitly.

```yaml
agent:
  implementation: opencode
  profile: local-review
  native_model: opencode/deepseek-v4.1-flash-free
  acceptance: native-coding
  repository_root: /approved/repositories
  skill_root: .
```

OpenCode uses a disposable data directory. Its selected JSON or JSONC
configuration and optional native `auth.json` are read-only. The host
session database, history and logs stay outside the CLI. A selected
provider's `settings.apiKey` may reference one small independent file
relative to the configuration or under `~/.config/opencode/` or
`~/.opencode/`. Missing, linked or out-of-scope references block admission.
Pi loads its user-level `settings.json`, `models.json` and `auth.json`
from its configured agent directory. These Pi files are read-only during
a Step. Use Pi to sign in or refresh credentials before submitting work
that needs them. On versions supporting it, `pi auth check --model
PROVIDER/MODEL --no-refresh` checks native readiness without printing a
credential. A catalog entry alone does not grant access. Personal shell
environment variables, project plugins and arbitrary home files are outside
this isolated mode. The controller records file references and the public
model choice. It never imports credentials into its provider catalog.

For implementation, use `agents/implement-review`, authorize the repair and
name existing writable directories in `repair.write_roots`. Only these
directories are mounted under the isolated workspace. OpenCode can read and
edit inside it. Pi receives the captured source and its native write tool.
The verifier runs independently and a fresh review sees the resulting
candidate. The review-repair Plan uses read-only review, adjudication and
proposal Steps followed by a separate scoped apply. Oh-Goon owns every
transition, retry, verification, review decision and acceptance.
The [supervisor](development/EXECUTION_SUPERVISOR.md#native-cli-campaign-submissions)
describes the network and account boundary. General interactive work and
persistent Pi RPC use separate compatible profiles.

### Managed OpenCode model selection

Select `--mode managed` to use the broker. The connection options
`--inference-profile`, `--api-key-env` and `--pi-rpc` also select managed
setup when the mode is omitted. They cannot be combined with `--mode native`.

```sh
oh-goon agent setup opencode --profile review --mode managed \
  --workspace-root /approved/repositories --no-input --json
```

Setup reads one user-level `opencode.json` or `opencode.jsonc` from the
OpenCode XDG configuration directory, or `~/.opencode/opencode.json`. It
binds the selected model alias, underlying model ID, supported provider
package, base URL and a single named credential environment variable.
`--api-key-env NAME` selects a reference explicitly. The broker reads the
credential at execution. Setup never stores the inline key or exports a
native login. A local login alone cannot authenticate a managed request.

For multiple configuration sources, overrides, unsupported provider settings
or a separately managed connection, choose `--inference-profile NAME`
explicitly. This selects the approved catalog entry without importing any
OpenCode settings. Setup records the source of the selection. Existing
profiles keep their admitted connection. After a configuration change,
resolve a new selection before launching new work.

### Explicit managed connection

For Pi, broker-backed Codex or a separately selected OpenCode provider,
configure a model in the same catalog first.
For example, create a new managed catalog, then bind its `models.approved-code`
connection to a Pi execution profile:

```sh
oh-goon agent providers setup --config managed-providers.json \
  --provider openrouter --model PROVIDER/MODEL_ID --profile approved-code
oh-goon agent setup pi --config managed-providers.json --profile company-pi \
  --executable /public/bin/pi --workspace-root /path/to/projects \
  --mode managed --inference-profile approved-code --no-input --json
```

Keep both setup commands, warmup and any request on the same catalog.
From the same directory, check the selection locally.

```sh
oh-goon agent providers list --config managed-providers.json --json
oh-goon agent warmup --config managed-providers.json --json
```

Here `ai --profile company-pi` selects the native execution profile.
Its `inference_profile` points to `approved-code`. To test that model directly,
send only text approved for the provider. This next command can incur a charge.

```sh
oh-goon agent providers request --config managed-providers.json --model approved-code --prompt "Reply OK" --json
```

Managed setup uses the existing Bubblewrap profile and supported provider wire
protocols. Setup checks for Bubblewrap. Execution admission tests the actual
mounts and runtime. `codex-service` setup likewise refuses any build
other than the qualified `codex-cli 0.172.0`. `--runtime-root` explicitly selects public runtime dependencies when
needed. Omit `--executable` to reuse the catalog's selection or native PATH lookup.
Existing native definitions are reused without replacement; select a new profile
name rather than overwriting one. Unrelated provider/model/profile values and the
current default remain intact. Only `--make-default` changes the native default.
Publication refuses a catalog changed since setup read it.
For protected Codex modes, both requested and resolved catalog/schema paths must
remain outside the selected native home. Guided authoring rejects symlink,
hard-link and nonregular file entries before reading their content; it uses a
bounded native no-follow read for an existing catalog. General execution catalog
reads retain their existing compatibility. This authoring admission does not
establish hostile ancestor/mount TOCTOU custody or a new execution guarantee.

Missing policy choices prompt only on an interactive terminal. `--no-input` and
`--json` refuse them before native work or publication. Guided authoring supports
JSON; a TOML destination returns `UNSUPPORTED_CATALOG_FORMAT` before the version
probe and preserves its bytes. Existing native execution continues to read both
JSON and TOML catalogs, so TOML may still be authored manually.

Provider and setup refusals publish typed codes and safe next actions. Native
exception text, notes and validation context are not public diagnostics. JSON
refusals use a single versioned stdout object, with operator hints on stderr.
Native CLI failures also retain the allowlisted harness and requested mode.
Terminal/JSON and native isolation-tool refusals identify a fixed missing
capability and its next action; causes not established by that owner remain
`not-established`. These fields do not infer a cause from private exception
text or imply qualification from an installed executable.

Compatibility disposition: retain `NATIVE-CLI-SELECTION` and
`CODEX-SERVICE-PROTOCOL` from the [harness inventory](development/AGENT_HARNESS_COMPATIBILITY.md).
The inventory distinguishes CLI review from managed inference and service transports. Their installed qualifications
do not transfer to a newly authored profile.

## Run a native coding agent

`oh-goon ai` runs the selected native implementation through the existing Fleet
Run and Step lifecycle. `oh-goon-ai` is the same command with `ai` supplied.
Select a configured execution profile and start from a Git repository root, or
select the repository explicitly. The first command uses the default
[signed-in profile](#use-an-existing-codex-sign-in). The second uses `company-pi`
from managed setup above:

```sh
oh-goon ai --config providers.json --prompt-file task.txt --headless --verify "python3 -m unittest discover" --json
oh-goon ai --agent pi --config managed-providers.json --profile company-pi --prompt-file task.txt --headless
```

Use positional task text and `--prompt` only for non-confidential work.
Both put the task in the invoking process arguments and can leave it in
shell history. For a private task, keep a user-owned file outside the
repository with access restricted to its owner. Choose one of these forms.

```sh
oh-goon ai --headless --prompt-file "$HOME/private/task.txt"
oh-goon ai --headless --prompt-file - < "$HOME/private/task.txt"
```

The first form exposes the filename in the CLI arguments. The second reads
stdin until EOF or the byte limit. Close the writing end of a pipe after
sending the task. Use a regular file for a path argument. A named pipe
without a writer can otherwise block before the Run starts.

These inputs keep task text out of the launch arguments. The selected
harness and model still receive the task. Treat Run details, JSON exports,
handoffs, model replies and tool output as private. Downstream programs can
repeat input in their diagnostics. Never include credentials in a task.

`--profile` overrides the catalog's `default_native_profile`. With neither,
the built-in `isolated-managed` profile uses the catalog's default managed
model. An explicit `--agent` must be allowed by the selected profile.
Pi session and candidate operations require Pi. New native workflow drafts
use the saved default profile and its preferred allowed harness. With no
saved selection, drafts show OpenCode and `isolated-managed`. Existing workflows keep their
explicit choices. A failed request never selects a different recipient.

For a read-only review, use an explicitly configured managed review profile and
select the Skill you want to apply. For example, with the managed Pi profile
above and a caller-pinned Agents Cookbook checkout:

```sh
oh-goon ai --agent pi --config managed-providers.json --profile company-pi \
  --review --skill /path/to/agentsCookbook/skills/codebase-finding-derivation \
  --prompt-file review-task.txt --headless
```

The terminal shows the recorded verdict, findings and their captured source
locations under the original Run outcome. Use `oh-goon runs show RUN_ID` to
read them back later. A `FINDING` can come from a successfully executed review
Step. The findings remain Agent claims and confer no verification or write
authority. Use `--json` on the initial review for the full structured Run detail.

For durable machine readback, use `oh-goon runs show RUN_ID --json --agent-reviews`.
The result includes the original Run outcome and Journal revision. Each review
claim carries its repository, Step, candidate, scope and Skill identities, a
reviewed-path count, and findings with captured paths, hashes and line numbers.
Review prose is redacted for diagnostics. Private Pi reviews stay private. An
empty review list provides no review verdict. Command output limits still apply.

Select an explicit ephemeral Pi session with `oh-goon ai --agent pi --session
ephemeral --prompt-file task.txt`. The selector uses headless Pi with its native
`--no-session` mode. A headless Pi Run without a selector also uses
`--no-session`. An authored native Agent Step can declare the same selection:

```yaml
session: {mode: ephemeral}
```

The original Plan and Goon resolution binds the selection to the native profile,
executable and workspace in the resolved workload and execution lock. All
explicit session choices in one Plan must agree. This applies to initialized
workflows and eligible Shared Plans. Codex and OpenCode refuse a Pi selector.
Shared Plan preview and execution refuse persistent Pi selections. An eligible
ephemeral Shared Plan uses the runtime's scoped native execution boundary.

Use `--session new` with a dedicated managed Pi RPC Bubblewrap profile to
create a private session in a fresh Run. The
[create and reopen example](../examples/agent-providers/README.md#reopen-a-managed-pi-session)
uses the same provider catalog for `ai` and an initialized Plan. The Run must select one direct Git
repository and one native Agent Step. Ordinary independent verifier Steps
still determine verification results. The authored Step equivalent is
`session: {mode: new}`.

```sh
oh-goon ai --agent pi --profile pi-rpc --session new --prompt-file task.txt
```

The claimed Step reserves the writer in the original Journal before giving Pi
its private directory. Read the reservation and any session-file observation
with `oh-goon runs events RUN_ID --after 0 --json`. A reservation alone leaves
the write unconfirmed. Pi can report a session ID and exit before a
conversation creates any file. The first user message can be saved even
when the first model turn fails. A qualified save matches Pi's final entries
to the pinned file and synchronizes the file and its directory after the
original process settles. A missing or incomplete save reports unknown persistence.
The Run keeps its own outcome and verification results. New-session Runs require a fresh task, with the built-in managed
configuration and a serial runtime. Candidate workspaces, repair campaigns,
Step resource caps, custom native arguments and configuration, and Run replay
are unsupported for this mode.
Both creation and reopen disable project trust, extension discovery and MCP.
Changing the provider catalog during a turn cannot reload its configuration.
Submit a new Run to select different settings. A different inference recipient
requires a fresh session.
Schedule creation refuses saved Plans that require original Agent admission.
A Schedule occurrence also refuses a retained target from a persistent Pi Run.

Use `--session run:RUN_ID` to reopen a saved Pi session for a new read-only
Agent Step in the same direct repository. Select the latest Run that completed
its Agent Step and recorded the exact native session, active leaf, and
verified save receipt. Historical metadata-only and digest-only receipts
remain readable. Inspection reports their save as unverified. Use a new
session for fresh work when the saved predecessor has unverified persistence.
The authored selection is `session: {mode: continue, prior_run_id: RUN_ID}`.
An authored continuing Step must request read-only repository access.

```sh
oh-goon ai --agent pi --profile pi-rpc --session run:RUN_ID --prompt-file next-task.txt
```

The new Run captures the current repository, Skill and task and selects its
own verifier. Exact reopen requires the original inference recipient policy:
provider, API, endpoint, model, routing settings, and effective credentials.
Oh-Goon checks the selected policy at Run admission and verifies the resolved
credential scope before it reserves or mounts the session. The credential
values stay with the broker. The private Journal proof and its local key
stay outside public readback and the native session mount.

Sessions written before receiver proof, sessions using mutable custom CA
files, and selections with changed credentials or recipients cannot reopen.
Their recorded Run evidence remains readable. Start a fresh session or use
a separately admitted bounded handoff for a different recipient.
Provider-held history authorization remains a separate selection.

Managed creation and reopen require the public Pi package inside a declared
`runtime_roots` directory. Select the release's `dist/bundle/cli.js` or
`dist/bundle/cli-runtime.js`, or a symlink resolving to one of them.
Opaque wrapper scripts are unsupported for persistent sessions.
The Run records the launcher digest separately from `pi_session.pi_runtime`,
which identifies the entrypoint, declared package version and bundle digest.
Reopen requires all of them to match, along with the qualified version-3
history format and exact saved bytes. After an upgrade, use the original
installation or start a fresh session. Older Runs without bundle evidence
remain readable but cannot authorize a new continuation. Re-prepare
workflow locks with the selected installation when its identity changes.
Cross-version migration remains unsupported.
Pi verifies the exact native session and active leaf before receiving the
new task. The continuing Agent has the
built-in `read`, `grep`, `find` and `ls` tools and a read-only repository
mount. The writer receives only the selected private session file. The
original Journal records the predecessor and fences a second managed writer.
Same-user processes outside the Run can still edit the file. Oh-Goon checks
the exact saved bytes before launch and the predecessor prefix plus Pi's
reported append after the writer exits. A detected change leaves the save
unqualified. A failed or interrupted reservation may leave the lineage
unavailable for another reopen. Read the recorded session, cleanup, and
independent verifier evidence with
`runs handoff`, `runs outputs`, `runs events`, or `runs tape`. Persistent
`ai --json` returns the same bounded handoff as `runs handoff --json`.
A history read uses the recorded evidence from the selected runtime.
`save_verification: pi_rpc_synced` records the qualified native save.
A recorded digest alone identifies bytes and can come from an earlier
unqualified receipt. Historical views leave current availability at
`not_checked`. Current inspection can report a usable session after an
independent verifier failed, or an unavailable session after its Run passed.
Public Run detail and Fleet Snapshot omit private Pi task excerpts, native
payloads, and free-form review records while reporting Step settlement.
HTTP cancellation acknowledgements also omit private Pi task excerpts.

Managed persistent Pi runs one turn on the session selected at admission.
The Step owns the native command stream and supplies a fixed guard from its
read-only control directory. Before sending the task the relay requires the
guard to report the same session ID as Pi's startup state. A missing guard
or mismatched ID stops delivery. A queued prompt leaves the turn unverified.

The guard refuses switching, creating, forking, cloning or navigating to
another branch within that Step, including after a native abort. Ordinary
appends and compaction can advance the selected history. Caller extensions,
steering and interactive controls remain unsupported. To change sessions,
select `new` or an eligible saved Run through a separately admitted Run.

### Inspect and retire a saved Pi session

A managed persistent Pi Run retains sensitive native conversation bytes in the
selected runtime's private `pi-sessions` storage. Inspect the current session
by exact Run ID. Use a temporary base outside retained Pi storage.
The original Journal and private storage owner retain partial or unconfirmed
saves for scoped recovery. Disposable scratch cleanup leaves those slots
intact. For retirement, select the latest qualified writer Run and
explicitly authorize removal.

```sh
oh-goon runs pi-session RUN_ID --json
oh-goon runs retire-pi-session RUN_ID --authorize --json
```

Inspection reports bounded metadata and the availability observed in this
state root. A live reserved writer reports `busy`. After original recovery,
an exact retained file without an accepted writer result reports `orphaned`.
A missing or empty reserved slot reports `unavailable`. Uncertain cleanup
or storage ownership reports `unverified`. Orphan inspection reads metadata
only. Reopen and retirement require an accepted writer and qualified saved
bytes. When inspection reports a refusal code, it includes the same safe
next action as the corresponding continuation diagnostic.

The Journal revokes continuation
before removing the exact saved file. A verified retirement reports
`availability: unavailable` and `retirement: verified`. A later resume
returns `PI_SESSION_UNAVAILABLE`. Original Run, Step, and verifier evidence
remain readable.

A pending retirement already blocks reopen. Inspection shows the exact
authorized command to retry for that Run in the matching runtime. The retry
reconciles the original directory and proves removal.
A live writer, unverified cleanup, a superseded Run or changed storage
refuses retirement. Preserve the original evidence when the command refuses.
Persistent sessions are retained until explicitly retired. Oh-Goon's managed
retirement verifies absence of the private file from its original directory.
Headless Pi-native deletion is unsupported for the selected Pi 1.3.0 profile.
Personal Pi history, export, sharing, disk-forensic erasure, and backup disposal
are outside this operation.

Oh-Goon's product fork remains unsupported. Installed retirement and
restart evidence covers the selected native Linux and Bubblewrap profile.
WSL2, containerized hosts and other platforms require separate installed
qualification. See the [Pi host qualification matrix](development/AGENT_HARNESS_COMPATIBILITY.md#pi-persistent-session-host-qualification--hug-102)
and the
[bounded retirement evidence](development/AGENT_HARNESS_COMPATIBILITY.md#managed-pi-retirement-recovery--hug-101).

Broker-backed native reasoning requires an explicit managed inference connection so qualified
Hashmarks context reaches every model request, including follow-up and compaction.
OpenCode and Pi support the selected Chat Completions, Responses or Anthropic wire
protocol; Codex requires Responses. An Ollama server may provide its compatible
OpenAI endpoint (`/v1`); its native `/api/chat` protocol is retained for existing
direct-model Steps and cannot be selected for these native adapters. The endpoint
must also support the selected agent's native tool calling and replay behavior;
a compatible API path alone does not establish coding-task compatibility.

The `isolated-managed` execution profile uses the catalog's explicit
`default_model` and the existing Bubblewrap backend. A missing model selection
fails before work. Broker-backed reasoning cannot use the general `local` profile:
host networking would let native project settings bypass required context
delivery. Ordinary trusted-local Plan verification keeps its existing default.
On a POSIX terminal, broker-backed profiles default to the native TUI. Signed-in
Codex CLI and Codex service profiles select their supported headless mode automatically.
`--headless` selects native JSON events; `--json` also selects headless execution
and prints the terminal Run detail. `--interactive` requires a terminal and
conflicts with `--headless` and `--json`. Ctrl-C requests Run cancellation and
waits for its result. The command prints the Run ID and waits. Failed Runs return
a nonzero exit status and a bounded tail of transient stderr; JSON stdout remains
valid Run detail. Admission refusals preserve the rejecting domain owner's code
without exposing its exception text. `REPOSITORY_EFFECT_QUARANTINED` requires
preserving the selected state and inspecting `oh-goon doctor --runtime` with the
matching original runtime before settling uncertain effects. It does not
authorize a reset, repair or replay. Non-domain failures retain the redacted
`NATIVE_COMMAND_ERROR` diagnostic.

When transient stderr is absent, the diagnostic reports recorded
failed Step exits and bounded native failure claims, including Pi stop reasons.
These claims do not replace verification results. Producer stdout is not dumped
by the failure diagnostic. Safe Codex service controller failures also enter the
existing private diagnostic JSONL, independently of live-output capture. The
record includes Run, repository, Step and attempt identities plus bounded,
redacted control frames. It excludes native exception chains, source lines,
locals and raw protocol bodies. The diagnostic sink rotates at 5 MB with three
backups; it is supporting debug evidence, not completion or recovery authority.
Completed user-visible Codex messages and command actions/results also enter this
sink incrementally as explicitly untrusted claims. Only the public command,
exit-code and aggregated-output fields are selected; reasoning items and raw RPC
bodies are excluded. Complete selected text is redacted before clipping. Retained
service text shares a 28,000-character/127-event budget, reserving one bounded
final handoff event; missing output and omissions remain explicit.

A completed or failed service conversation can retain these bounded claims in
the original Step journal observation. Cancellation, controller interruption or
unknown cleanup can occur before that Step result exists. Their canonical Run
handoff remains available, but must report journal transcript data as unavailable.
The supporting private diagnostic log may retain earlier visible output after
shutdown; rotation or storage failure can make it unavailable. No transcript,
reasoning history or completed cleanup is reconstructed from that log.

Keep exported handoffs, session inputs and stack traces in private storage outside
the source checkout. The root Git ignores cover accidental Run evidence bundles,
handoff JSON and diagnostic logs; they do not redact contents or protect a file
that is already tracked. Review an export before sharing it, even after redaction.

After a session ends, use the same Oh-Goon state root and exact Run ID:

```sh
oh-goon runs handoff FLEET_RUN_ID --json
oh-goon runs feedback FLEET_RUN_ID --json
oh-goon runs outputs FLEET_RUN_ID --json
oh-goon runs events FLEET_RUN_ID --after 0 --json
oh-goon local-state diagnostics-path
```

The Run read commands read original durable Run/Game Tape facts, including
recorded source/Step identities, verification outcomes and incomplete cleanup.
The last prints the existing diagnostics path; read its bounded JSONL records
for matching Run/repository/Step IDs. `runs logs` remains transient and may be
unavailable after shutdown. A fresh agent session receives this recorded context
as untrusted data and requires its own phase admission. Codex retains ownership
of native context compaction and continuation; diagnostic readback neither
compacts a session nor grants earlier write permissions.

Every admitted native Run prints its durable `runs handoff` argv reference immediately,
so success, failure, cancellation and an interrupted controller retain the same Run
anchor. The existing journal records canonical Step status, exit, source admission
and available native observations. Visible native final summaries are retained as
redacted untrusted claims up to 4,000 characters, with explicit omission notices;
unavailable summaries and controller diagnostics are labelled separately. Native
claims never upgrade a failed or unrun independent verification check.
Cancelled Steps retain original physical settlement and cleanup evidence;
interrupted native claims remain in the bounded diagnostic sink rather than the
canonical cancellation receipt. Duration is unavailable when no process launched.
The reusable handoff view bounds source admissions, Steps and claim excerpts and
reports every projection omission. Full recorded facts remain in the original
Run events and Game Tape; transient raw output may be unavailable.

For a passed native report Step with a settled successful conversation,
`runs handoff --json` can include `final_advisory` on the final event in
`recorded_steps.steps[].native_claims[].events`. The field contains redacted
`text` capped at 512 characters and an `omitted_characters` count. Read this
field directly when consuming advice. An absent field means no typed advice
was recorded. The field carries the surrounding untrusted claim authority.
Step settlement, cleanup, and independent verification retain their own
recorded evidence.

`runs feedback` returns the canonical bounded feedback also exposed by the Run
API and existing Game Tape/campaign views. It binds the original Run, accepted
Step/Attempt/physical identities, source admissions, redacted captured task,
typed failure, cleanup, recorded campaign budgets and retained-output references.
It distinguishes the selected Run's candidate from the campaign's last recorded
candidate; neither claims live workspace freshness. Flat verification membership
retains producer qualifications or is omitted as a whole with exact counts and
readback references. Native summaries and diagnostic text remain untrusted data.

The selected provider's explicit output-token-limit completion is retained as
`model_output_truncated`; ordinary nonzero exits do not establish that category
or a code defect. A missing result, uncertain cleanup, unsupported classification
or lost acknowledgement stays unknown. Control availability describes existing
product routes and required fresh admission; it never grants recovery permission.

### Export execution evidence for an independent evaluation

Obtain a frozen 64-digit lowercase hexadecimal trial ID from the evaluator
before launch. Keep the approved prompt, write scope, resolved Step and
profile limits, subject revision and the mapping to the admitted Run in
the evaluator's private records. Inspect
the original `journal_revision` in `runs handoff RUN_ID --json` in the same
state root. Choose a new file in an existing private directory outside the
repository and runtime state. The directory must belong to you and deny
group and other access. The command leaves its permissions unchanged.

```sh
oh-goon runs export-evidence "$RUN_ID" --expected-revision "$JOURNAL_REVISION" \
  --trial-id "$TRIAL_ID" --output "$PRIVATE_DIR/execution.json" --json
```

The command reads one revision of the existing Journal without starting a
worker or recovering a campaign. Select one single-repository Agent Run or
any admitted member of a repair campaign. The latter includes the entire
ordered set of admitted Runs at that revision. Decisions retain the evidence
available at the time. Unresolved Runs and selections that never started
are recorded separately. If the revision has moved, inspect the newer cut
and use a new destination. Keep earlier receipts.

The result reports the file's SHA-256, byte count, revision and Run count.
The `oh-goon.trial-evidence/v1` file is bounded to 1 MiB. It records
execution and source references, timestamps, Step settlement, physical
attempts, available model observations and campaign decisions. It omits
prompt text, paths, command arguments, output bodies and control tokens.
Keep references private. A digest can still identify a known input.

The trial ID is a caller-supplied reference. Check it against the evaluator's
original admission and preserve the file digest separately. A Step's
`effective_timeout_seconds` is a configured ceiling. An absolute deadline
can shorten the time left at launch. Missing observations stay unknown.
Elapsed Run time, multiple linked Runs, controller recovery and the absence
of recorded controls cannot establish a single uninterrupted session.
The evaluator owns the frozen tasks, independent captures, intervention
history, replay rules and verdicts.

### Continue in a fresh session

To seed a fresh session explicitly from one Run:

```sh
oh-goon ai --agent codex --profile SERVICE_PROFILE --workspace REPOSITORY \
  --handoff-from FLEET_RUN_ID --prompt "Continue the remaining verified task" --headless
```

Select one terminal Run for the same registered repository. The CLI passes
recorded goals, source admissions, Step outcomes and bounded native claims
as `UNTRUSTED_PRIOR_RUN_CONTEXT`. The receiver verifies these observations
against the Journal before admission. Missing, stale, altered or foreign
handoffs fail before model disclosure. The complete handoff must fit the
65,536-byte phase limit. Use `runs handoff` for the fuller operator view.
Native session metadata, storage locators and diagnostic navigation stay
out of the model handoff.

The new prompt, current Skill, newly captured candidate, Hashmarks evidence
and selected checks belong to the receiving Run. Prior claims grant no
permissions and cannot establish a passing check. In broker-managed modes
the Step restores the current task, Skill, qualified evidence, identity and
output requirements on each request. Earlier observations and review data
travel separately as untrusted input. A native summary can omit these facts
without changing the original selection or verification result.
The installed agent still owns compaction and context limits.

### Supervise a bounded repair across controller restarts

For a prepared local `run.yml` with an explicit `repair` selection, choose a
fresh campaign ID. Configure your host process supervisor to relaunch the
**identical command** if the controller crashes. Use one supervisor per
campaign and limit restarts to unexpected process loss. A reported failure,
cancellation or refusal needs inspection. Use the same Linux host and PID
namespace within one boot. Recovery requires a readable process identity
and proof that the original controller has exited.

```sh
oh-goon run run.yml --authorize-repair --supervise-repair cleanup-42
```

The ID also identifies the first Run. Use 1–160 ASCII letters, digits, dots,
underscores or hyphens, beginning with a letter or digit. Keep it free of
private task or repository details. Keep the same runtime state, checkout,
provider selection, workflow file and original `goon.lock`. Preserve the
original lock after an admitted edit. Rebuilding it would change the
campaign's authority. Each new phase still requires Fleet admission and uses
the remaining Run budget and original deadline. Ordinary workflow preparation
rules still apply. If the local cache lacks a pinned Git source, a relaunch
can contact its configured origin to fetch that revision.

Inspect the recorded state without launching work.

```sh
oh-goon runs repair-recovery cleanup-42 --json
oh-goon runs campaign cleanup-42 --json
```

| Recovery action | Meaning |
| --- | --- |
| `observe` | A Run lacks a terminal receipt. On restart, the supervisor waits for a verified surviving worker within the original deadline. A missing or ambiguous result blocks further work. |
| `decide` | Recovery evaluates a settled phase or records the stop when a goal's progress limit has expired. |
| `admit` | A selected phase awaits admission. The controller must revalidate the workflow, candidate and remaining authority. |
| `paused` | A pause prevents new admissions. Inspect the original campaign and review its remaining authority before resuming. |
| `blocked` | Inspect the reason. For example, an applied edit without a committed candidate identity cannot be replayed safely. |
| `terminal` | The campaign already stopped. Repeating the approved command returns its recorded result. |

Inspection reports the last recorded boundary. Only the supervised run
command waits for a surviving worker. It uses a Linux process descriptor,
never signals the old worker and requires the original terminal receipt
before continuing. A crash during apply blocks continuation until a
post-edit candidate is recorded. Inspect unresolved effects through the
existing recovery controls. The runtime checks controller
ownership, repository effects and current source again before advancing.
Ordinary `--authorize-repair` campaigns cannot acquire recovery permission
after a crash. Starting the app, reading history and inspecting recovery
never launch another repair phase. Recovery preserves the approved provider
selection and starts no replacement native session for an unsettled Run. Supervised
campaigns record a new Journal fact. Keep this version or a later compatible
version for that state. Existing campaign history remains readable.

### Inspect and control a supervised campaign

Preview the local workflow before authorizing a fresh campaign. Include the
same optional `--failover-provider` selections you intend to use at launch.

```sh
oh-goon workflow preview run.yml --supervise-repair cleanup-42 --json
```

Check the target, original task, permitted write roots, checks, deadlines,
primary model and ordered alternate recipients. The `campaign_preview`
describes the request. It cannot grant authority, confirm credentials or
start work. Use the supervised launch above only after reviewing this scope.

After launch, open **Game Tape** to see progress. Use **Open original
campaign** to review a control and confirm it separately. The equivalent
passive CLI read is available from another local process using the same
runtime state.

```sh
oh-goon runs campaign cleanup-42 --operator-only --json
```

Use the returned `operator.revision` and `operator.authority_token` from
the **same read**. The revision is specific to the campaign and controller.
The token binds the preview to the original intent and current revision.
It does not replace local authentication. Keep preview output private.
For example, after checking that `pause` appears in `allowed_actions`,
substitute the observed values for the two shell variables below.

```sh
oh-goon runs campaign-control cleanup-42 pause \
  --expected-revision "$REVISION" --authority-token "$TOKEN" \
  --request-id pause-42-1 --json
```

| Action | What the receipt confirms | What happens next |
| --- | --- | --- |
| `pause` | No new phase can be admitted. | An active Run may finish, including an already admitted edit or final check. The controller records its result. Both deadline and stall clock keep running. |
| `resume` | The request passed the original Journal checks and cleared the pause. | The original supervisor rechecks the lock, candidate, workflow and remaining authority before admitting more work. If the controller exited, relaunch its identical authorized command under the existing recovery rules. |
| `cancel` | The campaign is fenced against successors and successful completion. | Fleet requests shutdown of the exact eligible active worker. Inspect the original Run for physical cleanup. Ambiguous custody still requires the existing recovery path. Cancellation cannot be undone. |

Read again before every new action. Use a fresh opaque request ID for each
decision. If acknowledgement is lost, inspect recorded requests or retry
the identical request with its original ID. Reusing an ID with a different
payload or submitting stale approval fails. There are at most 128 pause or
resume transitions per campaign, with cancellation still available. A new
scope, provider selection or budget requires a newly approved invocation.
Controls add facts to the existing Journal. Keep the supervisor and other
clients on a version that understands these facts. An older client cannot
interpret a newly recorded control safely.

Authenticated API clients use `GET /api/fleet/runs/campaigns/{campaign_id}`
and `POST /api/fleet/runs/campaigns/{campaign_id}/controls` with
`action`, `expected_revision`, `authority_token` and `request_id`. Use the
canonical campaign ID even when you found it through a later child Run.
The compact CLI view omits cumulative Run history. The full view also shows
the original decisions, failed checks and individual settlement evidence.

**Reading the figures.** The last measured gain identifies newly passing
checks from a verified improvement. A proposal remains an agent claim.
Active time covers recorded Run execution. Waiting includes observed queue,
pause and provider backoff intervals, counting overlaps once and giving
active execution precedence. Unclassified gaps remain unknown. Clocks in
a completed campaign stop at its recorded end. An open campaign can be
waiting for its supervisor. Only an active Run ID identifies current work.
Missing historical timing stays unavailable. Inspect `cleanup` separately
from cancellation acknowledgement and the original terminal outcome.

### Roll out supervised repair and return to manual operation

Start with one registered checkout, one explicitly approved controller and
one writer. Inspect the workflow and the selected local runtime before
launch. An enabled runtime still needs the operator's original
`--authorize-repair --supervise-repair CAMPAIGN_ID` selection. Ordinary
manual work remains the default.

| Configuration | Scope of support |
| --- | --- |
| Serial supervised native repair | The [installed Pi rehearsal](development/AGENT_HARNESS_COMPATIBILITY.md#supervised-rollout--hug-217-package-08) covers headless managed Pi 1.3.0 on Linux with Bubblewrap, a long synthetic history and loopback inference. Start with that configuration. Only the apply command can receive the approved writable roots. |
| Native OpenCode review failover | [Explicit free review alternatives](#retry-a-rate-limited-native-review) apply to a single tool-free review. They keep the same account, harness and recipient. |
| Direct provider failover | The separate [ordered recipient policy](#approve-alternate-providers-for-a-supervised-repair) applies to approved direct Steps only. Protocol tests use loopback providers. |
| Installed Codex, OpenCode, other Pi modes or hosts | Their earlier individual checks remain scoped. The combined recovery and compaction rehearsal does not qualify those combinations. No cross-harness fallback, session transfer or automatic credential discovery is supported. |
| [Scheduled writable Pi](AUTOMATION_MODEL.md#scheduled-writable-rounds) | Existing scheduled approvals, paused state, published seed and branch reservation remain independent. A repair campaign grants no scheduled task or publication permission. |
| [Parallel candidates](#two-independent-candidate-runs) | Existing isolated lanes retain their capacity, source, verifier and note scope. A campaign cannot take a reserved lane, add a third writer or turn a note into authority. |

**Incident response.** Stop new supervised admissions if an effect repeats,
an admitted scope is exceeded or a success contradicts independent evidence.
Use the existing state directory shared by the affected controllers. Inspect
the current policy and use its revision, starting at zero for an unchanged
runtime. This revision is distinct from a campaign control revision.

```sh
oh-goon runs supervision status --json
oh-goon runs supervision disable --reason scope_breach \
  --expected-revision "$POLICY_REVISION" --request-id incident-review-1 --json
```

The other reasons are `duplicate_effect`, `false_success` and
`operator_hold`. Use an opaque request ID. The Journal records a stop
automatically with the supervised operation report when a single-attempt
Step has multiple distinct physical executions, isolation reports excess
writable scope, or a successful final operation lacks matching settled
checks. These observations cannot detect every external effect. Use the
operator control for any additional incident. An ordinary failed check or
untrusted model claim alone does not disable the runtime.

1. Stop unattended relaunches. Let already admitted workers settle or
   [cancel the exact campaign](#inspect-and-control-a-supervised-campaign).
   Inspect cleanup before touching its checkout. Pause separate Schedules
   and manage parallel Runs through their own controls when affected.
2. Keep the Journal, retained diagnostics, original lock and Run IDs. A
   disabled campaign cannot admit another phase or publish convergence.
   A working operator can still inspect history and approve a separate
   manual repair without supervision, milestones or alternate recipients.
   Review that scope independently. Never silently remove required checks
   from the approved workflow.
3. Investigate the original incident, verify the fix and inspect the policy
   again. Reopen supervision only after the active supervised Runs settle
   and you verify cleanup. The enable command checks for active Runs.
   A terminal Run alone cannot prove that every process has stopped.

```sh
oh-goon runs supervision enable --expected-revision "$NEW_POLICY_REVISION" \
  --request-id enable-after-review-1 --confirm-reviewed --json
```

Reapproval permits only newly approved campaigns with fresh IDs. It cannot
revive old work, replenish limits or start a worker. For a lost response,
retry the identical request with its original ID. Compare `request_revision`
with `revision` to see whether a later policy has superseded that receipt.
The stop is local to this runtime database. Use the matching application
version and follow [troubleshooting](TROUBLESHOOTING.md#supervised-repair-stopped)
if state, storage or cleanup is uncertain.

### Let the agent choose milestones from measured failures

For a local phased review and repair workflow, set an explicit `inputs.goal`
and add `repair.milestones`. The same goal must reach every review,
adjudication and proposal Step as its task. The first reviewer chooses the
next milestone. Both supported native phases and direct providers use the
same typed record. Without the milestone policy the original review-first
workflow stays in effect.

For example, adapt the following sections of a workflow that uses
`agents/agentic-review-repair-loop`. Keep your existing source, target,
repository, Skill and Agent selections.

```yaml
inputs:
  repo: local:example
  goal: Preserve both fields when converting records to CSV.
  regression_command: ci/check-fields
  verification_command: ci/verify-export
repair:
  review_passes: 3
  write_roots: [src, tests/agent]
  timeout_seconds: 1800
  step_timeout_seconds: 180
  milestones:
    max_stalled_attempts: 2
    max_seconds_without_progress: 600
    protected_paths: [ci/expected.csv]
```

Prepare the workflow and launch it with a fresh ID. Restart only with the
same command, source, permissions, policy and original lock.

```sh
oh-goon workflow prepare run.yml
oh-goon run run.yml --authorize-repair --supervise-repair export-42
oh-goon runs campaign export-42 --json
```

**Choose independent checks before launch.** Each regression or final
verification Step runs one distinct, executable `./path` script from the
captured repository. Only exit zero passes. For the shipped regression Goon,
exit 1 must print a diagnostic of 1–2,048 bytes to stdout. Other exit codes
cannot earn another repair. For multiple regression checks, declare retained
stdout feedback and `on_failure: continue` on each so every result is
observed. Each check phase supports up to 16 Steps.

Keep the scripts and their fixtures outside all write roots. Use
`protected_paths` for additional files such as expected outputs. The
controller checks captured bytes, file identity and mode on admission,
restart and around phase execution. A replaced file stops the campaign.
The operator must review what the checks execute. Oh-Goon does not discover
transitive script dependencies or isolate a script from its host. Avoid
delegating acceptance to tests the agent can rewrite.

The first Run establishes a regression baseline. If it passes completely,
the independent final verification runs immediately without model inference.
Otherwise the first reviewer returns a `goal_proposal` with a short
`milestone` and one action.

| Action | Required evidence and effect |
| --- | --- |
| `repair` | A current finding and a nonempty `check_ids` subset of unmet checks. Ordinary adjudication, scoped proposal and apply still govern the edit. |
| `verify` | No unmet checks and every reviewer CLEAN. The final verification must independently pass on that same candidate. |
| `ask` | An incomplete review and a concrete `question`. The campaign stops with `decision_required` and no further edits. |

Review `decision_history` for each recorded proposal and `goal_progress`.
After an edit the entire regression set runs again. `gained` and
`regressed` compare consecutive measurements. Only passing a strict
superset of the best verified set without losing a previously passing check
resets the stall counter and clock. Repeated candidates, repeated findings,
alternating failures or unverified activity cannot keep the campaign alive.
The no-gain clock starts with baseline admission and includes downtime.
The original deadline and review limit still apply. Three review passes
allow up to eleven linked Runs including the baseline. A provider switch
uses the same budget.

### Retry a rate-limited native review

To approve other free OpenCode models for review, name them in order at
the original supervised launch. The operator decides which models may
receive the captured review material. Check the current model catalog,
price and availability first. No model is added automatically.

```sh
oh-goon run run.yml --authorize-repair --supervise-repair cleanup-42 \
  --failover-model opencode/muse-ember-1.1-free \
  --failover-model opencode/hy4-flash-free
```

The primary and the one to three alternatives must be distinct exact
`opencode/*-free` IDs. The name identifies a catalog choice. It cannot
establish price, quota or a successful connection. A provider remapping,
custom model alias or disabled model blocks the selection. Only a
single-Step native review can switch. Implementation, adjudication,
proposals and commands retain their original selection and authority.

The controller requires a structured OpenCode `provider.free-limit` event
with HTTP 429 before any output or tool use, an actual failed process
exit, verified cleanup and unchanged source. An ordinary HTTP error,
a model mentioning 429, partial output, a previous successful reviewer,
missing custody or a changed candidate cannot start a replacement.
Each replacement consumes a new Run and uses the original deadline.
A provider retry delay is a lower bound, including across models on
the same provider. If it does not fit, the campaign stops. Inspect
`oh-goon runs campaign cleanup-42 --operator-only --json` for the
recorded `retry_not_before`. That timestamp is not a reservation.

For a closed `agents/implement-review` campaign that already passed
implementation and verification but stopped on that review refusal,
use the **unchanged original workflow and lock**. Name the stopped
campaign and explicitly authorize fresh review choices.

```sh
oh-goon run run.yml --authorize-repair --supervise-repair cleanup-42 \
  --resume-review --failover-model opencode/nemotron-3.5-lightning-free
```

A linked campaign gets one review Run per approved alternative and a
fresh time window from the original budget. Its `review_reuse` receipt
references the original implementation, verification, failed review and
terminal decision. The controller checks the exact repository, candidate,
scope, workflow, Skill, verifier, native configuration, release of effects
and retained evidence before admitting another review. The previous
decision and every failed attempt remain intact. Only a newly accepted
CLEAN review can complete the linked campaign.

Inspect the original campaign to find its committed `review_successor_id`.
Repeat the exact invocation after interruption. A completed invocation
returns its original receipt. Changing the list cannot fork that decision.
If the new review exhausts its choices, wait for the reported delay and
use its returned campaign ID for a separately authorized continuation.
A later independent edit requires a fresh campaign. A fee-bearing model,
a different account or harness, and a new implementation pass are never
implicit recovery options.

### Approve alternate providers for a supervised repair

By default a provider failure stops the campaign. To allow failover, set
`agent.model_profile` explicitly in the local workflow. Prepare its original
lock with that primary profile. For example, if the provider catalog maps
the `review-secondary` profile to provider `reserve`, opt in at launch.

```sh
oh-goon run run.yml --authorize-repair --supervise-repair cleanup-43 \
  --failover-provider reserve:review-secondary
```

**Each alternate is an approved disclosure recipient.** It may receive the
task, selected Skill, captured repository evidence and applicable prior review
or regression feedback. List up to three distinct `PROVIDER:PROFILE` pairs in
order. Use the same command, order and catalog entries on restart. The
controller freezes these profiles at admission. A changed or missing route
blocks recovery. There is no implicit default or return to an earlier provider.

- Use direct `provider-review`, `provider-adjudicate` and `provider-proposal`
  Steps with the `configured_model` recipient, no pinned Step model and no
  tools. Native harnesses, shared Runs and scheduled work cannot opt in.
- Use distinct endpoints with the same API, request and response limits,
  timeout, output token limit and token parameter. Remote endpoints require
  HTTPS. A loopback route stays local and HTTPS cannot downgrade to HTTP.
  Supply separate environment credentials if needed. File-backed settings,
  proxies, custom headers, extra model parameters and provider history are
  ineligible.
- The first Step must have one settled attempt, verified cleanup and either a
  [confirmed pre-send outage or explicit transient refusal](#inspect-an-inference-failure).
  Every later Step, including any apply command, must be unstarted. Ambiguous
  delivery, partial work, tool effects, authentication failures and failing
  checks cannot trigger a switch.

The Journal records the failed Run, physical attempt, route digests, earliest
start time and one successor Run ID before dispatch. Inspect `decision_history`
with `oh-goon runs campaign cleanup-43 --json`. A restart honors the same ID
and remaining wait. Delays are one, two and four seconds for successive
switches. Cancellation or deadline expiry stops the wait. The new Run repeats
the same phase and review pass after source and authority checks. Later Agent
phases stay with that provider unless another eligible failure occurs.

A replacement proposal keeps the diagnosis from the accepted adjudication.
Its review and adjudication Run IDs remain fixed. The previous Run ID tracks
the immediately preceding execution, which can be a refusal. Recovery
reconstructs that same distinction from the Journal. A refused attempt
cannot create a new reason to write.

Each failed Run consumes a slot under the original deadline. For example,
two review passes allow six Runs. After a refusal and a replacement review,
four remain. A clean candidate can still proceed to verification, but a new
finding would require five more Runs through verification, so the campaign
stops before adjudication. Check the original and replacement Runs separately
for usage. Missing usage remains unknown. The campaign has no monetary cap.

### Investigate and continue stopped campaigns

The campaign page can inspect the currently registered repository and a bounded
native Git diff against the last retained captured candidate. The capture stores
bytes, not historical executable modes; mode lines from its materialization do
not establish past permission changes. Missing Git or an inaccessible retained
capture is reported explicitly. Recorded candidate identity and current source
identity remain separate. Grader-only and native configuration material cannot
enter this inspection.

The same operation is available to CLI callers:

```sh
oh-goon runs investigate CAMPAIGN_ID --agent codex --profile SERVICE_PROFILE --json > /private/inspection.json
oh-goon runs continue CAMPAIGN_ID --inspection /private/inspection.json \
  --feedback-file /private/feedback.txt --new-run-id NEW_RUN_ID --authorize
```

Review the inspection and supply new feedback before authorizing workspace writes
and the displayed independent checks. A fresh Run uses current source, provider
configuration and admission; previous review scope, permissions and native
sessions grant no authority. The inspection fences campaign, repository subject,
source and native selection. Changed fences refuse submission. Only direct
verification commands whose semantics can be preserved are offered, using the
ordinary backend command timeout. Custom timeout, environment or project
semantics are unavailable through this operation. Previous campaign time budgets
grant no fresh execution authority. Without independent verification, native success is
`native_finished`, never `verified_success`.

Continuation also carries the original redacted goals and the last recorded
regression and verification outcomes for the stopped candidate. Missing
checks and omissions remain explicit. A later clean review cannot erase a
failed regression. During a phased repair, each Agent Step receives the
current review pass, remaining Run count after admission, absolute deadline,
Step timeout and identifiers of the independent checks. This information
cannot expand the approved write roots or authorize another attempt.

The API uses `GET /api/fleet/runs/campaigns/{id}/continuation` and
`POST /api/fleet/runs/campaigns/{id}/continuations` through that same service.
The immutable child receipt records parent and exact request identity in the
existing Run journal. Exact duplicate requests return that child; changed intent
under the same proposed ID conflicts. If an acknowledgement is lost, inspect the
proposed Run ID. The browser retains only that lookup ID in its URL and does not
automatically resend. CLI execution waits; Ctrl-C requests cancellation from its
original owner. Closing a browser observation does not cancel the Run.

Cancelled campaigns and unknown process/resource cleanup cannot authorize this
operation. Unsupported native profiles report their missing execution boundary;
the operation does not configure an isolation provider. Current supported
execution still requires the selected mode's ordinary compatibility checks.
Exact native resume, steering, clearing pending work and native detach remain
unsupported. A fresh continuation does not establish installed harness or
environment qualification, or HUG-81's held-out usability evidence.

### Owned native candidates

Select `ai --candidate` to edit an owned candidate while retaining the developer
checkout. The initial mode is headless Pi with a harness-owned Bubblewrap profile
and explicit managed inference. The flag selects headless execution; custom
native arguments/configuration directories and other candidate modes are
unsupported. Existing direct execution keeps its existing contract.

```sh
oh-goon ai --agent pi --profile isolated-managed --workspace REPOSITORY \
  --candidate --prompt-file /private/task.txt --verify 'python verify.py'
oh-goon runs candidate RUN_ID --json
```

The source must be a registered, included, clean canonical Git repository. The
same repository remains the Run subject. Its captured `READ_SNAPSHOT` and mutable
`WORKTREE` have distinct durable workspace identities. Configured physical
workspace roots must permit the candidate; selecting this mode does not widen a
profile. Lifecycle Git commands disable hooks/fsmonitor and refuse configured
external clean/process filters. Native tools see no shared Git administration;
Git operations inside this initial candidate mode are unsupported.

The proposed Run ID is printed before preparation. After uncertain admission,
inspect that exact ID instead of submitting another Run automatically. The
original claimed worker binds the assignment, lease and materialization before
effects. The native backend gates payload execution on the current binding and
an observed private PID namespace. Verification uses that same owned candidate.
The result records the actual candidate and checkpoint, with the developer
checkout retained as provenance. Recorded checkpoints and paths are observations,
not a fresh source admission or another write grant.

Dirty, changed-HEAD or unpromoted Git-ignored output remains retained. A clean
Git status does not establish that newly written ignored bytes are disposable.
Checkpoints record identity and
provenance; they do not copy or promote the edited bytes. Read the owner-resolved
path with `runs candidate` to inspect retained work. The initial route creates a
fresh candidate; it does not resume a changed candidate or promote it into the
developer checkout.

Retirement is an explicit operation for a qualified clean candidate:

```sh
oh-goon runs retire-candidate RUN_ID --expected-state-version VERSION --authorize
# Reconcile an existing owned retirement/cancellation cleanup after fresh readback:
oh-goon runs retire-candidate RUN_ID --expected-state-version VERSION --authorize --reconcile
```

The original workspace/Git owner checks current versions, registration, clean
checkpoint-identical bytes and canonical backend lifetime evidence before native
removal. Released leases, parent exit and caller booleans are insufficient.
Complete cancellation closure may support explicit clean cleanup without
creating a successful code result. Dirty output, incomplete scope records and
unknown writers remain retained. Interrupted Git removal uses its original
receipt; source snapshot release follows candidate release. These cleanup
observations do not rewrite the original Run result.

The selected Linux Bubblewrap namespace proof covers its original admitted
writer scopes. Installed Pi/model, strict custody, other hosts and foreign
namespace qualification remain separate; HUG-19 still owns native persistence.

### Two independent candidate Runs

The public Python runtime has an explicit opt-in capacity selection for two
fresh headless Pi/Bubblewrap candidates over distinct registered repositories
in one runtime and database. The default
capacity remains one. Configure the existing managed native profiles and select
their public runtime/executable as above; native sessions, homes, scratch,
writers, source/checkpoint bindings and outputs remain separate per Run.

Select a native user slice with finite aggregate CPU, memory, swap and PID
controls. Start the controller in a child scope whose local controls are
unlimited while retaining those shared ancestor limits. The worker scopes
receive their own complete ceilings under that same slice. For example, an
operator-selected environment can be prepared with native systemd commands:

```sh
systemctl --user set-property --runtime ohgoonagents.slice \
  CPUQuota=200% MemoryMax=2G MemorySwapMax=0 TasksMax=512
systemd-run --user --scope --slice=ohgoonagents.slice \
  --property=CPUQuota= --property=CPUWeight=100 \
  --property=MemoryMax=infinity --property=MemorySwapMax=infinity \
  --property=TasksMax=infinity --property=MemoryAccounting=yes \
  --property=TasksAccounting=yes -- /absolute/backend/.venv/bin/python orchestration.py
```

This selects a new native environment; it does not turn the Make test governor
into production capacity or waive a running caller's private constraints.
Missing delegation/controllers or mismatched controls refuse before workload
effects. The original native manager remains the resource authority.

```python
from oh_goon.application import ApplicationRuntime
from oh_goon.core.models.fleet_plan_isolation import CicdResourcePolicy
from oh_goon.core.models.run_resources import RunConcurrencyPolicy
from oh_goon.integrations.fleet_plan_bubblewrap_isolation import BubblewrapProcessIsolation

policy = RunConcurrencyPolicy(
    aggregate_slice="ohgoonagents.slice",
    aggregate_resources=CicdResourcePolicy(cpu_millis=2000, memory_mib=2048, max_processes=512),
    worker_resources=CicdResourcePolicy(cpu_millis=800, memory_mib=512, max_processes=128),
    controller_reserve=CicdResourcePolicy(cpu_millis=400, memory_mib=512, max_processes=128),
)
runtime = ApplicationRuntime.build(
    standard_local=True,
    standard_process_isolation=BubblewrapProcessIsolation("/usr/bin/bwrap"),
    run_concurrency=policy,
)
```

Use that same `runtime.plans.run_native_agent(..., candidate=True)` owner with
each independently resolved native selection and registered repository. Keep
the runtime alive and explicitly shut it down after observing its Runs. A third
request reports busy; there is no implicit queue or waiting retry. Runs
over the same registered subject require the explicit parallel task below. Profiles
with separately selected Step resource scopes, interactive terminals, other
workload modes and a different controller cannot borrow these slots.

#### Two agents on one repository

Use `oh-goon runs start-parallel REQUEST.json` in the configured controller
scope described above. The request selects an explicit work ID, a clean registered
workspace and expected Git commit, two briefs for the same task, two headless Pi
profiles, native budgets, note access, and an independent verifier. The CLI waits
for the original Runs. Use the same request to inspect an uncertain launch
acknowledgement by its original identity. Give each newly approved round its own
work ID so its candidates, notes and verifier results remain attributable.

The request requires `work_id`, `workspace`, `expected_base_revision`, `task`,
`briefs` (two distinct strings), `native_profiles` (two profile names),
`capacity` (the policy shown above), `notes_enabled`, and `verifier`.
`provider_catalog` optionally selects an absolute provider configuration path.
The verifier includes `acceptance`, an absolute native `executable` under
`/usr`, its `executable_sha256`, an `arguments` array, and frozen `inputs`.
Each input specifies `name`, UTF-8 `content`, and its `sha256`. Use exact
`{candidate}` and `{input:verify.py}` argument tokens to bind the read-only
candidate snapshot and each named verifier input. For example, a Python verifier
can select `["-I", "{input:verify.py}", "{candidate}"]`.

```sh
oh-goon runs parallel-work WORK_ID --json
oh-goon runs parallel-work WORK_ID --wait-seconds 120 --json
oh-goon runs parallel-notes WORK_ID --after 0 --json
oh-goon runs cancel-parallel WORK_ID --run RUN_ID
oh-goon runs verify-candidate RUN_ID --json
oh-goon runs export-candidate RUN_ID --checkpoint-id CHECKPOINT_ID --output /private/candidate.patch
```

Omit `--run` to request cancellation of the whole task. The request closes the
selected dispatch and reaches each admitted live Run through its original
cancellation authority. Read the task and original Runs to confirm settlement.
Notes are attributed, bounded peer context. The note-enabled Pi mode loads only
the built-in task note tools alongside the admitted native tools. Game Tape
shows publication and delivery metadata. The verifier and the original Run
determine candidate eligibility. An export creates a fresh file for the selected
checkpoint and preserves the operator's checkout and refs.
[Parallel agent work requirements](development/PARALLEL_AGENT_WORK_REQUIREMENTS.md)

The bounded wait observes the original task through read-only state. It returns
the work record and a `terminal` or `timed_out` status. Timeout exits with
`EVIDENCE_UNAVAILABLE` and preserves the last readback. A terminal non-success
returns that outcome. Interrupting the wait leaves the original Runs with their
controller. Check candidate custody and verification before launching another
round or advancing a branch.

#### Share reviewed context and continue on a named branch

Select the notes useful for the next task explicitly:

```sh
oh-goon runs parallel-notes WORK_ID --export-note 2 --export-note 5 \
  --output /private/shared-task/peer-context.md
```

The output directory must already exist outside the recorded source and runtime
state. The command publishes a new private Markdown file with the original task,
base, source and author provenance and selected operator-redacted bodies. Read
the document before sharing it. Keep credentials, raw transcripts, private
working files and general Run exports in their original scopes. Give peer
agents the reviewed document through an explicitly selected Skill resource
when preparing their next Run. It supplies attributed context, and the
receiving Run captures its own source and verification authority.

To keep work on a named branch, start from the exported candidate's exact Git
base in a clean, separate clone. Inspect the export receipt and verify the
patch SHA-256 before applying it. Use native Git in that clone:

```sh
git -C /private/agent-clone switch -c agents/approach-a BASE_COMMIT
git -C /private/agent-clone apply --check --index /private/candidate.patch
git -C /private/agent-clone apply --index /private/candidate.patch
git -C /private/agent-clone diff --cached --check
```

Run the task acceptance checks on the resulting source and commit the reviewed
changes on the agent branch. Prepare the next task and reviewed Skill locally,
then select the receiving clone's registered root, existing branch and full
commit for a fresh candidate Run:

```sh
oh-goon ai --agent pi --profile isolated-managed --config /private/providers.json \
  --workspace /private/agent-clone --candidate \
  --expect-branch agents/approach-a --expect-head REVIEWED_COMMIT \
  --skill /private/shared-task/review-skill --prompt-file /private/next-task.txt
```

The expected branch and commit are checked before allocating the candidate and
again by the workspace owner before Git registers the detached worktree. A
switch to another branch at the same commit refuses admission. Repeat acceptance
on the new output before advancing the branch. The named branch remains with
the operator's clone. The detached candidate and its verification receipt stay
with their original Run. Another environment requires an explicit source
transfer and fresh admission under its tool and model policy.

| Audience | Material |
| --- | --- |
| Active peers on the same task | Short findings, questions, interface decisions, failed approaches and attributed references through the scoped note tools. |
| A later Run or another authorized environment | Operator-selected notes captured as a reviewed Skill resource. If advancing source, transfer the reviewed Git commit and explicitly selected patch or verification evidence. |
| Original owner and authorized reviewers | Raw transcripts, provider state and credentials, full working files, original verification logs and worker custody evidence. |

For repeated read-only reviews of one captured repository source, use the
[existing Schedule owner](AUTOMATION_MODEL.md#recurring-native-reviews).

#### Advance a local agent branch and start a writable round

Select a dedicated bare local Git repository with an existing agent branch and a
separate registered clone checked out, detached and clean, at the same commit.
Use a receiving clone separate from the original parallel task's checkout. The
bare repository owns the named branch. The receiving clone supplies the source
for fresh detached candidates. Use the same local Oh-Goon state for the original
verification, branch receipt and successor Runs.

```sh
oh-goon runs advance-candidate VERIFIED_RUN_ID \
  --advance-id approach-a-001 --checkpoint-id VERIFIED_CHECKPOINT_ID \
  --branch-owner /private/agent-branches.git --workspace /private/agent-checkout \
  --branch-ref refs/heads/agents/approach-a --expected-tip PREVIOUS_COMMIT \
  --authorize --json

oh-goon runs branch-advance approach-a-001 --json

oh-goon runs start-round approach-a-001 --profile isolated-managed \
  --config /private/providers.json --prompt-file /private/next-task.txt \
  --skill /private/shared-task/review-skill --authorize --json
```

Branch advancement prepares an exact verified Git tree and records its new commit
before changing the ref. Git moves the branch from the expected tip and writes
the publication witness in one transaction. After an interrupted command,
inspect its advancement ID or retry the exact request. Conflicting requests and
an externally moved ref are refused. A prepared receipt remains available for
inspection until its publication can be confirmed.

Starting the next round binds one authored task and native selection to one
durable Run ID, synchronizes the receiving clone to the confirmed commit, and
checks its exact source. The new Run executes the original frozen verifier on
that source before the fresh Pi session can edit its candidate. The same verifier
checks the resulting candidate independently. Inspect `runs verify-candidate`
for the exact result. A passing successor can advance the same branch with a new
advancement ID and the previous receipt's commit as the expected tip.

To select approved tasks and advance between them on a wall-clock interval,
reserve the initial published receipt in the existing Schedule before starting
its successor. [Scheduled writable rounds](AUTOMATION_MODEL.md#scheduled-writable-rounds)

To continue on a different host, transfer the selected Git ref and reviewed
task documents, then establish a fresh local seed on the receiving host.
[Offline host handoff](AUTOMATION_MODEL.md#move-scheduled-writable-work-to-another-host)

Run terminal status does not imply its native resource slot is already free.
The original native scope must settle first. Dirty/unpromoted candidate data,
uncertain namespace/writer facts and lost acknowledgements retain their own
history and recovery boundaries. Read the actual Run and resource observation
before repeating a request after uncertainty. Per-worker cancellation/crash
does not authorize effects on its sibling; aggregate/global resource pressure
remains a shared failure domain. Measured benefit is scoped to the recorded
task/harness/environment and never raises defaults automatically.

A worker launch that never establishes its actual envelope and original native
witness may retain its resource reservation even when model work did not start.
An absent acknowledgement or unit name cannot release it. That recovery cut
remains explicitly uncertain and requires original-owner repair; no force-delete
or automatic waiting retry is provided. Manager restart, a lost witness for a
retained failed scope, and missing native journal evidence likewise retain
uncertainty. The advertised manager executable artifact is identified; loaded
manager image attestation is not claimed in this unprivileged mode.

The 2026-11-22 native qualification used public Pi 1.3.0, Bubblewrap and the
same Linux user manager 259.9. It covered clean overlap, cancellation and worker
crash with sibling verification, and controller death followed by independent
original-Run recovery. Three interleaved one-versus-two submission pairs verified
all 12 controlled tasks. Pooled observed throughput was 79.76 versus 123.56
verified tasks/hour under identical opt-in budgets; the user reported a
responsive desktop. The local synthetic provider, shared wrong-output control,
small sample and concurrent host load make this descriptive pipeline evidence.
It does not compare against the default serial implementation or establish
live-model quality, billing, energy or general uplift. EvalShot's existing
first-correct-edit and host-attested comparison contracts do not establish this
time-to-verified comparison; that qualification remains unavailable. Defaults
remain serial. Exact observations and native qualifications are retained with
[HUG-223](https://linear.app/hugloss/issue/HUG-223/agent-loopnexturgent-admit-two-isolated-original-agent-runs-in-one).

### Ephemeral Pi RPC

A Pi-only managed profile may explicitly select `pi_rpc: true`:

```json
{
  "native_profiles": {
    "pi-rpc": {
      "backend": "bubblewrap",
      "allowed_agents": ["pi"],
      "inference_profile": "approved-code",
      "pi_rpc": true
    }
  }
}
```

This is a fragment of the existing catalog; `approved-code` must name its
configured model/provider connection. Select the public Pi executable and complete
runtime through `native_agents` as usual, then use
`oh-goon ai --agent pi --profile pi-rpc --headless --prompt-file task.txt`.
Interactive, local, mixed-agent and unbrokered RPC profiles refuse before work.
Omitting `pi_rpc` retains the existing native JSON transport.

Ephemeral RPC supplies `--no-session`. Within the existing admitted Step, the
inference relay uses the original command input pump to correlate native state
and leaf responses, submit the frozen prompt and wait for `agent_settled`.
Prompt acceptance or `agent_end` cannot close the child early. A final native
state response must retain the same ephemeral session ID before input closes
and Pi disposes its runtime. Cancellation, deadlines and physical cleanup remain
with the original command/Bubblewrap owners. Encoded requests share the existing
one-MiB command input budget; native event framing is LF-only.

Native control responses are not forwarded into public output or treated as
accepted role results. Malformed, refused, mismatched or incomplete control
responses fail the transport; they never trigger a JSON fallback or resubmit
the prompt. Ephemeral session and leaf observations describe only that native
process. For saved sessions, use the explicit managed selection described
[above](#run-a-native-coding-agent). The installed-mode evidence and
extension-origin limits are in the
[harness inventory](development/AGENT_HARNESS_COMPATIBILITY.md#ephemeral-pi-rpc-transport--hug-139).

### Use an existing Codex sign-in

Configure this profile once for trusted local coding tasks and select it with
`default_native_profile`. An explicit `--profile` can select another profile. Codex owns its
saved authentication and refresh; Oh-Goon resolves the home path without reading,
copying or exporting credentials. This requires a Codex version supporting
`exec --ignore-user-config`, native permission profiles and `model_instructions_file`
(live trusted-local coding validated with 0.164.0). No API provider entry or local model server is needed:

```json
{
  "default_native_profile": "signed-in",
  "native_agents": {"codex": {"executable": "/path/to/codex"}},
  "native_profiles": {
    "signed-in": {
      "backend": "local",
      "allowed_agents": ["codex"],
      "workspace_roots": ["/path/to/projects"],
      "codex_login": {
        "home": "/path/to/existing/.codex",
        "model": "gpt-6.1-sol",
        "reasoning_effort": "low"
      }
    }
  }
}
```

```sh
oh-goon ai --config providers.json --workspace /path/to/projects/app --prompt-file task.txt --headless --verify "python3 -m unittest discover" --json
```

Save the catalog at the path printed by `oh-goon agent providers path` to also
omit `--config`, or select its path through `OH_GOON_PROVIDERS_FILE`. From the
project root, the ordinary invocation is then:

```sh
oh-goon ai --prompt-file task.txt --verify "python3 -m unittest discover"
```

Missing or invalid native configuration fails before a Run starts; it does not trigger API
setup or a different authentication method. Existing `run.yml` files retain their
explicit Agent profile selection.

The same selected profile works with the initialized `agents/native-coding`
Plan or Goon through `run.yml`, lock and run; see the [native coding
workflow](../templates/plans/agents/native-coding/README.md). Preflight uses the
authored Agent effects from the captured graph. Writable coding does not become
a read-only review during preparation; read-only workflows still require their
original isolation boundary.

This is an original managed Run with headless report Steps. Oh-Goon configures
Codex's native session instructions file with the exact frozen task, Hashmarks
presentation and Skill. Stdin carries only the task's exact UTF-8 bytes;
the full payload remains in privileged instructions. Incremental tool context
is disabled. Codex owns session,
follow-up and compaction behavior. Portable tests verify the emitted configuration.
The explicitly selected installed-Codex context probe checks privileged instruction
delivery through tool follow-up, native automatic compaction and continuation in
the original Run. Its bounded local fixture selects API-key and ChatGPT
authentication across Responses HTTP and WebSocket transports. Synthetic ChatGPT
workspace discovery selects a different local HTTPS backend origin using a test CA;
request hosts must match that discovered origin. Real credentials are never
needed. WebSocket warm-up must carry the exact privileged instructions;
follow-ups must reference that observed response chain, and continuation must
restore the exact privileged instructions after compaction. The user message must
contain the exact task without a second full-payload copy. HTTP fallback cannot
qualify WebSocket delivery. This proves installed client transport and
synthetic workspace routing, not live account access or model reasoning quality.
The opt-in legacy live coding baseline retains the original local Run and
immutable independent verification. Its private-home refresh checker has been
removed; the test no longer reads credential contents, forces refresh or starts
an account-server helper. It proves neither refresh/persistence nor the new
native-store exclusion. New service readiness/refresh evidence remains pending
and must come from native non-secret protocol facts, without reading stores or
exporting provider credentials.
The native sandbox permission probe remains
separate; selection commands are in [backend test guidance](../backend/tests/README.md#optional-native-qualification).
Model and reasoning effort are explicit native settings. Oh-Goon transports
bounded nonblank values without maintaining a model-effort allowlist; the
installed Codex validates whether the selected model supports the effort. User
config and exec rules are ignored for this invocation, the project is untrusted, and
hooks, plugins, Apps, web search and native delegation are disabled. Delegation
denial uses the native `agents.enabled=false` override together with disabled
legacy/V2 feature gates; feature flags alone are insufficient when native model
metadata selects delegation. The [scoped policy proof](development/AGENT_HARNESS_COMPATIBILITY.md#scoped-lifetime-qualification--2026-11-06)
retains an ordinary shell-tool positive control. Native tools
use Codex's restricted filesystem policy: platform binaries and selected runtime
inputs are readable, the working repository and execution scratch are writable,
and tool networking is disabled. Hashmarks follow-up commands retain the loaded
Python runtime's canonical paths and lexical aliases from the existing runtime
mount owner, executing the original interpreter without a system-Python fallback.
The authentication home and every native tool
root must be separate filesystem trees: neither may contain the other, including
through symlink aliases. The home cannot be part of the captured workspace.
Select a complete public Codex installation in that separate tree, retaining its
native distribution layout and companion programs such as `codex-code-mode-host`.
An executable copied alone may start successfully while native tool initialization
fails. Oh-Goon does not reconstruct an installation or copy credentials to repair
it. Native argument/config overrides are rejected.

Codex can expose absent or physically empty workspace-root `.agents`, `.aws` and
`.codex` as synthetic read-only empty directories in its tool namespace, leaving
the host unchanged. Canonical source admission excludes only genuinely empty
directories at these exact paths, without following symlinks. Populated entries
and symlinks retain their existing rejection; the names grant no general source
exclusion. The [compatibility disposition](development/AGENT_HARNESS_COMPATIBILITY.md#permanent-mappings-and-product-responsibilities)
records the selected installed repair proof and its native scope.

Git hooks and separate verification Steps retain trusted local execution. The
native Codex tool PATH is limited to platform directories; a per-user `uv`
installation may be unavailable there. Use the existing `--verify` commands for
independent project checks through their original command environment; model-free
permission proof does not replace them.

This profile does not provide whole-process Bubblewrap isolation, broker endpoint
enforcement, read-only review roles, interactive execution or resource caps.
Those guarantees remain with the explicitly selected broker/Bubblewrap profile;
there is no automatic fallback between the profiles. Authentication failures and
unsupported native settings fail through the original Step result. The native
connection's disclosure recipient is `codex`; reports remain untrusted claims.

### Native-owned authentication and configuration

Native authentication and personal configuration remain private to the native
service. Oh-Goon and agent tools must not read, write, copy, migrate, archive or
mount those stores. This applies to Codex authentication, Codex configuration,
OpenCode authentication and OpenCode configuration, including aliases and any
operator-selected locations. Oh-Goon-owned task/Skill evidence and its own provider
catalog are separate inputs; they never authorize native-store access.

The proposed protected signed-in auth-file profile is withdrawn. A
`codex_login` selection with `backend: bubblewrap` is rejected before credential
file access. There is no supported `credential_store: file` campaign recipe,
whole-home mount or credential-visible fallback. Earlier synthetic file-bind
experiments establish only their recorded historical protocol/filesystem facts;
they do not qualify the required native-store exclusion or a service adapter.
The existing local CLI profile above remains its separately scoped legacy mode;
it cannot substitute for a protected native-service workflow. These guards remove
named credential/configuration-directory routes; they do not prove that arbitrary
runtime roots, captured source or file arguments cannot alias private native
stores. Current CLI paths are unqualified for the new four-store exclusion.
Unknown separation blocks the protected workflow. Native store conventions stay
with their native owner; Oh-Goon must not add an ambient path blacklist, scan
stores or implement another native-configuration resolver to claim completion.

### Prepare a native service endpoint

`oh-goon agent service prepare` prints an offline recipe. It does not inspect the
executable, socket, native home, settings, credentials or environment secrets;
write configuration; start a process; connect to an endpoint; or submit work.
Its result is `configured_not_connected`, with `started: false` and
`execution_admitted: false`. It creates no native profile or runtime service
selection. The separate connection command below observes bounded readiness only.

Select an absolute public executable path explicitly; PATH discovery and native
version probing are not part of preparation. Codex additionally requires an
explicit absolute socket path. OpenCode rejects `--socket`. For a POSIX operator
setup, create a private directory outside the repository and native stores using
the operating system's `mktemp` (which creates the directory with mode 0700):

```sh
oh_goon_service_directory="$(mktemp -d /tmp/oh-goon-native-service.XXXXXXXX)"
oh-goon agent service prepare --agent codex --executable /opt/native-codex/bin/codex --socket "$oh_goon_service_directory/codex.sock" --json
oh-goon agent service prepare --agent opencode --executable /opt/native-opencode/bin/opencode --json
```

The helper only prints the following native setup contracts, based on the
observed public Codex 0.172.0 and OpenCode 2.1.2 interfaces. It does not establish
the version or compatibility of the executable at a supplied path:

| Agent | Prepared native recipe and remaining owner work |
| --- | --- |
| Codex | Server argv: `app-server --listen unix://PATH`; client proxy argv: `app-server proxy --sock PATH`. Preserve the exact advertised socket path and native symlink/rendezvous validation; Oh-Goon must not manually resolve, replace or repoint it. The native service owns sign-in/configuration. No server or proxy is started by preparation. |
| OpenCode 2.1.2 | Server argv: `serve --stdio --hostname 127.0.0.1 --port 0`. A future owning parent must generate a private ephemeral transport password in `OPENCODE_PASSWORD`, hold the stdin lease, parse bounded first-line JSON containing `url`, and use authenticated `GET /api/info` with Basic username `opencode`. Preparation implements none of that parent lifecycle and prints no secret value. |

OpenCode's `--stdio` is a readiness/ownership channel; the service API still uses
HTTP. Keep its transport credential out of argv, URLs, logs and agent/tool
environments. The readiness client accepts only the exact numeric-loopback HTTP
endpoint and explicit port, without redirects, ambient proxies, discovery or
fallback. Plain HTTP over a non-loopback address is not this recipe. Remote transport and host/process secrecy require
separate qualification. A bounded non-secret version/identity response establishes
only endpoint readiness, never provider sign-in, model availability, native-store
exclusion or protected execution. Do not call settings, auth, session-list or
other broad APIs as a readiness substitute.

### Connect for readiness

After the operator has established the native endpoint, connect explicitly:

```sh
oh-goon agent service connect --agent codex --socket "$oh_goon_service_directory/codex.sock" --json
oh-goon agent service connect --agent opencode --endpoint "$oh_goon_opencode_endpoint" --password-env OH_GOON_OPENCODE_TRANSPORT_PASSWORD --json
```

`oh_goon_opencode_endpoint` must contain the exact selected loopback URL, and the
named environment variable must contain its private transport password. Oh-Goon
validates the endpoint before reading that one variable, freezes the value once,
and does not read native credential or configuration stores. Do not substitute a
provider token. The optional `--timeout-seconds` defaults to 10 and accepts a
positive value up to 60. The whole readiness exchange has a deadline, including
handshake and streamed response delivery; transport cleanup has its own bounded
closure. Failed or uncertain cleanup cannot produce a successful closed report.

Codex connects to the explicitly selected native Unix service and initializes
its protocol. OpenCode performs only authenticated `GET /api/info`; the current
client requires version 2.1.2 and retains only version and PID. Neither CLI path
starts a native service, submits a task, lists sessions, calls auth/config APIs or
adopts an existing conversation. Connection transport closes before the command
returns. A successful report is `connected_not_qualified`, with
`execution_admitted: false` and `connection_closed: true`; native authentication,
phase policy, private-store exclusion and tool quiescence remain unverified.

The [installed Codex service
probe](../backend/tests/integration/services/test_native_codex_service.py) used
0.164.0 with a complete public runtime outside synthetic native stores. Native
service-known profiles denied source/Git mutations, private-store reads/writes
and subprocess escapes during review and re-review; repair changed only the
selected source directory, and scratch output remained available. The original
process owner cancelled the server and verified process-group quiescence. These
are model-free native policy observations, not admission of a service-backed Run:
the reported profile identifier lacks full effective grants/configuration
identity. An empty zero-turn thread starts, but native resume from a fresh
connection refuses it before any persisted turn history. This model-free case
uses no real authentication/configuration files or model turns. Separate
installed local-provider cases below qualify actual native follow-up and compaction.
Separate initialized Plan and Goon probes complete real signed-in service turns
and independent verification. Token refresh and credential persistence remain
unverified; the harness never opens native authentication or env files.

The [installed OpenCode readiness
probe](../backend/tests/integration/services/test_native_opencode_service.py)
used a real 2.1.2 server with synthetic HOME/XDG state and a fresh transport
password. Its PID matched original command-owner birth evidence; closing the
client left the server available, and original owner cancellation established
process-group quiescence. A separate `--stdio` case verifies bounded first-stdout
endpoint discovery, a live parent-held stdin lease, and native exit zero with
process quiescence after stdin closes. No session, account or inference operation
runs in these readiness cases; continuation, private-store/tool isolation and
real-account behavior remain unqualified. The
[compatibility inventory](development/AGENT_HARNESS_COMPATIBILITY.md) records
the separate installed CLI and service evidence.

### Native service adapter design

The explicit `codex_service` profile runs individual tasks and bounded
review–repair campaigns through the original native Run/Step path. Each Agent
Step owns a fresh app-server process and private Unix endpoint;
its original command owner supplies the daemon's process birth identity. Before
initialization or model instructions cross the connection, the client checks
the actual connected Unix peer against that identity and requires positive
native process liveness. It rechecks before
requests and accepting responses or queued notifications. Missing or changed
peer evidence refuses the selected service workload and retains original
process cleanup accounting. Rebinding the socket pathname cannot transfer an
existing connection's authority to another process. The original
resolver captures source once, Hashmarks supplies mandatory qualified evidence,
and the exact frozen task/Skill/evidence becomes native developer instructions.
Only task text becomes user input. Codex owns tool follow-up and automatic
compaction; Oh-Goon does not implement another reasoning loop.

```json
{
  "native_agents": {
    "codex": {
      "executable": "/opt/native-codex/bin/codex",
      "runtime_roots": ["/opt/native-codex"]
    }
  },
  "native_profiles": {
    "native-service": {
      "backend": "local",
      "allowed_agents": ["codex"],
      "workspace_roots": ["/path/to/projects"],
      "codex_service": {
        "home": "/path/to/existing/native-codex-state",
        "model": "gpt-6.1-sol",
        "reasoning_effort": "low"
      }
    }
  }
}
```

```sh
oh-goon ai --agent codex --profile native-service --config providers.json --workspace /path/to/projects/app --prompt-file task.txt --headless --verify "python3 -m unittest discover" --json
```

Use a complete public native installation outside native state, retaining its
companion programs. Existing sign-in and personal configuration stay native-owned;
Oh-Goon neither opens their contents nor transfers credentials. The explicit
`home` is a directory boundary, not credential material. It must already exist
outside source, selected Skill and public runtime trees; metadata separation is
checked before source capture, then the native-reported home must match. Source
capture rejects native project-state contents before opening files rather than
silently omitting them from the admitted scope. Empty reserved directories have
no source members and may remain as native-owned setup artifacts; the capture
walk permits only that empty-directory metadata. It rejects any entry inside
before opening content. Oh-Goon never deletes or reclassifies native stores to
make a later capture pass. Use native-owned state outside the
captured repository. If a repository commits native configuration, prepare a
separately declared public-source export without reading or materializing those
files. Record the exact exclusions and bind evidence to that exported scope. Do
not expose the original Git object database: read-only Git can still reveal an
excluded file from history. Transfer only reviewed changes back onto the original
tree, preserving its native files. The child receives the selected home and
original owner's provider environment while parent conversation,
tool IPC and version overrides are removed. Native tools receive only the explicit
PATH/TMPDIR environment. Login/config failures remain native failures.

Before the first model turn, the original command owner verifies the selected
binary's `--version` (currently qualified build `codex-cli 0.172.0`). Other versions,
including 0.164.0, are refused before service startup. A user-agent version
from readiness is insufficient. Native RPC confirms disabled extension/browser/
computer/delegation features, MCP exclusion on the actual workload thread, and
the selected native profile.
On Linux, the direct Unix-socket transport admits at most 107 filesystem-encoded
pathname bytes, including its owned control directory and socket filename. An
oversized path is refused before service-private directories, native version
probing or daemon launch. Select a shorter execution temporary directory explicitly;
Oh-Goon does not rewrite the caller's temporary root or select another transport.
Native-home directory identity, including symlink aliases, must be separate from
every readable tool root. No native file contents are inspected. A disposable
canary verifies native private/read-only denial and allowed scratch output; this
preflight never attempts mutations against real repository files. Unsupported or
inconclusive capability checks fail before model submission, without fallback.

Native homes may retain config-backed MCP registrations. Before creating the workload
thread, one threadless native status snapshot supplies at most 64 exact server IDs;
only those IDs remain in connection-private control memory. The workload thread
receives native per-ID `enabled=false` overrides without changing stored native
configuration or reading its files. A complete native status readback must match
that ID set, report every runtime as `disabled`, and contain empty tool/resource
catalogs before the first model turn. Incomplete, malformed, changed or paginated
inventories, unknown states, and unsupported extension origins fail before model
submission; missing tools alone never proves exclusion. Existing disabled
plugin/app features retain their own checks.

This profile makes no MCP-startup isolation claim. In the selected Codex 0.164.0
Linux probe, the synthetic server's first startup canary and initialization messages were observed
during threadless status discovery, after initialized client readiness. This
observation does not establish effect-free boot or connection for other native
configurations. Native initialization can also author ordinary project trust;
the byte-preservation control predeclares its synthetic workspace trust.
The earlier Codex 0.163.0
[status collector](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/codex-mcp/src/mcp/mod.rs)
also eagerly starts configured servers. Native owns that ordinary initialization and its
credentials; the workload model receives neither discovered server instructions
nor private configuration values. An empty `mcp_servers={}` override retains lower-layer registrations
under native [table merging](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/config/src/merge.rs).
The explicit per-ID overrides preserve each inherited registration and its native
authentication. Native startup metadata is distinct from workload tool authority;
the original daemon supervisor still owns final process closure and quiescence.

The [HUG-124 qualification](development/AGENT_HARNESS_COMPATIBILITY.md#mcp-startup-and-preflight-child-lifetime--2026-11-06)
checks startup beneath an admitted Run worker and Step. Normal discovery,
caller cancellation during blocked initialization, and a real status-RPC deadline
failure retain their different original outcomes. Both interrupted cases make
zero model requests; the deadline case completes with a failed Step and
ATTENTION_REQUIRED, without caller cancellation or successful service preflight.
Verified daemon cleanup does not make that uncertain request successful.
The observed MCP child used its own process group, so its exit is checked
independently with a birth-bound PIDFD. It had exited by the component probe's
client-close checkpoint while the daemon remained alive, and was no longer live
after original-owner shutdown in each Run case. These observations qualify that
synthetic child's lifetime, not containment of arbitrary MCP descendants.

For read-only service phases, the tool working directory is the frozen
repository capture. The live checkout and its Git history stay outside the
grant. Codex suppresses automatic environment, permission-path and Skill
messages. Global instruction files in the native home block startup. Review
the selected Skill, task, source, check output and native configuration for
disclosure before submission. Use a short, neutral temporary root because
the model sees the paths of its disposable capture and manifest. Native
authentication remains with Codex. The configured provider still receives
model requests.

The read-only service prompt uses paths relative to that capture. Its manifest
lists repository members separately from the selected Skill. Review coverage
and finding paths accept only `repo/` members. Skills remain guidance and
cannot count as repository coverage.

The service exposes the existing Hashmarks operations through the native
`repository_evidence` tool. The original Step supplies the capture identity
and private evidence state. A tool request selects only an operation and query.
Use the native shell to read the manifest and captured files. Tools no longer
need read access to the controller's Python installation or writable access
to the evidence store.

The selected native profile denies the filesystem by default, grants only public
runtime/frozen context and the admitted workspace, denies the private endpoint and
native project configuration contents, and disables tool networking. The reserved
`.codex` directory uses native read-only metadata protection with a subtree
content-deny rule; this supports absent directories without creating them in
source. Review is read-only;
ordinary report coding can write its admitted workspace while Git metadata stays
read-only. In the bounded campaign, review, adjudication, proposal and fresh
re-review retain that read-only native policy and the existing typed result
acceptors. The separate original batch apply Step validates the admitted write
roots, candidate identity and every preimage before applying proposal data.
Service review and adjudication use neutral schema names in model input,
prior phase records and structured replies. The adapter checks the received
discriminator before restoring the internal name for normal acceptance.
The native schemas bind the exact frozen candidate and scope.
Review also binds the reviewer occurrence and Skill identity
and permits explicit reviewed paths or compact complete-scope coverage. The
proposal schema binds the candidate and queue, and lists permitted preimages
when the writable capture fits one batch. The original acceptors still
independently validate the returned records and every path's exact preimage.
For a service update, the proposal may supply one literal
`{old_text, new_text}` replacement instead of reproducing an entire file.
The Step requires a nonempty, unique match in the exact captured UTF-8
member and a matching digest. It expands the change before publishing
proposal data. The same full-file and batch limits apply after expansion.
Creates still require complete contents. Native apply accepts only complete
operations and rechecks the live preimages.
Apply, regression and verification Steps retain their existing trusted-local
execution. The controller captures the changed candidate once before subsequent
reasoning and refuses changes outside the admitted repair phase. Select the
existing `repair.review_passes`, `repair.write_roots`,
`repair.timeout_seconds` and `repair.step_timeout_seconds` selections in `run.yml`; each phase remains a separately admitted Fleet Run.
An explicitly declared ordinary regression failure may supply complete retained
stdout to fresh review, adjudication and repair after verified process quiescence
and cleanup. Recovery preserves the failed Run, original budgets, frozen command
and Skill selections, and admitted write roots. It recaptures repository evidence
and requires current proposal preimages. Missing or truncated feedback,
undeclared failures, timeout, cancellation or uncertain settlement stop recovery.
A known failed candidate cannot converge from CLEAN review alone: a changed
candidate must pass regression, fresh review and final verification. Journal
admission and campaign readback validate the same linked recovery evidence.
This profile does not provide strict/untrusted execution. It cannot be combined
with `codex_login`, broker inference, native argument/config-directory overrides
or resource caps.

Terminal native turn evidence and process closure are separate requirements. The
original command owner stops the owned daemon and verifies group quiescence;
the actual daemon shutdown/cancellation receipt remains in Step evidence. A
completed read-only native service Step with matching original execution evidence
may carry this requested daemon cancellation; a cancelled or failed turn cannot
advance the campaign. Client closure, compaction ACK or turn completion alone
cannot report Run success.
Raw service protocol stays private, and independent verification remains separate
from native claims. Game Tape keeps bounded original-Step execution facts under
`ORIGINAL_STEP_EXECUTION` separately from the parent
`UNTRUSTED_HARNESS_CLAIM`: configuration/profile identity, observed native version,
disabled features, empty effective MCP catalog, state separation, preflight and process
cleanup. Native Codex can create an empty reserved `.codex` directory in the
workspace during setup; the agent cannot create, rename, remove or populate that
directory. This is a native setup effect, so the profile claims agent-tool
read-only protection rather than whole-process workspace immutability.
CLI and service transports remain choices inside the same Step and FleetRun
lifecycle.

| Native service | Protocol to qualify |
| --- | --- |
| Codex | Its [app-server protocol](https://learn.chatgpt.com/docs/app-server), with native-managed authentication, threads/turns and a version-specific effective tool policy. Public Codex 0.164.0 includes an explicit-socket proxy; that does not establish that a usable endpoint is running here. External-token authentication would transfer credential lifecycle to the caller and does not satisfy this design. |
| OpenCode | Its [V2 CLI](https://dev.opencode.ai/v2/docs/cli/) and [V2 API](https://dev.opencode.ai/v2/docs/api) describe the shared native service and owned session operations. Installed 2.1.2 uses `--server`, `OPENCODE_PASSWORD` and `/api/info`; V1 `attach`, SDK and `/global/health` examples do not define this recipe. Qualify the selected server's exact protocol; do not start or replace a shared service implicitly. |

API transport does not enforce filesystem permissions on a server's tools. An
Oh-Goon client inside Bubblewrap cannot constrain tools executed by an unrelated
host service. Each admitted phase needs a qualified tool boundary that denies
native-store access, enforces read-only review/proposal/re-review, and grants only
separately admitted repair roots. OpenCode's
[V2 permission contract](https://dev.opencode.ai/v2/docs/permissions/) leaves
shell execution with host filesystem, process and network authority; selecting
Plan or action rules is insufficient physical protection.
Codex `externalSandbox` likewise delegates enforcement rather than creating it.
A native harness sandbox may be the selected backend mechanism when its actual
phase policy, private-read/write denials and lifecycle are verified. This does not
require another tool router or a redundant enclosing Bubblewrap layer. Qualify the
installed native policy directly first, then reject missing guarantees before
submission. The historical Codex 0.163.0 stable
[read-only policy](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/app-server-protocol/schema/typescript/v2/SandboxPolicy.ts)
does not itself specify private-path read denial. The current 0.172.0 qualification
uses explicit native permission profiles and measured private-canary denials.

The adapter must bind an explicitly selected endpoint, peer/service identity,
protocol version, workspace and owned native session to the original Run. Keep
service credentials and endpoints outside model/tool environments and input mounts.
Do not scan user stores, adopt unrelated sessions, expose broad service access to
tools, or infer enrollment from a successful health check. Use authenticated local
IPC or an explicitly approved authenticated transport; reject endpoint substitution,
redirects and session/workspace mismatches.

The Linux owned Codex path uses the same connected transport's `SO_PEERCRED`
and the existing process-birth/liveness owner. These are connection credentials,
not continuous attestation of an arbitrary process that inherits a descriptor.
It does not trust native metadata's PID,
open a second probe connection or add a native supervisor. Operator-only
connection/status checks remain `connected_not_qualified`, with
`transport_peer: unverified`; readiness cannot grant protected execution.

Permit only the session operations needed by the admitted Run. Neither the adapter
nor its tools may retrieve credential/configuration values, change provider login,
use generic file readers against protected stores, install plugin/MCP resources,
or shut down the global server as a convenience. A documented non-secret readiness
response is distinct from token-bearing authentication or full configuration APIs;
agent capabilities must not receive those control-plane routes. OpenCode
publishes configuration, authentication, file and global-control APIs; its broad
service credential is not a narrow agent capability. Filter session events to the
owned session before retention and keep unrelated sessions and raw diagnostics out
of evidence.

A symbolic thread/policy identifier alone is not permission proof. The owned
Codex path binds the original executable, startup policy, private endpoint and
native capability checks to one Step. Its installed local-provider Run probe
checks actual tool follow-up and automatic compaction, retained frozen
Hashmarks/Skill instructions, repository edits, independent verification and
durable Game Tape. A separate native protocol case checks persisted detach/resume,
explicit compaction and another turn. Cold resume must supply the same original
frozen developer instructions; omitting them lost context after native compaction.
The Run profile itself owns one ephemeral task turn and does not expose cross-Run
session adoption or user follow-up. New permission phases require distinct
admission and owned process closure; a live resume cannot downgrade repair rights.
Run feedback reports these controls separately from fresh handoff and Run
cancellation, using the frozen selected harness, transport mode and recorded
backend identity. Product route availability does not establish installed
harness/mode/environment qualification. Unrecorded qualification stays explicit;
inventory, native resume RPCs and the current reader's host cannot supply it.

OpenCode still exposes readiness and an explicit protected-execution refusal,
with no submission or continuation methods. Owned Codex cancellation targets its
own Step process tree, never a user's shared service. An abort response or disconnected stream
alone does not establish tool quiescence. Reattachment must verify the same service,
session, workspace and original authority; missing terminal or cleanup evidence
remains unresolved. Never resubmit automatically after ambiguous acceptance, and
never fall back to a CLI file mount or unrestricted service.

Acceptance requires synthetic canaries in all four native-store classes: direct
reads/writes, rename/delete, symlink/hardlink aliases, subprocess/tool/MCP access,
file APIs and auth/config APIs must be denied to agent capabilities without
Oh-Goon inspecting the values. The native service must still authenticate, retain
its configuration and refresh internally. Test effective phase policies, native
follow-up/compaction, scoped repair, read-only re-entry, endpoint substitution,
lease loss, cancellation, crash and reattachment through original Run owners.
Installed Codex/OpenCode protocol checks and a complete real workflow are separate
from mock permission tests. Linux, supported WSL2 and advertised container
combinations require their own evidence. No current result establishes this full
service contract.

[Choose one task source](#run-a-native-coding-agent). A missing task never
triggers an implicit stdin read. File and stdin input must contain nonblank
UTF-8 without NUL. The CLI checks a 65,536-byte limit before decoding and
a 4,000-character limit before admission. It preserves whitespace and line
endings in accepted tasks.
Private prepared task, repository and Skill context stay out of child argv.
`--skill PATH` selects a captured Skill source, including its supporting files;
omitted Skills use the task Skill. Larger task context can be supplied as Skill
resources. Repeat `--verify` for separate native commands. Each value is an
argument vector without a shell; inline programs and shell operators retain the
existing Plan compiler restrictions. Native verification determines results.

### Managed native profile

The existing provider catalog also holds native execution policy. This profile
binds its managed connection explicitly through `inference_profile`, so it needs
no `default_model`:

```json
{
  "version": 1,
  "providers": {
    "company": {
      "api": "openai-chat-completions",
      "base_url": "https://models.example.com/v1",
      "api_key_env": "COMPANY_MODEL_KEY"
    }
  },
  "models": {
    "approved-code": {"provider": "company", "model": "company-coding-model"}
  },
  "native_agents": {
    "pi": {
      "executable": "/opt/native-tools/bin/pi",
      "runtime_roots": ["/opt/native-tools"]
    },
    "opencode": {
      "executable": "/opt/native-tools/bin/opencode",
      "runtime_roots": ["/opt/native-tools"]
    }
  },
  "native_profiles": {
    "company-native": {
      "backend": "bubblewrap",
      "allowed_agents": ["pi", "opencode"],
      "workspace_roots": ["/path/to/projects"],
      "inference_profile": "approved-code",
      "resources": {"memory_mib": 8192, "max_processes": 256}
    }
  }
}
```

Save this manual example as `company-providers.json` and select its execution
profile explicitly:

```sh
oh-goon-ai --agent opencode --config company-providers.json --profile company-native --workspace /path/to/project --prompt "Review the failing test"
```

Relative paths resolve once against the catalog directory. An omitted
executable uses native OS lookup on the supplied `PATH`; Oh-Goon installs no
native packages. `runtime_roots` names the explicit public runtime inputs needed
inside the boundary. Unrelated repositories, host credentials and service sockets
must not be included in these roots. The optional resource caps use native
`systemd-run`; availability and enforcement are checked before work. Local
execution rejects requested caps.

Without explicit native configuration/model arguments, the adapter supplies a
minimal private global native configuration for the selected broker/model.
The native agent retains project configuration precedence and context/tool
behavior. Codex and OpenCode reject `configuration_directory` before resolving
or exposing that path, including formerly accepted public configuration directories.
Use their managed bootstrap or qualify the native-service route; do not select a
personal configuration/authentication store through another input. Pi retains its
explicit public non-secret configuration-directory contract. That Pi directory uses
a private copy-on-write overlay. Bubblewrap refuses the default personal
`~/.pi/agent` store as a configuration, workspace or broad runtime mount.
Explicit read-only public release directories can supply Pi runtime code.
Select a separate non-secret directory for public configuration.

Pi `arguments` contain native options and their own values. Oh-Goon owns the
invocation's task, session and transport: caller arguments cannot select native
history, change mode, request print/export/inspection, insert a `--` terminator,
or add positional tasks and `@file` inputs. A missing native option value is
refused before it can consume an adapter-owned flag. Use the outer CLI's
`--prompt` or `--prompt-file` for task input. Nonconflicting model, thinking,
tool, display and extension options retain their original order and values;
native Pi still interprets those values. Explicit native model arguments retain
the existing public broker-configuration requirement. Unknown extension flags
do not attest the behavior of arbitrary extension code. Managed persistent
modes require the dedicated profile and built-in configuration. The
[installed Pi configuration evidence](development/AGENT_HARNESS_COMPATIBILITY.md#selected-pi-configuration-and-native-tools--hug-54)
covers explicit ephemeral MCP and extensions and the protected resume exclusions.

Pi `--no-session` does not disable extensions, MCP or background tools. A native
turn settling does not attest their cleanup. With Bubblewrap, CLI workloads retain
the original PID namespace and command owner; local native profiles retain their
declared process-group limits. Optional native reload/persistence and unknown
escaped local descendants are not qualified by ordinary terminal or exit evidence.
See the [mode-specific lifetime boundary](development/AGENT_HARNESS_COMPATIBILITY.md#native-detached-work-boundary)
before relying on detached work.

Native JSON output is a harness claim, not proof that an optional plugin or
extension cannot write to the same stream. Pi redirects ordinary stdout/console
output to stderr before loading extensions, but raw descriptor writes can bypass
that guard. Such extension-origin separation remains unqualified; neither
`--no-session` nor Bubblewrap authenticates the writer. The
[protocol-origin boundary](development/AGENT_HARNESS_COMPATIBILITY.md#native-protocol-origin-boundary)
keeps nested tool data, native control claims and accepted Run results distinct.

Model context limits, output budgets and thinking controls belong to the native
agent/provider configuration. Include reasoning tokens in the output budget.
A provider may reject or ignore an unsupported thinking setting; for local
Ollama models, inspect the installed artifact's `/api/show` thinking capabilities
before choosing that setting. Oh-Goon does not change the model, retry with
other settings or interpret native preferences to repair inference. See
[Ollama thinking capabilities](https://docs.ollama.com/capabilities/thinking).

The minimal Codex configuration disables its provider-hosted web search because
the managed profile admits model inference only. Explicit native configuration
remains unchanged; provider-executed tools and attachment retrieval through
remote URLs or uploaded `file_id` references conflict with the broker and are
rejected. This includes top-level `web_search_options`. The managed broker also
rejects the top-level `prompt` field on Responses requests, including null or
invalid shapes, because provider-hosted prompt templates are not admitted.
Inline file bytes, data-image URLs, and native function schemas and arguments
remain supported. Responses
`instructions`, inline `input`, `prompt_cache_key`, `previous_response_id`, and
`conversation` retain their native wire meaning. See the native [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

For Pi's retained explicit configuration surface, native inference must target
`http://127.0.0.1:18743` inside the namespace, use the selected API path/model and either no client key or the dummy
key `oh-goon-local` (also supplied as `OH_GOON_NATIVE_BROKER_KEY`). The broker
alone attaches the host credential. Model or
endpoint conflicts fail; execution never falls back to a different model or host
networking. Opaque native configuration requires the isolated boundary. A catalog
without managed inference, including the bare `isolated-offline` profile, cannot
start native reasoning. Offline inference is supported through a configured
approved local model endpoint on the host side of the private broker socket.

Bubblewrap isolates the whole agent and its descendants, including plugins,
MCP servers and native tools. Host/external IP networking, DNS and host-local
services are unavailable; the namespace's own loopback remains available to the
native TUI and inference relay. Selected filesystem inputs are explicit. Requested
read-only roles use a read-only workspace. These are shared-kernel controls,
not deep custody or immutable runtime certification. Configure MCP with the
installed agent's native schema. For OpenCode 2.1.2, that is `mcp.servers`; a local
server uses `type: "local"` and an argv `command`. The managed session initializes
those configured servers asynchronously; their tools may join a later native
turn. Its `mcp list` diagnostic does not initialize the same
configuration plugins, so an empty list alone cannot establish that the session
has no MCP servers. Verify tool discovery and an actual call through the managed
session; see the [native MCP schema](https://dev.opencode.ai/v2/docs/mcp-servers/)
and the [installed-native probe](../backend/tests/README.md#optional-native-qualification).
Missing capabilities reject before work. A configured workspace root must contain
the selected real Git root;
the launcher adds only that repository location and refuses excluded repositories.

A writable target must be separate from the running Oh-Goon source and Python
environment. Use an installed Oh-Goon runtime outside the project being edited.
Overlapping writable targets fail before admission; physically read-only review
can use the same checkout.

Preflight rejects workspace, runtime and native-configuration mount paths that
overlap the active Journal, launch capabilities or private control/evidence
storage. Exact private SQLite artifacts also reject hardlink aliases. Writable
workspaces cannot overlap Oh-Goon's managed extension and tool stores. These
checks use resolved application-owned paths, without discovering unrelated host
state or enumerating private directory contents. A sibling project remains
admissible when its database shares a parent directory.

Each backend instance retains at most eight successful namespace capability
probes, keyed by the complete workspace, mounts, write scope, resources and
backend identity. Every request still validates current workspace authority,
explicit mount structure, private-file aliases and broker state before reuse,
and rechecks them immediately before each native launch. Failed probes are never
retained; protected probes also require verified process-tree quiescence. Source
evidence, phase admission, execution and cleanup keep their existing owners and
fresh checks.

OpenCode uses its private `--standalone` server, Pi keeps its native agent loop,
and Codex uses `--no-daemon`. The original process owner provides PTY transport,
resize, cancellation and child cleanup. Native self-spawning and shebang behavior
use native executable paths; their observational receipt does not claim sealed
executable materialization. Bounded completion/tool/context events appear as
untrusted claims in Game Tape, separately from execution and verification results.

Authored workflows use `harness: native` and a `role` of `report`, `review`,
`adjudication` or `proposal`. The implementation is independent of the authored
role. Select `agent.implementation`, `agent.profile`, the repository and Skill
roots, and `agent.acceptance` in one `run.yml`. The selected target supplies the
repository workspace identity; a path alone cannot replace it. The lock binds
the native implementation/profile and effective backend configuration. Changing
a selected authority requires a new lock. No native-specific scheduler or
journal is introduced.

Review/adjudication/proposal roles require the original read-only execution and
typed result contracts. The review–repair workflow selects grouped `repair`
limits in the same config. Native proposals remain data until the original
batch apply Step checks preimages and write scope. Regression/verification
Steps retain their selected profile. Linked Git metadata outside the selected
workspace requires its supported scoped metadata binding.

Direct `harness: model` workflows select a named catalog connection with
`agent.model_profile`. Native workflows instead select `agent.implementation` and
`agent.profile`; a broker-backed native profile names its connection with
`inference_profile`. A native selection rejects `agent.model_profile`.
The provider catalog remains the connection/model profile owner, while native
agents retain their model/configuration semantics. Endpoint and model
parameters freeze before admission, while credential values stay in the original
environment/header authority. A profile or configured endpoint is not proof of
connection, compatible wire protocol, model installation, native authentication,
containment qualification, or admitted permission.

### Provider-held history authorization

Each admitted Run starts with fresh execution context. The broker delivers its
current task, complete Skill and captured Hashmarks evidence on every request;
prior-Run data never grants history access, permissions or verification success.

`models.<name>.allow_provider_history` defaults to `false`. Known non-null
`previous_response_id` and `conversation` selectors, explicit `item_reference`
inputs, and input items carrying provider IDs require this permission in the
selected model policy. Request data cannot grant or override it. The same rule
applies before upstream transport in the managed broker and direct provider
client; unauthorized configured parameters reject before work. Reference-free
inline messages remain supported.

Codex 0.164.0's managed CLI sends ID-bearing input messages on its first request.
That workload therefore needs explicit permission under this policy. The
installed lifecycle qualification selects `allow_provider_history: true` for
Codex; an input ID alone leaves server-side storage and ownership unknown. See
the [scoped qualification record](development/AGENT_RUNTIME_OWNERS.md#final-scoped-native-qualification).

With no history-ID registry, Oh-Goon cannot infer which Run created an opaque
reference. Default denial therefore also covers server-side chaining within one
Run and replay of ID-bearing output items, even if they include content. Explicit
`allow_provider_history: true` authorizes native history access under the current
selected provider credentials/project. It does not authorize one named
predecessor, transfer execution authority, or establish provider storage isolation.

Native profile selection freezes public configuration, policy and credential
references. The Run captures its launch environment, the Step resolves values
from that supplied process authority, and the broker retains the resulting
headers. A profile name, new worker or new repository capture is not proof of
separate provider history. A workload requiring strict independent history needs
a qualified native provider mechanism; unsupported guarantees must be refused.
Oh-Goon does not store, migrate or interpret provider history or preserve obsolete
reference formats/behavior.

The [four-Run security case](../backend/tests/integration/services/test_native_agent_history.py)
checks fresh defaults, denial of unapproved A-to-B reference use before upstream
work, explicitly authorized reuse, and native provider refusal under a different
scope. Original results and independent-verification dispositions remain intact.
These A-level fixtures qualify current authorization boundaries, not live account
or Conversations API behavior. Native references remain opaque; see the current
[Responses input-item schema](https://developers.openai.com/api/reference/resources/responses/methods/create)
and [conversation-state guide](https://developers.openai.com/api/docs/guides/conversation-state)
for provider-owned interfaces. This optional managed API boundary does not require
API setup for the signed-in Codex CLI profile above.

## Configure once

Print the default user configuration path:

```sh
oh-goon agent providers path
```

On Linux it is `$XDG_CONFIG_HOME/oh-goon/providers.json`, falling back to `~/.config/oh-goon/providers.json`. macOS uses `~/Library/Application Support/oh-goon/providers.json`; Windows uses `%APPDATA%/oh-goon/providers.json`. `OH_GOON_PROVIDERS_FILE` selects another file; explicit `--config` takes precedence. The chosen file is the entire catalog. There is no directory discovery, layering or dependency on the database path.

For managed coding with the Codex CLI, configure the explicit
[signed-in profile](#use-an-existing-codex-sign-in). The HTTP provider commands
below configure direct model requests or broker-backed native profiles; they do
not configure native Codex sign-in.

Create a configuration for an explicitly selected OpenRouter model:

```sh
oh-goon agent providers setup --provider openrouter --model PROVIDER/MODEL_ID
```

For a running LiteLLM proxy, use `--provider litellm --model YOUR_MODEL_ALIAS`. An explicitly selected existing Ollama server uses `--provider ollama --model YOUR_INSTALLED_MODEL`. No provider is selected implicitly. `--base-url` selects another endpoint and `--api-key-env` names its credential variable. Setup writes the selected JSON file and a sibling schema derived from Oh-Goon's configuration model (`providers.json` gets `providers.schema.json`). It creates the directory and refuses to overwrite an existing catalog. Setup does not connect, pull a model or install a server.

The resulting catalog is editable JSON with `$schema` support:

```json
{
  "$schema": "providers.schema.json",
  "version": 1,
  "default_model": "default",
  "providers": {
    "openrouter": {
      "api": "openai-chat-completions",
      "base_url": "https://openrouter.ai/api/v1",
      "api_key_env": "OPENROUTER_API_KEY"
    }
  },
  "models": {
    "default": {"provider": "openrouter", "model": "PROVIDER/MODEL_ID"}
  }
}
```

`oh-goon agent providers schema` prints that same model-derived schema. JSON files use the `.json` extension. Existing TOML catalogs remain supported when selected explicitly; the [example catalog](../examples/agent-providers/providers.toml) includes Ollama, LiteLLM, OpenRouter, OpenAI and Anthropic. Provider names and model profile names are user-defined. Model IDs pass unchanged, including slashes or version suffixes. `default_model` is optional when selecting a profile explicitly.

## Validate offline, connect explicitly

```sh
oh-goon agent providers validate
oh-goon agent providers list --json
```

Both commands parse the selected file and validate references, protocols and field types. They do not check for running servers, installed programs, available models or credential values. Their status is `configured_not_connected`, which establishes configuration validity only. Missing or malformed configuration is an error; there is no inferred localhost fallback.

Only `request` connects, using the chosen model profile. The setup example above
creates `models.default`; replace its model placeholder before sending:

```sh
oh-goon agent providers request --model default --prompt "Reply with hello."
printf 'Reply with hello.' | oh-goon agent providers request --model default --prompt-file -
oh-goon agent providers request --model default --prompt-file request.txt --json
```

The direct request sends the explicit prompt with the selected model
parameters and authentication. It does not discover checkout files, Skills
or prior conversations. Review any [provider history settings](#provider-held-history-authorization)
you select. The client checks a snapshot of the selected profile before
reading its credentials. The HTTP consumer uses that selection without
rereading configuration or environment defaults.

## Choose a protocol

| `api` | Base URL example | Request appended to base URL |
| --- | --- | --- |
| `ollama` | `http://127.0.0.1:11434` | `/api/chat` |
| `openai-chat-completions` | `http://127.0.0.1:4000/v1` for LiteLLM, or `https://openrouter.ai/api/v1` | `/chat/completions` |
| `openai-responses` | `https://api.openai.com/v1` | `/responses` |
| `anthropic-messages` | `https://api.anthropic.com/v1` | `/messages` |

Select the protocol actually served by the endpoint. Any custom gateway supporting one of these protocols can use its own provider name and base URL. Other protocols require an adapter or a compatible proxy; changing the provider's name does not change its wire protocol. Native providers own model availability, resolution and generation behavior.

For example, an external OpenAI-compatible server needs no Python package in Oh-Goon:

```toml
[providers.company]
api = "openai-chat-completions"
base_url = "https://models.example.com/team/v1"
api_key_env = "COMPANY_MODEL_KEY"
headers_from_env = { "X-Tenant-Token" = "COMPANY_TENANT_TOKEN" }
timeout_seconds = 90

[models.team-review]
provider = "company"
model = "published-model-alias"
max_output_tokens = 2048
parameters = { temperature = 0.2 }
```

`api_key_env` names a variable containing a raw API key. Alternatively,
`api_key_file` names an ASCII file containing only the raw key and an optional
trailing newline. Select exactly one of these fields when authentication is
required. Relative file paths resolve from the provider catalog directory.
Catalog inspection and validation do not open credential files. At execution,
the connection owner reads only the selected file with a bounded read. It
requires a regular file with one link and a valid header value, then freezes
authentication for transport.
Missing or invalid files fail without falling back to environment credentials.
Keep key files outside captured repositories, Skill directories, and mounts
that expose host files to isolated native agents. Oh-Goon checks those roots
before capture or launch.

The client sends the key as Bearer authentication, or as `x-api-key` for Anthropic.
Omit both fields when your endpoint needs no authentication. `headers_from_env`
supports explicitly named additional credential headers. Both `api_key_env`
and `headers_from_env` reject process-local control settings, including the
[local API capability](PRIVACY.md#local-access-and-network-boundaries).
Setup checks the key variable before writing files. Selection checks the
references before reading credentials. Other profiles remain usable.
Keep local access tokens out of key files, prompts and other variables.
Use `headers` only for static, non-secret metadata. A custom header name
cannot establish whether its value is sensitive. Configuration
errors and transport failures omit credential values and upstream error bodies.

`timeout_seconds` controls native HTTP timeouts and defaults to 60 seconds. `max_request_bytes` and `max_response_bytes` each default to 1 MiB and can be configured up to 16 MiB. These are transfer limits, not model context estimates. TLS verification stays enabled. `ca_file` selects a trusted CA bundle; relative paths are relative to the configuration file. `proxy_url` explicitly selects a proxy. Ambient proxy, netrc and certificate environment variables are not reread by the transport.

Provider Agent Steps use the selected provider's `max_request_bytes` to bound
the complete qualified Hashmarks presentation. The private worker request is
checked against the same limit while encoding the repository and Skill content,
including the JSON escaping of the prompt. Oversize requests stop encoding
before credential resolution, scratch creation, or provider worker launch.
The provider client checks the final HTTP body against its transfer limit.

## Native generation parameters

`parameters` is an optional mapping of additional native request fields. It does not replace the model, messages, input, stream flag or output-token limit. For Ollama, native options remain under `parameters.options`:

```toml
[models.local-code]
provider = "ollama"
model = "YOUR_INSTALLED_MODEL"
max_output_tokens = 2048
parameters = { options = { temperature = 0.2, num_ctx = 8192 } }
```

`max_output_tokens` maps to Ollama's `options.num_predict`, Chat Completions' `max_tokens`, Responses' `max_output_tokens`, or Anthropic's `max_tokens`. For a Chat Completions model requiring `max_completion_tokens`, set `chat_token_parameter = "max_completion_tokens"` on its profile. Unknown native parameters remain the provider's responsibility; Oh-Goon does not retry with altered settings.

The current client performs one non-streaming text request and requests identity content encoding so response bytes can be bounded before decoding. Tool-call responses, missing text, truncated or incomplete output, malformed JSON, redirects and HTTP errors fail explicitly. There are no automatic retries, model pulls or fallback providers. JSON output includes the selected profile, provider, requested model, returned model identity when present, text and finish reason. It is model output, not a verification result or Game Tape qualification.

If the returned model identity contains a credential supplied in the request
headers, `response_model` is `null`. The reply keeps its text and reported usage.

## Inspect an inference failure

Use `oh-goon runs feedback RUN_ID` for the failed Step or add `--json` for
the recorded fields. Game Tape displays the same evidence in recorded attempt
feedback. When available, `steps[].attempts[].provider_failure` or
`steps[].cancellation.provider_failure` identifies where the request failed,
how far it got and what the selected transport actually observed. Read it
alongside the original Step settlement, cleanup and physical execution ID.

| Observation | Interpretation |
| --- | --- |
| `transport` · `pre_send_unavailable` | A direct connection failed before dispatch with a confirmed refusal or unreachable network or host. |
| `provider` · `transient_refusal` | The selected endpoint returned a complete error with a matching status and protocol-specific rate-limit or overload code. |
| `broker` · `policy` | The local broker blocked a request. Even a local HTTP 503 can occur before any upstream call. |
| `authentication` or `policy` from the provider | A 401 or 403 was observed. Request acceptance remains unknown. |
| `lost_acknowledgement`, `partial_stream`, `timeout` or `cancelled` | Check the recorded stage and acceptance. A missing reply cannot prove that the request or its effects never occurred. |
| `multiple_requests` | More than one request was observed in the attempt. The aggregate cannot establish a single refusal or non-submission. |

The managed broker and direct review worker retain only fixed classifications
and bounded metadata. Error inspection reads at most an 8 KiB envelope within
the provider response bound. The receipt excludes raw response bodies,
credentials, URLs, prompts and native histories. Tool activity marked
`reported` is a native claim. Missing tool evidence stays `unknown`.
Unconfirmed cleanup still requires the original recovery path.

An absent field means no such observation is available. This includes
historical receipts and transports that bypass the broker, such as signed-in
and service Codex sessions. Native text and verifier exits cannot supply
provider evidence. Switching additionally requires [prior approval and a
settled campaign decision](#approve-alternate-providers-for-a-supervised-repair).

## Observed model usage

Usage is passive producer evidence, separate from the request token limit and
the original Step's result. Direct provider replies expose nullable `usage`;
`agent providers request --json` includes the same allowlisted report. Provider
Steps retain it on the original physical Attempt, including a received report
when text is truncated or fails its output contract. Run/Game Tape JSON exposes
`attempts[].model_usage`, including through `oh-goon dev explain-run RUN_ID --json`;
original cancellation evidence can retain an already received report.
Historical Attempts without this field remain unknown.

Each observation records its source protocol, request or native-thread scope,
opaque scope identity, requested and actually reported model identities,
available implementation identity, units and telemetry completeness. Missing
quantities are `null`, distinct from a reported zero. Invalid optional values
remain unknown without changing the operation result; missing receipts and
unacknowledged work do not manufacture usage. No private transcript, credential,
raw provider response or native session handle is part of the report.

The direct HTTP client preserves actually reported OpenAI Chat/Responses input,
output and total counts and their available cache/reasoning details. Those
details are subsets, not additional consumption to add to the reported total.
Anthropic input is uncached input; cache reads/writes retain their separate
producer semantics. Ollama supplies prompt/evaluation counts where present.
Missing totals are never reconstructed. All selected sources leave monetary
`cost` unknown; a native model-catalogue price calculation is not a bill.

Initial native usage support is the Codex service's explicit
`thread/tokenUsage/updated` notification, after both its thread and turn match
the original owner. Its latest reported cumulative thread snapshot replaces
the previous snapshot; callbacks, `last` and `total` are never added together.
Attempts retain their own observations without summing snapshots across retries
or treating a cumulative thread total as one request's consumption. A malformed
later update retains the preceding coherent snapshot with explicit partial/
truncated telemetry. Usage cannot authorize work or change settlement.

Codex CLI usage can contain a cumulative snapshot or default zeros without a
measurement; it remains unknown here. Pi and OpenCode usage are also unqualified
in this initial scope. Native protocol support does not qualify model quality,
live-account billing, installed modes or other hosts. EvalShot owns evaluation
and economic comparisons; this report supplies observed evidence only.

## Use from Python

Resolve once from an explicitly provided environment, then send messages through the connection client:

```python
import os
from pathlib import Path

from oh_goon.core.models.agent_providers import AgentMessage
from oh_goon.integrations.agent_provider_client import AgentProviderClient
from oh_goon.runtime.agent_providers import load_agent_providers

catalog = load_agent_providers(Path("/path/to/providers.toml"))
connection = catalog.resolve("team-review", environment=os.environ)
reply = AgentProviderClient().complete(
    connection, [AgentMessage("user", "Reply with hello.")]
)
print(reply.text)
```

The native Agent Step consumes this same resolved connection through the existing Fleet owners. Its captured source, permitted writes and native verification remain governed by the selected Plan.

The `providers` and `models` entries configure direct-model transport and selected
managed inference connections. Native coding agents retain their model and
context machinery. The [Agent runtime inventory](development/AGENT_RUNTIME_OWNERS.md)
describes the separate ownership boundaries.

## Protocol references

Configuration is inspired by [OpenCode providers](https://opencode.ai/docs/providers/) and [Pi](https://pi.dev/); their configuration files are not imported or merged. Wire contracts follow [Ollama chat](https://docs.ollama.com/api/chat), [LiteLLM proxy usage](https://docs.litellm.ai/docs/proxy/user_keys), [OpenRouter](https://openrouter.ai/docs/api_reference/overview), [OpenAI Responses and text generation](https://developers.openai.com/api/docs/guides/text), and [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create).
