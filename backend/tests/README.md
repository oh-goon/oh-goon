# Backend test navigation

Backend tests mirror the implementation owner they primarily prove. Dependencies may cross owners; the test location follows the behavior under test, not every imported collaborator.

## Unit tests

```text
Implementation owner                    Test owner
src/oh_goon/api/                        tests/unit/api/
src/oh_goon/core/                       tests/unit/core/
src/oh_goon/engine/                     tests/unit/engine/
src/oh_goon/integrations/               tests/unit/integrations/
src/oh_goon/runtime/                    tests/unit/runtime/
src/oh_goon/services/                   tests/unit/services/
cli*.py and application.py              tests/unit/entrypoints/
```

There are no flat `tests/unit/test_*.py` files. If a test proves a service that calls runtime and integrations, it still belongs in `services/` when the service behavior is the subject.

Tests requiring the real `httpx2` transport live in
[`tests/dependency_complete/`](dependency_complete/), including the native model
broker and receiver transport tests. This keeps dependency-complete HTTP imports
out of ordinary unit collection. Full backend validation includes this surface;
portable native argument and event contracts remain in `tests/unit/integrations/`.

The scoped [Scout package](../src/oh_goon/scout/) keeps projection tests in `tests/unit/core/`, persistence tests in `tests/unit/runtime/`, public use-case tests in `tests/unit/services/`, and HTTP integration in `tests/integration/api/`. [Native issuer](../src/oh_goon/native_issuer/) behavior uses `tests/unit/services/`. Repository-tooling regressions, including architecture checks and installed-wheel/source qualification, belong in root [scripts/tests/](../../scripts/tests/); their Python implementation living under the backend does not make them backend product tests.

## Backend integration tests

```text
API/HTTP integration                    tests/integration/api/
Native engine integration               tests/integration/engine/
Product/service integration             tests/integration/services/
```

These remain backend-owned because they do not require another top-level repository owner. Tests that genuinely cross backend/generated/frontend or backend/repository-tooling boundaries belong in root `../tests/integration/`.

Routine merge checks include meaningful process and concurrency regressions.
Exhaustive `slow` variants require a bounded ordinary counterpart and run through
`make release-check`; the fast local loop additionally excludes real process and
scale work. Test duration alone does not decide which contracts are required.
Repository-tooling tests, including source seals and archive transitions, live in
root `scripts/tests/` and use small real source trees.

## Optional native qualification

Ordinary backend and integration checks run repository-correctness tests without
root privileges or an installed model server. Tests that require privileged
cross-UID custody, chroot, fs-verity, or real installed model inference carry the
existing `certification` marker and run explicitly for those execution profiles.
Their portable negative and lifecycle tests remain in the ordinary checks.
Apply the marker to the tests requiring those facilities, so portable negatives
in the same module still run during ordinary validation.

Run privileged/native probes with `pytest -m certification tests/unit` on a host
providing the selected facilities. Use `scripts/qualify_agent_local_model.sh`
for actual Ollama inference. Unavailable native facilities remain unverified for
that optional profile; a portable pass grants no strict-execution qualification.

The installed OpenCode/Pi read-only CLI probe uses the original managed Run, its
disposable managed configuration bootstrap and a deterministic HTTP model
fixture. It requests the advertised native shell, checks source/Git/private-path
and loopback denials, preserves task/Skill/Hashmarks delivery, and accepts the
typed review through the original Step. Select the installed public executable
and its complete public runtime explicitly on a host with ordinary Bubblewrap
facilities. A second original verification Step runs an independent native Python
check and retains its own successful process/cleanup evidence:

```sh
OH_GOON_NATIVE_OPENCODE=/opt/native-tools/bin/opencode \
OH_GOON_NATIVE_OPENCODE_RUNTIME_ROOT=/opt/native-tools \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_cli_readonly.py -k opencode
```

Pi requires the exact public release entrypoint and complete release root. Its
user launcher may read installation metadata outside the launcher directory;
selecting that directory does not establish a complete runtime. Keep both
release inputs separate from native authentication/configuration stores:

