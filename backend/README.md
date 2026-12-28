# Backend

Start with `AGENTS.md`. This README is the backend navigation map: it tells you where behavior lives and which local commands are safe to run before you understand the whole repository.

## First minute

From `backend/`:

```bash
make -C .. backend-install
uv run --offline --frozen --no-sync pytest tests/unit/<owner>/<focused_test>.py
uv run --offline --frozen --no-sync ruff check src tests
uv run --offline --frozen --no-sync mypy
```

`backend-install` consumes the committed native uv lock, including the required
Hashmarks dependency. Use root `make init` when working with both backend and
frontend. `make -C .. diagnostic-system-check` is an optional diagnostic after
initialization; it is not a prerequisite for installing the environment.

Run `make -C .. backend-dependencies-check` to check Hashmarks without
installing anything. Source startup compares the declared direct wheel with the single
Hashmarks entry in the native lock without launching uv. Installed builds use their own distribution requirements.
Both verify the installed version, source, import path and loaded producer.
If the manifest and lock disagree, inspect `make -C .. backend-lock-check`.
For a stale development environment use `make -C .. init` explicitly.

Before submitting a backend change, run focused owner tests and `make -C .. check`.
The same relevant fast policy supplies hosted proof; complete backend/integration
portfolios run on the full regression schedule. Add the smallest actual
API/DB/process proof needed for the changed boundary, with a named reason for
any necessary slow exception.


The backend check includes mypy's strict `oh_goon` package selection from
`pyproject.toml` before behavior tests. Edited test files receive separately
selected typing checks.

For fast feedback on the same package, run `make -C .. ty-acquire` once to
materialize the pinned optional Astral ty tool in uv's tool cache, then run
`make -C .. ty-check`. The check is offline and uses ty's native configuration
in `pyproject.toml`; normal backend sync and the committed project lock remain
unchanged. It reports errors directly and does not replace the required strict
mypy check. ty currently has no equivalent to mypy's `no-untyped-call`
protection; replacing that gate requires an explicit decision about this remaining
policy difference. ty ignores mypy suppression comments, so the few intentional
overrides have their own narrow, documented ty exceptions.

Supported Make validation gates, including `backend-check`, `test-integration`,
profiling, coverage and certification, inherit native host quotas and affinity
by default. Use `OH_GOON_TEST_CPUS=2 make -C .. backend-check` to select a CPU
ceiling; an unset variable or `OH_GOON_TEST_CPUS=0` adds no ceiling. A positive
budget requires cgroup v2 and native systemd user CPU control; unavailable
enforcement stops before test execution. Direct focused `uv run ... pytest`
commands remain native and do not acquire the Make-owned CPU scope.

