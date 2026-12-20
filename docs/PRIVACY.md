# Privacy and local operation

Oh-Goon runs its control plane on the developer machine. The selected tools,
execution backend and model provider determine which data leaves that machine.
Review those recipients before running a workflow with private inputs.

## Browser storage

The [preferences owner](../frontend/src/app/preferences.ts) stores language and
experience mode in `localStorage`. The [access bootstrap](../frontend/src/app/api/localAccess.ts)
keeps the verified local API capability in the tab's `sessionStorage` when available.

The browser must not become a second source of truth for repository/business state. Do not persist repository locations, exclusions, readiness, operation reports, fleet runs/progress, Git/uv state, or source contents in localStorage, sessionStorage, IndexedDB, cookies, or another browser database.

## Durable backend state

Retained Plan configuration lineage stores only bounded structured decision
metadata: names, occurrence/parent references, source digests/marks, types,
value states and source-selection outcomes. It does not copy input/default/env
values or source snippets. It follows the canonical target/Journal lifecycle,
without a second report database, automatic report files or browser storage.

The folders a user chooses for the local League are a small configuration preference stored in `league.yml` outside disposable run history. It contains only versioned local folder paths; Teams and `goon.yml` state are rediscovered from disk and are never persisted as a shadow catalog.

The canonical SQLite database holds the runtime projection of League folders,
repository exclusions, immutable operation reports and Fleet lifecycle events,
Schedule definitions and execution records. Execution leases record process
and session identity, custody phase, cancellation and resource reservations.
The [execution supervisor and SQLite lease](development/EXECUTION_SUPERVISOR.md)
default to one active Run per runtime and per shared database. Explicit native
capacity supports two under the documented conditions. A reservation can
outlive a terminal Run.

The optional Scout observer keeps only rebuildable analytical metadata/resource observations in an adjacent SQLite sidecar (for example `state.scout.sqlite3`). The sidecar is created only when Scout is enabled, contains no repository source, stdout/stderr, command output, secret/environment values, leases, Journal entries or other execution authority, and may be deleted/rebuilt without changing execution. Because it is a separate SQLite file, Scout analytical writes cannot hold the canonical execution database writer lock.

The default database lives in the operating system's local application-data area. Set `OH_GOON_DB` to override the path. The default League preference lives in the operating system's local configuration area; set `OH_GOON_LEAGUE_FILE` to override it. If `OH_GOON_DB` is explicitly overridden without a League-file override, `league.yml` is kept beside that database.