```sh
OH_GOON_NATIVE_PI=/opt/native-pi/node_modules/.bin/pi \
OH_GOON_NATIVE_PI_RUNTIME_ROOT=/opt/native-pi \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_cli_readonly.py -k pi
```

The paths are public execution inputs, never credential or unrelated repository
stores. Without an explicit selection, this optional probe skips. The read-only probe supplies
no native credential/configuration mount and proves no live model quality,
complete native-store exclusion or CLI cancellation.

To check the persistent session guard, select a public Pi 1.3.0 or 1.4.0
release as above. Export both variables and run these Linux Bubblewrap cases
with synthetic providers from the repository root.

```sh
uv run --offline --frozen --no-sync --project backend pytest -q -m certification \
  backend/tests/integration/services/test_native_pi_session_protocol.py::test_installed_pi_refuses_session_replacement_during_turn_and_after_abort \
  backend/tests/integration/services/test_native_pi_session_journey.py::test_installed_pi_active_continuation_fences_second_controller_through_cancel \
  backend/tests/integration/services/test_native_pi_session_journey.py::test_installed_pi_cancel_reaps_background_tool_without_interrupting_peer \
  backend/tests/integration/services/test_native_pi_startup_cancellation.py \
  backend/tests/integration/services/test_native_pi_configuration.py
```

The first case exercises live RPC refusals and a delayed switch after abort.
The worker cases check startup cancellation and exact session readback.
The background test starts two disposable runtimes and signals only the
test controllers and their birth-verified children. It requires Linux pidfds.
The ordinary writer tests exercise delayed settlement across restart in a
single database.
The configuration tests also exercise permitted ephemeral extensions
and MCP. The restored turn changes the synthetic
catalog during inference. The separate protocol probe attempts a reload
while Pi is streaming.
The remaining version-specific protocol tests retain their own selection.

The separate OpenCode service probes use synthetic private state and no model.
They establish authenticated readiness, matching original process identity,
client closure preserving a running service, and original-owner cancellation.
The `--stdio` case executes the real prepared recipe, bounds first-stdout-JSON
endpoint discovery and proves native exit 0 and process quiescence after the
parent closes its stdin lease. These are readiness/lifetime proofs; service
session execution remains unsupported:

```sh
OH_GOON_NATIVE_OPENCODE=/opt/native-tools/bin/opencode \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_opencode_service.py
```

The installed Codex, OpenCode and Pi CLI lifecycle cases separately exercise completed text,
a later native streaming error, caller cancellation and an active-stream
deadline through original Run/Step supervision. A model claim cannot override
failed/cancelled/timed-out settlement. Original process receipts retain observed
quiescence; an interrupted Bubblewrap exchange without its final execution
acknowledgement does not acquire an isolation receipt:

```sh
OH_GOON_NATIVE_OPENCODE=/opt/native-tools/bin/opencode \
OH_GOON_NATIVE_OPENCODE_RUNTIME_ROOT=/opt/native-tools \
OH_GOON_NATIVE_PI=/opt/native-pi/node_modules/.bin/pi \
OH_GOON_NATIVE_PI_RUNTIME_ROOT=/opt/native-pi \
OH_GOON_NATIVE_CODEX=/opt/native-codex/bin/codex \
OH_GOON_NATIVE_CODEX_RUNTIME_ROOT=/opt/native-codex \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_cli_lifecycle.py
```

The Pi and OpenCode installed compaction cases use a bounded local streaming
context-overflow response. Each real harness summarizes its history and continues
the admitted review. Every request retains the exact task, complete Skill and
qualified Hashmarks context; the continuation carries the native summary and
frozen output identity. Typed acceptance, an independent verification Step,
original process cleanup and Journal reopen remain in the original Run:

```sh
OH_GOON_NATIVE_OPENCODE=/opt/native-tools/bin/opencode \
OH_GOON_NATIVE_OPENCODE_RUNTIME_ROOT=/opt/native-tools \
OH_GOON_NATIVE_PI=/opt/native-pi/node_modules/.bin/pi \
OH_GOON_NATIVE_PI_RUNTIME_ROOT=/opt/native-pi \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_cli_compaction.py
```