The opt-in `OH_GOON_LOCAL_TEST_PROFILE=ram` instead defaults an unset CPU
setting to two and rejects zero. Its one-use captured-packet handoff
and native CPU admission are described in the
[local test resource budget](../docs/DEVELOPMENT.md#opt-in-ram-first-local-tests).

Backend and integration Make gates use the existing bounded pytest batches,
retain their original pytest configuration and markers, and default locally to
one worker. Local relevant `make check` requests two workers; relevant hosted
verification requests four workers. Complete backend
and integration CI gates request two through `BACKEND_CHECK_TEST_WORKERS=2` and
`INTEGRATION_TEST_WORKERS=2`. The existing resource-budget owner clamps requested
workers to native CPU and memory capacity and any configured ceiling. These
explicit Make settings also support local isolation/performance qualification.
Exact native collected test cases retain class
and parameter suffixes, allowing the existing timeout refinement to split large
files within the new 180-second per-batch timeout. An omitted
`BACKEND_CHECK_TEST_ROOTS` still
delegates selection to native pytest `testpaths`. Coverage retains file batches
and the complete selected scope, combining native child data before applying the
existing floor once.
See [test resource budgets](../docs/DEVELOPMENT.md#local-test-resource-budget)
for supported scope, diagnostics and parallel-invocation limits.

If you add, change, or remove a FastAPI route or public request/response model, return to the repository root and run `make generate`. Never edit generated frontend contract files by hand.

Use this checkout's CLI through its prepared environment:

```bash
uv run --offline --frozen --no-sync oh-goon --help
```

The optional global `cli-install` target builds a standard wheel, which requires
the release owner's generated UI payload. It is not required for backend
development or the browser-first source startup path.

A built release carries that UI payload; its CLI does not need Node, npm or a
browser on the runtime PATH. Python and the native tools required by the selected
workflow still apply. Release assembly uses frontend tools at build time, and
installed release acceptance checks the isolated CLI before its UI/API journey.

## Source map

```text
src/oh_goon/
├── application.py   public process composition/lifecycle root
├── _application_foundation.py  persistence/execution/safety wiring
├── _application_services.py    Fleet/Schedule/product wiring
├── cli.py           installed CLI entrypoint
├── api/             FastAPI routes, HTTP translation, local web serving
├── core/            domain facts, immutable models, pure policy/validation
├── engine/          native command/git/project execution primitives
├── integrations/    filesystem/process/container/VCS/external effect boundaries
├── runtime/         durable state, lifecycle, scheduling, coordination stores
├── services/        product use-cases that compose lower-level owners
├── scout/           optional read-only cross-run workload/resource observability
├── native_issuer/   installed native Fleet authority issuers
└── repository_tooling/  repository architecture, generation, release and check commands
```

The six general layers are `api/`, `core/`, `engine/`, `integrations/`, `runtime/` and `services/`. The scoped [Scout](src/oh_goon/scout/), [native issuer](src/oh_goon/native_issuer/) and [repository tooling](src/oh_goon/repository_tooling/) packages retain their own boundaries; they are not interchangeable general layers. Put a change in the existing owner that already has the responsibility. Read the [source owner map](src/oh_goon/README.md) for the decision ladder and the [tooling map](../scripts/README.md) for repository commands.

## Entry points

- `src/oh_goon/cli.py::main` — CLI dispatch.
- `src/oh_goon/api/app.py::create_app` — FastAPI application construction.
- `src/oh_goon/application.py::ApplicationRuntime` — public process/service composition and lifecycle root; private `_application_*.py` modules contain concrete construction wiring.
- `src/oh_goon/engine/runner.py` — native engine action dispatch.

Do not start by reading every service or integration module. Follow the task from the relevant entrypoint or nearest test.

## Tests

```text
tests/unit/<owner>/         focused behavior mirroring the implementation owner
tests/integration/<owner>/  backend integration grouped by api/engine/services
tests/factories/             backend test-data builders
tests/fakes/                 narrow backend test doubles
```

Read `tests/README.md` after choosing a source owner. Root `../tests/integration/` is only for behavior that genuinely crosses top-level owners.
Repository-tooling regressions belong in `../scripts/tests/`, even though their implementation is installed from the backend Python project.

## API contract boundary

Catalog preview and native generation share the standalone
[`general/catalog-render`](../templates/goons/general/catalog-render/README.md)
formatter. Native Hatch exposes that source package in editable development;
standard wheels obtain it only from the existing admitted catalog delivery.
Keep validation/serialization there rather than copying it into backend or UI.

The backend owns API semantics. The contract flow is:

```text
backend FastAPI/Pydantic
    ↓
generated/openapi/openapi.json
    ↓
generated/frontend/
    ↓
frontend/
```

Never fix a backend contract bug by hand-editing `../generated/`.
## When a boundary needs additional proof

Stay backend-local by default. Public API/schema changes add regeneration,
generated freshness and affected consumer checks. Repository ownership/layout
changes add architecture and focused tooling protection. Unknown scope remains
unverified; it does not automatically select a complete owner. See the
[root policy](../AGENTS.md#tests-and-change-impact-checks).



## Golden execution loops

### Backend-internal behavior

```text
edit the existing owner
→ uv run --offline --frozen --no-sync pytest tests/unit/<owner>/<focused_test>.py
→ make -C .. check
→ stop
```

If the focused test fails, fix that failure before running the broad backend gate. A backend-internal change does not regenerate API contracts merely because API code eventually calls it.

### Public API/OpenAPI behavior

```text
edit backend API/model authority
→ uv run --offline --frozen --no-sync pytest tests/unit/api/<focused_test>.py
→ make -C .. check
→ make -C .. generate
→ make -C .. check-generated
→ make -C .. test-integration
→ make -C .. frontend-check
```

Generation comes after the narrow/backend checks are green. Never edit `../generated/` to make this loop pass.

### Deployment-only APP readiness

An integrator that **already owns** a live, enrolled original `FleetPreworkProvisioner`
may call `oh_goon.services.certification_frontdoor.inspect_deployment_certification_readiness`
from the **same Python process**. It returns the existing non-authorizing
`OBSERVED_NOT_ADMITTED` projection, using the same Run/inventory/SQLite context
fences as `certify_deployment_run`. A diagnostic observation must never be
transported as Run admission or reported as APP PASS. The
[certification frontdoor](src/oh_goon/services/certification_frontdoor.py) owns this interface. Ordinary
`make certify` does not accept or acquire a Fleet provisioner.