Treat the database, content store and their backups as sensitive. The Journal
can include resolved commands, task summaries, review findings and explicitly
retained bounded diagnostics. The [Fleet content store](development/TEMPLATE_ARTIFACT_RETENTION.md)
can hold declared artifacts and [frozen Agent deliveries](../backend/src/oh_goon/services/fleet_plans.py)
containing the original task, repository and Skill bytes. Managed persistent
Pi sessions have [separate private storage and retirement](AGENT_PROVIDERS.md#inspect-and-retire-a-saved-pi-session).

The [Enforcer receipt](development/ENFORCER_RECEIPTS.md) excludes retained
stream text. Its names, IDs and fingerprints can still reveal changes.
Review each export before sharing it. [Game Tape](development/GAME_TAPE.md),
Run feedback and live logs expose different information.

`LocalState.read_view()` reads locations, exclusions and the Journal in one
SQLite transaction. On restart, history persists and the runtime restores
League folders from `league.yml`. Earlier results can become stale. Recovery
respects live owners and can leave uncertain effects blocked for reconciliation.

## Local access and network boundaries

The supported server command binds to loopback (`127.0.0.1`, `localhost` or
`::1`). Other accounts on the host can reach that port. Every domain
`/api/*` request must present the server's access capability. The launch
owner generates a 256-bit token or uses the configured value. The public
`/healthz` endpoint returns no repository, Run, Plan, Schedule, Scout or
filesystem data.

The normal browser launch URL carries the capability in the URL fragment
(`#access=...`), which stays out of the HTTP request. The frontend removes
the fragment from browser history before verifying the capability through
`GET /api/local-session` and rechecks it on reload. Browser API requests
send `X-Oh-Goon-Local-Access` only to the same origin, omit cookies and reject
redirects. For `oh-goon app open`, the [launch owner](development/LAUNCH_OWNERSHIP.md)
stores the capability in a private file bound to the launch and owner generation.
Protect the launch URL, browser origin and OS account. Anyone who obtains
the capability can use it while the server accepts it.

The capability authorizes API access. It provides no per-user or per-repository
access control. Run IDs, repository IDs, Schedule IDs and retained-content
references identify objects. Services must still check parent and repository
ownership. Reruns and readmission require a fresh child Run ID. Schedule
occurrences belong to their Schedule and retained content belongs to its
repository. The launcher supplies the capability to the backend service.
Workload command launch strips the capability variable. Plan imports,
selected [model credentials](AGENT_PROVIDERS.md) and OpenSandbox executor
credentials reject its name.
This protects that transport only. Direct trusted commands still have
the caller's OS permissions.

On POSIX hosts, the canonical operational-data root, League configuration root, saved Plan/Lineup roots, admission-lock directory, and per-user exact-file lock directory are actively re-hardened to owner-only directories (`0700`) even when the directory already existed. The operational SQLite database, Scout sidecars, League preference file, saved Plan/Lineup files, and lock files are owner-only (`0600`). On Windows, default state lives under the current user profile and inherits that profile's ACL; custom override paths must retain equivalent user-private ACLs.

FastAPI also adds same-origin Content Security Policy and trusted-host restrictions. The React application talks only to the local `/api` boundary. oh-goon does not add telemetry, analytics, or a source-code upload service.
Opt-in watch notifications use the browser/operating-system Notification API only after the user grants permission. Notification text is generated locally from Schedule health-change projections; oh-goon does not send notification content to a remote service.

Git can contact remotes, uv can contact package indexes and audit tools can
contact advisory services. A selected remote executor receives the workload
inputs needed for execution. Check the [network policy](development/TEMPLATE_NETWORK_AUTHORITY.md)
and the selected execution backend before using private repositories.

## Provider-held conversation context

The selected inference provider can receive the task, Skill instructions,
repository evidence, tool observations and explicitly supplied prior Run
context. The [managed broker](development/AGENT_RUNTIME_OWNERS.md#native-integration-boundaries)
attaches credentials on the host. A workload with no direct external network
access can still send model input through that broker.

For a supervised repair, each [approved alternate](AGENT_PROVIDERS.md#approve-alternate-providers-for-a-supervised-repair)
can receive the task, Skill, captured repository evidence and prior feedback
in a new Run. [Failure feedback](AGENT_PROVIDERS.md#inspect-an-inference-failure)
records bounded observations. A missing reply leaves delivery uncertain
and cannot authorize switching providers.

Each Run requires fresh admission. Prior observations grant no permissions.
Known provider-history selectors require explicit permission in the selected
model policy. That opt-in covers the provider's credential or project scope,
which can span Runs. Provider retention and isolation remain outside Oh-Goon's
control. See [provider-history authorization](AGENT_PROVIDERS.md#provider-held-history-authorization).

## Enforcement

The repository quality gates enforce the local-app/SSOT contract through frontend architecture checks and the backend architecture owner. `make check` exercises the fast development architecture projection; stricter frontend/backend quality owners run in their dedicated checks and certification. Browser business-state persistence, telemetry beacons, external frontend URLs, unapproved backend persistence stores, and direct SQLite access outside the canonical or explicitly allowed Scout analytical persistence boundaries fail the quality gate. Direct localStorage access is allowed only through `frontend/src/app/preferences.ts` for harmless presentation preferences.