The installed Codex permission probe uses a synthetic authentication home and no
model connection. It checks the exact native tool policy used by explicit
`codex_login` profiles: workspace writes, read-only evidence, private-path and
symlink denial, and host-loopback denial. It does not establish a live account
or the planned native-service/private-store boundary. It also executes the
absolute loaded-Python Hashmarks command inside that policy, checking the frozen
source listing, capture and loaded producer identities, and unchanged source
bytes. Runtime paths and interpreter aliases come from the existing mount owner:

```sh
OH_GOON_NATIVE_CODEX=/path/to/codex \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_agent_run.py -k installed_codex
```

The installed Codex service cases use only synthetic native state and a local
Responses fixture. They qualify native tool follow-up, persisted protocol resume,
explicit compaction, and an original Run with automatic compaction, frozen
Hashmarks/Skill context, independent verification and durable cleanup evidence:

```sh
OH_GOON_NATIVE_CODEX=/opt/native-codex/bin/codex \
OH_GOON_NATIVE_CODEX_RUNTIME_ROOT=/opt/native-codex \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_codex_service.py backend/tests/integration/services/test_native_codex_service_run.py
```

The continuation test also checks absent/populated workspace `.codex` through
the production native policy. Configuration reads and mutations stay denied
with a writable repository, while an ordinary repository-write canary succeeds.
The synthetic reserved contents remain unchanged through native follow-up,
resume, compaction and process cleanup. A direct-directory-deny replacement
fails native Bubblewrap startup for the absent directory on Codex 0.164.0;
retain the [documented adaptation](../../docs/development/AGENT_HARNESS_COMPATIBILITY.md#codex-service-reserved-directory--retain-native-replacement-fails).

Select one node when iterating on one defect. The public runtime must remain
outside native stores. The same service Run module includes complete bounded
campaign cases: CLEAN, one or multiple independent defects repaired with real
native read-only tools and fresh re-review, and interrupted proposal with no apply.
An additional configured-MCP campaign completes the repair while each original
Step retains an empty effective MCP catalog and real native Code Mode attempts
MCP access in every reasoning phase. The separate model-free service policy
case sends the actual native MCP RPC for the exact registered server/tool
identity and requires refusal. These observations use the actual worker/native
connection; a parent-process client monkeypatch cannot observe a fresh worker.
Native threadless discovery may initialize that server; workload tools remain disabled,
no MCP tool call reaches it, and its native configuration/private canary remain
unchanged.
They retain the original native
batch apply, regression, verification, linked Runs and process cleanup. These cases
establish neither real-account sign-in/refresh nor cross-Run native session adoption
or WSL2/container compatibility.
The owned Run's capability gates exclude ambient MCP/extension tool access and
refuse unproven exclusion or unsupported versions before its first model turn.

The installed Codex context probe drives the real executable through the original
Run and an independent verification Step. A bounded local Responses fixture
requests real tools, reports enough usage to trigger native automatic compaction,
and checks frozen task, Skill and qualified Hashmarks instructions through the
observed response chain and the continuation carrying the returned compaction item.
The user message carries the exact task, while the complete frozen payload stays
in privileged instructions. The probe checks both independently, including
continuation after compaction, and rejects a full-payload user duplicate.

The four cases select API-key or ChatGPT authentication with HTTP or WebSocket
transport. The ChatGPT cases use synthetic tokens, account discovery and a local
HTTPS backend with an ephemeral test CA and server certificate (`openssl` required
for the fixture). ChatGPT HTTP requests retain native Zstandard compression; that
case requires Python 3.14's `compression.zstd` and skips explicitly on older Python.
Discovery and inference use distinct local HTTPS origins; inference must reach
the discovered backend.
The WebSocket cases require successful upgrades and actual model frames, check
privileged warm-up instructions and native incremental `previous_response_id`
links, and reject HTTP inference
fallback as WebSocket proof. These tests do not prove model reasoning quality or
live account access. On Linux, an isolated network namespace keeps the entire
fixture local (requires native `unshare` and `ip`, with the committed uv
environment already materialized):

```sh
OH_GOON_NATIVE_CODEX=/path/to/codex \
unshare --user --map-root-user --net sh -c \
  'ip link set lo up && exec uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_codex_context.py'
```

Select the installed version to qualify explicitly; this conformance check is
not an additional ordinary startup prerequisite. The native client owns transport
retries and compaction. Reconnect diagnostics may recover only through a later
native completion; explicit failed turns, missing completion and physical command
failure still cannot pass.

The installed managed-Codex review probes select a complete public native
installation and its explicit runtime root. They exercise a direct native Run and
initialized shipped Plan and Goon workflows through config inspection, validation,
lock and waited execution. Inspection, validation and locking make no model request.
Through the original Run, Bubblewrap and inference broker, a local Responses
fixture requests a real native tool and then supplies a compact complete-scope
review claim. The probes check source write,
host-private read and host-loopback denial, host-only credential isolation,
qualified Hashmarks/Skill delivery on both requests, and canonical retained
review membership:

```sh
OH_GOON_NATIVE_CODEX=/opt/native-codex/bin/codex \
OH_GOON_NATIVE_CODEX_RUNTIME_ROOT=/opt/native-codex \
uv run --offline --frozen --no-sync --project backend pytest -q -m certification backend/tests/integration/services/test_native_codex_managed_review.py
```

Keep the native distribution layout and companion programs in that public root;
never select a credential store. Missing explicit selections skip this optional
certification test. Its provider, model and host-only credential are synthetic;
no real account or inference quota is used. The synthetic model may select native
fallback metadata, so this proves installed managed transport, physical isolation
and typed review admission, not model-specific code-mode behavior, live model
quality or a successful dogfood campaign.

The backend-owned protected Codex profile has a separate installed probe. Its
managed HTTP fixture uses the selected installation's bundled `gpt-6.1-sol`
metadata and real Code Mode helper through the original typed read-only review
Run. It verifies denied source/Git mutations, absent authentication files, allowed
scratch, full instructions, native follow-up and compaction. Its host-only broker
credential is synthetic. This is separate from the legacy synthetic ChatGPT
HTTP/WebSocket matrix above; protected WebSocket is not qualified. It requires
Linux Bubblewrap and the selected complete public native installation:

```sh
OH_GOON_NATIVE_CODEX=/opt/native-codex/bin/codex \
OH_GOON_NATIVE_CODEX_RUNTIME_ROOT=/opt/native-codex \
uv run --offline --frozen --no-sync --project backend pytest -m certification backend/tests/integration/services/test_native_codex_context.py -k installed_protected_managed_codex
```

These synthetic probes do not access real credentials or establish live account
refresh, arbitrary final-record secrecy, complete repair convergence, WSL2 or
container compatibility. [The selected profile contract](../../docs/AGENT_PROVIDERS.md#native-owned-authentication-and-configuration)
records those boundaries. Keep the complete public installation outside the real
authentication home; never copy credentials into these tests.

The former live-account refresh helper has been removed. It opened the selected
real `auth.json` to inspect `last_refresh`, started a new account server against
that home and forced account refresh. A bounded read and boolean result still
expose native credentials to the test process; that route does not meet
native-store exclusion. The home-based refresh/sign-in recipe is withdrawn.
Existing synthetic authentication fixtures remain separate.

The [legacy live coding baseline](integration/services/test_native_codex_live.py)
retains its original Run and immutable independent verifier without that helper.
It is opt-in real inference against native Codex's existing sign-in, with no test
credential-content reads, token export, forced refresh or new account-server
process. It proves only local coding and independent verification. It is not
qualification for the new native-service/private-store contract, and has not been
rerun for that contract. Missing explicit selections still skip this optional
baseline; a selected coding failure still fails the test.

The baseline enters through `oh-goon ai` with an explicit native catalog,
caller-selected Skill and frozen reference resource. It exercises a range-merging
repair and a multi-module NDJSON reporting CLI, including lazy record validation,
aggregation, exact filtering, UTF-8 input and error exits. Each case starts with a
failing immutable verifier, then checks ordered verification Steps with quoted
paths and literal arguments. Hashmarks follow-up, Skill delivery and native model
settings remain observable separately from independent verification results.
On Linux, file-backed stdin and file inputs also exercise the reporting CLI under
a native 64 MiB memory limit; other platforms explicitly skip that one case.

The reporting scenario also selects a third verifier for a minimum-count feature
that remains outside the first repair task. The first native Step succeeds while
that independent check fails, retaining `COMPLETED` / `ATTENTION_REQUIRED` and CLI
exit 1. A second `oh-goon ai --handoff-from` Run adds the feature and reruns all
three checks. The probe checks fresh captured bytes and Hashmarks identity,
untrusted prior context with no permission authority, and unchanged first-Run
outcome, source admissions and recorded Steps after the follow-up succeeds.

The stocktake case repairs a multi-module CSV reconciliation CLI. Its independent
checks cover single-pass input, duplicate SKU totals, missing inventory sides,
exact filtering, quoted and UTF-8 fields, and malformed-input error behavior.
It omits `--agent` to exercise the Codex CLI default while retaining an explicit
signed-in profile and the same Hashmarks, Skill and verification boundaries.
Select `-k stocktake` when iterating on that case.

The deployment-order case repairs a JSON deployment manifest tool. Its immutable
checks cover deterministic dependency ordering as services become ready, shared
and duplicate edges, full manifest validation, disconnected cycles, nonmutation,
a chain beyond the recursion limit, and atomic UTF-8 CLI success/error behavior.
Select `-k deploy-order` when iterating on that case; it uses the same original
Run, qualified Hashmarks follow-up, frozen Skill and source-edit boundaries. It
also requires a successful producer search for the public function and checks
revision-bound source evidence against the frozen broken implementation.
Its list and search execute in one native shell command, proving that each
producer payload retains its own evidence interpretation when commands are batched.
The live cases require the exact supplied list command and its admitted paths and
discovery qualifications; an envelope alone cannot satisfy the follow-up check.

The ledger case repairs a persistent SQLite import CLI. Independent connections
check duplicate-ID idempotence, exact integer totals, late-conflict/parser/iterator
rollback, corrected retries and persistence across native CLI processes. Verifier
databases stay outside source. Select `-k ledger` for this case. All live cases
check original supervisor quiescence and require edited source members to remain
single-link regular files without symlinked parents, matching normal source admission.

The safe-ZIP case repairs a bundle extraction CLI. Independent verification checks
binary/Unicode contents, archive member names/types, duplicate and prefix conflicts,
uncompressed byte limits, and late policy/CRC failures before destination effects.
Archives and destinations are verifier-owned temporary data. Select `-k safe-zip`;
concurrent destination custody remains outside this ordinary coding task. Its
workspace name contains a literal dot to exercise native project-key transport.

The Node.js HTTP case repairs an ESM binary download handler and single-range
parser. Native Node serves real loopback requests for byte-exact full/partial
responses, HEAD, malformed/unsatisfiable ranges, method/path errors and factory
input isolation. The coding Step keeps its existing network restriction; the
immutable verifier owns the HTTP server and closes its connections. The second
verification Step runs the explicitly selected public Node's native syntax check
over the edited modules. Select `-k http-node` and supply `OH_GOON_NATIVE_NODE`
outside the authentication home; no npm dependencies or runtime installation are
needed.

The framed-JSON Node case repairs an incremental binary telemetry codec and CLI.
Its immutable checks cover every chunk split, coalesced messages, Unicode byte
lengths, typed-array views, strict UTF-8/JSON errors, truncated EOF and frame caps
before further input is pulled. Native async iteration supplies lazy consumption
and awaited upstream cleanup on cancellation/error. Real stdin/file CLI probes
check repeated drains without listener warnings and complete output on late failure. Select
`-k frames-node` with the same explicit public Node executable. This case claims
a per-frame limit and incremental consumption, not a global process-memory bound.

The document-patch case repairs a Python configuration patcher with an explicit
four-operation JSON Patch subset. Independent checks cover pointer escapes,
ordered array/object edits, root/null boundaries, recursive JSON type equality,
detached values and failure atomicity for one-pass operation iterators. Native
UTF-8 file/stdin CLI checks reject invalid and non-finite input without partial
stdout or input-file writes. Select `-k document-patch`; verifier data stays
outside source and the same frozen Skill/Hashmarks and original Run checks apply.

The async-window case repairs an asynchronous ETL mapping library. Independent
checks cover concurrent ordered results/errors, one-pass bounded submission,
native awaitables, source failures and awaited worker cleanup on explicit close
or caller cancellation. Event barriers prove concurrency without timing-based
speed claims; an eager-input tripwire bounds the broken fixture. Select
`-k async-window`; only its mapper module may change, with the same original
Run, immutable verifier, qualified Hashmarks and frozen Skill boundaries.

The CIDR-policy case repairs an offline IP access-policy library and CLI. Native
`ipaddress` owns parsing and canonicalization; independent checks cover longest
prefix selection, IPv4/IPv6 separation, conflicting duplicate networks, full
one-pass rule validation, detached policy state and atomic file/stdin CLI errors.
Select `-k cidr-policy`; only the policy and CLI modules may change, with the
same original Run, qualified Hashmarks delivery and immutable verifier checks.

```sh
OH_GOON_NATIVE_CODEX=/opt/native-tools/bin/codex \
OH_GOON_LIVE_CODEX_HOME=/path/to/existing/.codex \
OH_GOON_LIVE_CODEX_MODEL=gpt-6-luna \
OH_GOON_NATIVE_NODE=/usr/bin/node \
uv run --offline --frozen --no-sync --project backend pytest -m certification backend/tests/integration/services/test_native_codex_live.py
```

With the same explicit executable and existing native sign-in selection,
`test_live_native_template_workflow.py` executes initialized shipped Plan and
Goon selections through the public CLI, lock, native coding and a project
verification Step. An independent verifier first fails the original sample and
then passes its real edited source; verifier and project-check bytes must remain
unchanged. Codex alone handles sign-in. The harness never opens auth or env files.
The module covers both `codex_login` and `codex_service` profiles. Service cases
also require the complete public runtime and check original native Step policy,
state separation, empty MCP catalog and process-cleanup evidence:

```sh
OH_GOON_NATIVE_CODEX=/opt/native-codex/bin/codex \
OH_GOON_NATIVE_CODEX_RUNTIME_ROOT=/opt/native-codex \
OH_GOON_LIVE_CODEX_HOME=/path/to/existing/.codex \
OH_GOON_LIVE_CODEX_MODEL=gpt-6-luna \
uv run --offline --frozen --no-sync --project backend pytest -m certification backend/tests/integration/services/test_live_native_template_workflow.py -k codex_service
```

The selected native installation and the loaded Oh-Goon/Python runtime must be
outside the authentication-home tree, as required by the existing native tool
permissions. These cases request low reasoning effort and consume real inference;
they do not require a local model server.

The [implemented native-service adapter](../../docs/AGENT_PROVIDERS.md#native-service-adapter-design)
uses a dedicated owned process/session and has the separate synthetic installed
qualification above. Native services retain authentication, configuration and
token refresh. Its initialized Plan and Goon cases also complete real signed-in
service inference and independent verification. Refresh and credential-persistence
qualification must use supported non-secret
native protocol facts, without file reads, token export, forced-refresh/account-server
helpers or broad configuration APIs. A cached authenticated response alone does
not establish refresh or persistence; if native lifecycle events cannot establish
those facts, record them as unverified. The withdrawn refresh helper grants no
live-account lifecycle qualification.

## Shared test support

```text
tests/factories/  named backend test-data builders
tests/fakes/      narrow backend test doubles
```

Do not add a generic helper bucket. Reuse the closest named factory/fake or keep test-specific setup inside the owning test module.

Hosted Agent staging tests select `agent_staging_scratch` from
`factories/fleet_plan_executor.py`. After their local leases end, it restores
directory delete permission within that test's pytest-owned scratch; pytest
retains deletion authority. Sealed modes remain in force during assertions,
symlinks are not followed, and cleanup errors are not suppressed.

## Finding a test

After locating implementation code, move to the matching test-owner directory first. Search inside that directory by the source concept or capability name before searching all backend tests.
