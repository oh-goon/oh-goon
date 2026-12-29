# Authoring a Goon

Oh Goon deliberately keeps normal authoring smaller than the resolved execution model.

```text
Repository → Plan → Goon → Step → Execution / Verification / Evidence
```

An Atomic Goon owns ordered `steps:`. A Composite Goon owns ordered `goons:`. It never owns both. There is no DAG, inheritance, YAML macro system, patch/override model or second dependency model.

## Target-project Python Goon

```yaml
uv:
  project: backend
  group: dev
  lock_mode: frozen
steps:
- run: uv run pytest
```

That is the baseline when the selected project lives under `backend`; omit `project` when
`pyproject.toml` and `uv.lock` are at repository root. `uv:` delegates project validity,
materialization and console-entrypoint execution to native uv. `uv.lock` remains native
dependency authority. Do not copy package lists, lock hashes, cache keys, warm-up Steps,
`.venv` paths or `uv lock --check` into a Goon.

Omit `uv.group` and `uv.extras` for the base project and its runtime dependencies.
`uv.group` selects a native dependency group. `uv.extras: [telemetry, image]`
selects named optional dependencies from `[project.optional-dependencies]`.
Select either or both as the workload needs. Oh-Goon passes each extra as a
native `--extra` argument. Native uv validates the names and their compatibility
against the selected project and lock. The execution lock and Step evidence
retain the selection.
`uv.lock_mode` defaults to `frozen`, consuming the existing native lock without a
metadata-freshness check or rewrite. Select `locked` to require native freshness
refusal. Neither mode updates dependency resolution or falls back to another mode.
Both preserve the execution-lock binding to captured project and lock bytes.

## Independently maintained application source

A separate Atomic Goon can invoke an application that contains no `goon.yml`,
Oh-Goon SDK or catalog layout. When that application is the actual repository
being operated on, register it as the target and use the target-project form
above. The workflow declarations can live elsewhere; no application changes are
needed.

To select application bytes independently of the effect target, declare one
literal source on the Atomic Goon:

```yaml
application:
  path: /absolute/path/to/application
runtime: python
steps:
- run: application-command --help
```

`runtime: python` explicitly selects managed native uv and the application's
installed command. The selected application must contain its native
`pyproject.toml`, `uv.lock`, implementation and required resources; Goon YAML and
README are not application requirements. The same installed command and native
tests can be run directly in the application repository.

For an ordinary explicit command, omit `runtime` and `uv`. That form requires no
Python metadata. For example, `run: sh scripts/check.sh` invokes the captured
application's own script. Commands and interpreters retain their existing
resolved executable authority; source selection creates no ambient fallback.

A live dotenv file (`.env` or `.env.*`) is private runtime configuration, not an
application source input. Capture refuses it before copying or retaining its
bytes. Keep live secrets outside the selected source and use the existing
explicit environment/secret imports. Non-live `.env.example`, `.env.sample` and
`.env.template` files remain ordinary authored templates. This path boundary is
not a content secret scanner; other secrets also belong outside authored source.
Git ignore rules do not select captured membership.

A relative application path resolves from the owning authoring root, regardless
of the controller's working directory, and must stay contained there. An
explicit absolute path selects only that application directory, not its parents.
Application selectors are literal workload declarations, not caller scalar input
interpolation. Select an exact Git root or subdirectory through the same field:

```yaml
application:
  git: https://github.com/your-org/application.git
  ref: main
  path: tools/verifier
runtime: python
steps:
- run: application-command --help
```

Use `path: .` for the Git repository root. Submodules and executable checkout filters are
unsupported; acquisition refuses them before executable project effects.
Native Git acquisition freezes the
commit in the existing execution lock. `workflow prepare run.yml --refresh applications`
explicitly refreshes application pins; `--refresh goons` and `--refresh skills`
retain their separate scopes. Selections sharing an origin/ref must agree on one
commit; a partial refresh cannot silently advance another source kind.
Refreshing an application pin changes future admissions. An already admitted
Run keeps its captured source and original Git commit even while its workflow
is prepared again; later Runs capture the refreshed selection independently.

Local captured bytes and exact Git provenance travel through the existing
resolved Command Step, retained project delivery and admission. App code runs
from a verified private attempt copy, with native environment and outputs owned
separately. Authoring source, acquisition cache and developer `.venv` remain
outside writable execution state. A changed local source requires relocking;
historical readback never reacquires it. Game Tape and `runs handoff --json`
retain the captured source identity, selected uv mode and original outcome.

When the Plan needs a repository, select its registered root as usual.
Selecting an application source grants no permission to modify a checkout,
the developer environment or the acquisition cache.

### Running without a registered repository

For manual verification of one trusted application, select it explicitly in
`run.yml`. Keep the source declaration in the Atomic Goon.

```yaml
version: 2
source: {kind: file-plan, path: ./plan.yml}
target: {kind: application}
```

Use a local file Plan whose command Steps all select the same application
and runtime, including any conditional Steps. A local non-Git directory
can run a plain command such as `sh scripts/check.sh` without Python metadata.
For managed Python, select a local non-Git project or a public Git project
and keep the native project metadata and `uv.lock` within the captured source.
Keep `run.yml` and `goon.lock` outside that directory.

```sh
oh-goon workflow prepare run.yml
oh-goon run run.yml --json
```

Use the returned Run ID with `oh-goon runs tape RUN_ID --json` or
`oh-goon runs outputs RUN_ID --json`. The `application` entry owns the
recorded Steps. The `repositories` list is empty. Export a retained file
by its original Run, Step and declared path without a repository selector.
Each new Run gets a separate owner even when the file bytes are identical.

After a Run finishes, keep its state database and retained content together.
You can move the workflow and application directories or take the Git
origin offline. Use `oh-goon runs list --json` to find the original Run ID.
The history entry identifies the application in `application.subject`.
`runs timeline RUN_ID --all --json` and `runs handoff RUN_ID --json` carry
the same subject and execution ID. Timeline rows link to the original
Step executions. Export still requires the retained file to be available.

This mode uses trusted local execution. Private working copies do not
isolate hostile commands. Repository registration, source review, Shared
Runs, Schedules, Agents, repair, strict deployment and replay are unsupported
for this selection. For a fresh execution, prepare any changed source and
start a new Run. Omitted targets remain invalid.

## Package-owned Python Goon

A reusable Atomic Goon can carry its own complete Python project:

```yaml
runtime: python
inputs:
  label: example
steps:
- run: project-check --label ${{ inputs.label }}
```

Put `pyproject.toml`, committed native `uv.lock`, implementation and resources
beside `goon.yml` and `README.md`. Declare `project-check` in
`[project.scripts]`; run the same installed command locally with native uv.
The project must install after relocation without parent projects, escaping
local dependencies, an ancestor workspace or the Oh-Goon backend.
Contained native uv workspace members are allowed; local dependency, workspace
and virtual lock-source paths stay within the captured package.

`runtime: python` selects this package, independently of the target repository.
Native uv installs it with the selected `--frozen` or `--locked` mode plus
`--no-default-groups --no-editable` into an
owned environment. Omit `uv` for base-only execution. Use `uv.group` for an
additional dependency group and `uv.extras` for project extras.
`uv.project` is invalid for package-owned runtime. Commands
name the installed entry point directly and receive no ambient executable fallback.
The developer's `.venv` is neither reused nor pruned.

With explicit strict `trust_repository_code: false`, native dependency
installation and package builds run inside the selected Step isolation boundary.
The captured source stays read-only; native uv builds from a verified private
copy in the attempt's writable cache and installs non-editably into its owned
environment. The Step's environment, network and resource policy applies to
preparation too. Untrusted attempts start with an empty owned uv cache; host
caches and credentials are not inherited. The current remote provider requires
a deny-all VM, so dependencies must be available inside the captured project
or supplied by native uv itself. Missing isolation prerequisites or unavailable
dependencies fail without a host-build fallback. Ordinary local execution and
the default trusted policy retain their existing preparation behavior. An
installed environment does not establish strict or APP qualification.

A literal `working_directory`, such as `scratch/results`, selects a contained
subdirectory created in each Step's owned output workspace. Artifact and file
output paths are relative to that directory. Python package working directories
and artifact/output file paths must be literal so source capture can exclude
generated state before inputs are bound. Use typed inputs in command arguments;
target-project Goons retain their existing path behavior.

The compiler captures the complete authored project once through the existing
source snapshot and Hashmarks owners. Code, lock, metadata and resources bind
execution identity; changed source requires relocking. Environments, caches,
`goon.lock` and declared generated output locations are excluded from package
source. Execution consumes the captured package, with source, environment and
writable output roots kept separate. Relative outputs and artifacts resolve
under the attempt working directory. Keep program logic in installed code and
declare its produced files normally. See the [Python Goon decision](../architecture/ADR_PYTHON_GOON_PROJECTS.md)
and the complete [Iris package](../../templates/goons/ml/iris-train/README.md).

`run:` is parsed into argv and executed directly without a shell. It rejects shell operators, redirects, command substitution, multiline shell and inline programs such as `python -c` or `sh -c`. If a command needs real logic, expose it through the repository's real CLI/script, for example `uv run verify-release`. Generic reusable logic belongs in a real tool or a backend-owned typed capability, not a hidden template scripts library.

Step IDs are optional. Declare `id:` only when later dataflow refers to that Step or when a semantic identity materially improves evidence.

## Executable authority

Ordinary typed/native operations derive their executable need from the operation itself.
Canonical Oh-Goon `make` workloads also derive child-executable need from the selected Make target,
owned scripts, npm package scripts and locked package-bin providers. Canonical Goon YAML therefore
**does not repeat that derived set in `tools.allow`**.

For canonical Make workloads the repository-owned `backend/goon-execution-requirements.json`
contains only independent workload permission policy, keyed by the derived
`make:<target>` owner. Its `workload_tool_permissions` mapping supplies the ceiling;
it does not repeat Step IDs, kinds, imports, environment, egress, workspace/cache, or
artifact/output semantics. Static admission proves:

```text
derived need ⊆ independent permission
```

and `backend/src/oh_goon/canonical_goon_tool_authority.json` transports the exact derived set into
the packaged runtime Step contract. That generated file grants nothing: `make check-generated` and
static admission reject it when it no longer matches native/Make/npm derivation. A candidate adding
`curl` to a Make target therefore discovers a new requirement but cannot authorize `curl`.

`execution.shell` remains readable explicit execution intent. For canonical workloads it does not
bypass the independent permission ceiling; the admitted exact Step authority still comes from the
proved requirement/permission closure.

For non-canonical single-Step Atomic Goons, `tools.allow` remains the explicit positive permission
form when repository-owned command delegation really requires authority-bearing child executables.
It is intentionally limited to one Step so a convenient header cannot broaden siblings. Do not use
it to mirror package-local executables already owned by `uv`/npm/native typed operations.

An admitted shell receives Oh-Goon's fixed **sandbox shell-support toolset** (for example `cat`,
`cp`, `cut`, `mkdir`, `rm`, and `sha256sum`) without making authors enumerate every core utility.
Those support executables are not ambient PATH: Fleet resolves, freezes, hashes, and evidences each
one and exposes them only inside the already-bounded sandbox. The fixed support set never includes
authority-bearing tools such as `curl`, `git`, `npm`, or `uv`. Changing the support set changes
execution-authority identity.

## Inputs

Use ordinary scalar types first:

```yaml
inputs:
  typechecker:
    type: choice
    choices: [pyright, ty]
    default: pyright
    description: Type checker to run using native project configuration
```

A few domain types exist so authors do not copy large validation regexes:

- `hostname`
- `repository_path`
- `git_revision`
- `digest`
- `semver`
- `duration`
- `kubernetes_name`
- `kubernetes_deployment_name` (DNS subdomain, up to 253 characters; unlike the single-label `kubernetes_name`)
- `oci_repository`
- `oci_reference`
- `choice`

`pattern:` remains an advanced escape hatch for unusual string contracts. Core/simple templates should almost never need it.

## Explicit dataflow without ceremony

Use inputs and Step outputs directly where possible:

```yaml
steps:
- id: prepare
  run: uv run prepare-release
  outputs:
    RELEASE_TAG: .fleet/release-tag.txt
- run: uv run publish ${{ steps.prepare.outputs.RELEASE_TAG }}
```

Do not create `variables` merely to alias an input, env value or Step output. Do not route a Step output through `env` simply so another command can reference it. Outputs should exist only when later work really consumes them or when a result must be published.

Host-backed environment is different because it is an authority boundary. Secrets remain explicitly declared and imported only into the Step that needs them:

```yaml
env:
  REGISTRY_TOKEN:
    from: host
steps:
- run: uv run publish
  imports:
    env:
    - REGISTRY_TOKEN
```

Ambient host environment is not implicit pipeline state.

To deliver an already-bound public Goon input as process data, declare an explicit
input source and import only that environment name into its consumer Step:

```yaml
env:
  CATALOG_CANDIDATE_JSON:
    from: input
    name: candidate_json
```

The `candidate_json` input is declared by that Goon. This transport reuses the
original scalar binding: strings remain exact, booleans use `true`/`false`,
integers use their ordinary text, and null becomes an empty value. Missing input
names fail during resolution. Values are never recursively interpolated; an
environment declaration using `{value: ...}` remains literal, including any
expression-like text. The resolved export participates in execution identity.
The [catalog renderer](../../templates/goons/general/catalog-render/README.md)
uses this boundary so metadata does not enter command arguments or ambient
process state.

Environment and output declarations use mappings keyed by their public names.
Step workspace selection uses `workspace: {from: repository}` or the explicit
producer form, and locked uv selection belongs at Goon level. Resolved-model
`workspace.source`, per-Step `uv`, list-form env/outputs, and `git.action` are
not alternate authoring spellings. Typed Git Steps use `operation` and their
operation arguments directly.

## Native command ownership

A Goon invokes native tools; it does not reproduce their semantics in YAML, shell, Make, or helper code. Package managers, Docker/BuildKit, Kubernetes, Git, test/lint/type tools, and platform commands remain semantic owners of the operations they expose. Add only the Oh-Goon-specific inputs, isolation, executable/environment authority, sequencing, and evidence required by the Step. See [Native tool authority](NATIVE_TOOL_AUTHORITY.md).

## Requirements and execution plumbing

Do not declare facts the execution boundary already knows. In particular, a CI/CD Repository target is already required to be a Git repository. Normal command Goons should not repeat repository identity, executor-capacity inheritance, default timeouts, command exit status, stdout/stderr evidence or UV cache lineage.

Repository-specific requirements remain valid when they are real capability prerequisites. Typed observation/infrastructure capabilities may also require explicit security or mutation details. Do not remove those boundaries merely to make YAML shorter.

## Shipped template identity

A shipped Plan, Composite Goon or tool-invoking Atomic Goon is exactly:

```text
templates/goons/<category>/<name>/
├── goon.yml
└── README.md
```

An Atomic Goon with `runtime: python` additionally contains its standalone
Python project, including `pyproject.toml`, `uv.lock`, implementation/resources
and optional tests. Native build configuration owns the Python layout.

Plan and Goon YAML reject top-level `name:` and `description:`. The package
path owns the exact logical identity, such as `python/test`, and `README.md`
owns the human description. A saved Plan uses its explicit local key;
repository-root Goons keep repository and source provenance. Version 1 is the
default, so normal authoring omits `version: 1`.

A Composite Goon is simply:

```yaml
goons:
- python/ruff
- python/typecheck
- python/test
```

Imports use exact `category/name` package identities. There is no package alias,
fuzzy lookup, recursive search, inheritance, overlay, or deduplication. Written
order and duplicate imports are preserved.

## Import occurrences

A Plan or Composite Goon may give an individual import a compile-time occurrence
name using `as:`:

```yaml
goons:
- import: python/typecheck
  as: second-checker
  with:
    typechecker: ty
```

The package still resolves as `python/typecheck`; `second-checker` identifies this exact
occurrence in compiled Steps and provenance. `as:` belongs only on an `import:`
mapping in `goons:`, never on an Atomic Step or package definition. Names begin
with a lowercase letter, contain lowercase letters, digits, and internal
hyphens, end with an alphanumeric character, and have at most 40 characters.
`inputs`, `outputs`, `goons`, `steps`, `self`, and YAML-like literals are reserved.

Explicit names must not collide with any explicit or generated import ID in
the same list, regardless of ordering. Unnamed repeated imports keep their
existing ordinal numbering even when an intervening occurrence has `as:`.
Names are local to the parent; nested qualified IDs retain the 80-character
limit. Producer references use the exact local occurrence, such as
`${{ goons.update.outputs.KUBERNETES_GENERATION }}` when `update` names the
actual producing import.

Changing `as:` changes compiled identity and related provenance. Re-resolve the
edited source and its lock through the existing resolver; do not rename an
already admitted Run or Schedule. Input routing and source-location inspection
consume those same compiled IDs.

Public outputs remain explicit `outputs:` mappings. There is no wildcard or
automatic exposure of new child outputs. Any proposed shorthand needs actual
authoring evidence and the same visibility and permission boundaries; see
[template UX evaluation](../templates/TEMPLATE_UX_D_EVALUATION.md).

An import may also declare `phase: review`, `adjudicate`, `repair`, `regression`
or `verification` for a bounded Agent review–repair loop. Label an import or its
children: every concrete Step must belong to exactly one phase, in that order.
Phase membership participates in the execution lock. Ordinary imports need no
phase. See [Agent loop authoring and execution](../AGENT_SKILLS.md#native-agentic-reviewrepair-loop)
for phase contracts and caller limits.

## Plans expose; Goons own

A plain Plan import uses the Goon's defaults and automatically exposes its unambiguous public inputs to caller values:

```yaml
goons:
- python/quality
```

The selected Goon owns the input contract and internal forwarding. The Plan repeats neither. Use `with: {typechecker: ty}` on the import to fix an intentional override; that bound input is then excluded from automatic caller inputs. An optional Plan `inputs: [name, ...]` narrows its public interface. Shared unbound names retain independent defaults; a caller override requires explicit `pass:`/`with:` recipient selection. References such as `with: {project: '${{ inputs.backend_project }}'}` expose a renamed caller input directly from the child's contract.

## Typed infrastructure Goons

OCI and Kubernetes Goons may be more detailed than Python command Goons because credentials, registries, mutation targets, optimistic concurrency and other security boundaries are real semantics. Those typed capabilities must not define the mental model for ordinary Goon authoring.

## Review rule

When reviewing YAML, ask: **does this declaration express user intent/security/domain semantics, or is it backend execution bookkeeping?** Keep the first. Move the second behind the execution boundary.

For shipped catalog changes, run the template/parser/resolver tests before broader backend acceptance. Guardrails should stay small and structural; do not grow another release-gate framework around the simple contract.

## Composite inputs expose child contracts

A Composite Goon exposes the names it wants callers to see. Unique names project their child contracts without repeated forwarding:

```yaml
inputs:
- base_registry_hostname
- containerfile
- context
- platform
goons:
- oci/image
```

The child Goon remains authority for type, default and validation. If one exposed parent input is forwarded to more than one child, those child contracts must be identical or resolution fails. Explicit bindings select recipients; otherwise a unique matching child input is projected. Multiple matching children require explicit bindings.

On a Plan or Composite Goon's recipient import, `pass: [containerfile, context]` is a
shorthand for explicit same-name parent-input `with:` bindings. The existing
compiler expands it before source-graph materialization. `pass:` and `with:`
may share an import only when their child targets are disjoint. Producer
outputs and workspace references stay in `with:`; `pass:` adds no inheritance,
value source, caller-level fan-out, or Step-time resolver. See
[input resolution and transport](TEMPLATE_INPUT_RESOLUTION_TRANSPORT.md).

## Resolve external values before execution

External CI names are boundary names, not reusable Goon input names. Bind them to one canonical child input with `from:` and validate the resolved value against the child contract before any Step runs:

```yaml
- import: python/typecheck
  with:
    typechecker:
      from:
      - env: PYTHON_TYPECHECKER_OVERRIDE
      - env: PYTHON_TYPECHECKER
```

Sources are tried in order. The first defined value wins. If no source is defined, the child's declared default applies; otherwise a required input fails resolution. This is deliberately only resolution, not an expression language.

Repository YAML may be read without `yq` or shell code:

```yaml
- import: python/typecheck
  with:
    typechecker:
      from:
        yaml:
          path: project.yml
          key: checks.typechecker
```

TOML works the same way, which is useful for values already owned by
`pyproject.toml`:

```yaml
- import: python/typecheck
  with:
    typechecker:
      from:
        toml:
          path: pyproject.toml
          key: tool.company.typechecker
```

For a repository file whose entire contents are one scalar value, use the
deliberately smaller `text` source:

```yaml
- import: python/typecheck
  with:
    typechecker:
      from:
        text:
          path: TYPECHECKER
```

`text` trims surrounding whitespace and accepts exactly one non-empty line.
It is not a mechanism for importing scripts or arbitrary text blocks.

The path is repository-relative and cannot escape the repository boundary. Git identity is read through the backend Git observation boundary:

```yaml
- import: python/release-metadata
  with:
    revision:
      from:
        git: commit_short_sha
```

`env`, repository `yaml`, repository `toml`, one-line repository `text`, and
verified `git` metadata are the complete safe-source set. Structured file
sources use simple dotted keys only. Do not add jq/yq expressions, templating,
conditionals, concatenation, file-format autodetection, or shell evaluation to
input resolution.

Input resolution is for ordinary non-secret values. Credentials and tokens remain on the existing explicit secret/environment authority path so their bytes do not become resolved Plan inputs or lock/evidence content.

## Small validation contracts

Prefer readable constraints and visible defaults:

```yaml
inputs:
  image_name:
    starts_with: my-image-storage/
  platform:
    type: choice
    choices:
    - linux/amd64
    - linux/arm64
    default: linux/amd64
  timeout:
    type: duration
    default: 5m
```

Inputs default to `type: string`. Declare `type` when another type adds a constraint, and use `min`/`max` for integer bounds. An input with neither `default` nor `optional: true` is required. `required`, inner `name`, `input_type`, `minimum`, and `maximum` are resolved-model fields and are rejected in authoring. Use `non_empty: true` when whitespace-only strings are invalid; keep constraints that express real workload requirements. A scalar definition is a default with its native YAML type: `retries: 2` defines an integer default, and `verbose: false` defines a boolean default. Small domain types such as `semver`, `duration`, `kubernetes_name`, `kubernetes_deployment_name`, `oci_repository`, and `oci_reference` exist only where they replace repeated domain validation without creating a new validation language. Kubernetes namespace/container values use a single DNS label (`kubernetes_name`), while Deployment resource names permit DNS subdomains (`kubernetes_deployment_name`). Generation and image values produced by upstream Kubernetes Steps remain structural output bindings: compile-time typing must not pretend those runtime-produced bytes are present at admission.

## Resolution is declarative; computation is code

Simple fallback belongs to input resolution. Project-specific computation does not. For example, release-name composition belongs in a normal tested project function:

```python
def resolve_release(release: str, *, prefix: str = "", suffix: str = "", override: str | None = None) -> str:
    if override:
        return override
    return "-".join(value for value in (prefix, release, suffix) if value)
```

Expose it with normal project tooling:

```toml
[project.scripts]
resolve-helm-release = "project.deploy:resolve_helm_release"
```

and keep the Goon small:

```yaml
steps:
- run: uv run resolve-helm-release
```

**Validation/resolution can be declarative. Business/project computation belongs in project code.** Do not grow `if`, `case`, `concat`, `format`, template expressions, or another scripting language in Goon YAML.

## Artifact retention

`steps[].artifacts[]` declares actual produced files, not command logs or
execution metadata. Use [template artifact retention](TEMPLATE_ARTIFACT_RETENTION.md)
for the backend-owned `evidence` versus `content_store` distinction, strict and
captured-project verification publication boundaries, artifact export,
retained-reference lifetime and catalog examples.

## Shipped network authority

Default Steps have `egress.mode: none`; a native executable/tool grant is not
network permission. For the exceptional online security-audit Goons and for
choices among destination allowlists and host-unrestricted access, use the
[canonical template network authority guide](TEMPLATE_NETWORK_AUTHORITY.md).
A shipped unrestricted Step must spell out `capabilities.egress.mode` and
its own README must document why a narrower, verifiable policy is not yet
possible. Do not infer outbound authority from `network: true` shorthand.

## Internal self-hosting and browser preflight semantics

[Self-hosting verification boundaries](TEMPLATE_SELF_HOSTING_BOUNDARIES.md)
explains the difference between an admitted repository and an explicit upstream
published source workspace, and why browser transport, engine, harness and runtime
checks must not be merged merely because native commands share prerequisites.

## Project-owned Goons and caller overrides

Follow [the template developer journey](../../templates/README.md). Import a project package with its exact `category/name` plus `from: ./goons`; that source stays inside the root authoring workspace and never shadows shipped imports. Plans expose unique unbound direct inputs automatically; Composite Goons declare their public interface. Both support explicit recipient `pass:`/`with:` bindings.

An explicit Git import selects the exact package directory:

```yaml
goons:
- import: general/project-check
  from:
    git: https://github.com/your-org/workflows.git
    ref: main
    path: goons/general/project-check
```

The path ends in the imported `category/name` and contains `goon.yml`.
`lock` acquires source and freezes the exact commit in `goon.lock`; ordinary
locking and runs retain that pin, including after cache loss.
Paths sharing one origin/ref keep the same captured commit even when new imports
are added or reordered. A complete Plan selected from that same source retains
its existing pin as well.
`workflow prepare run.yml --refresh goons` explicitly refreshes Goon/Plan source selectors.
`--refresh skills` remains separate. Inspection uses cached source only and
reports unavailable source without fetching. Git acquisition does not execute
project code or install dependencies. For a complete Git-hosted Plan and its
local packages, use the explicit `git-plan` selection in the
[run configuration guide](TEMPLATE_INPUT_INSPECTION.md).

Put caller scalar values in the selected `run.yml` under `inputs`. `workflow validate`,
`lock` and `run` transport that one selection to the canonical Goon binder; there
is no values-file overlay or input-flag precedence. Inputs do not alter package
selection. A changed execution choice requires an explicitly refreshed lock.

For an explicit human review tied to repository contents, use the optional
single-target [`target.reviewed_source` flow](../goon-lock.md#binding-an-explicitly-reviewed-repository-source).
Observe before discovery/review, keep the selection and lock outside the reviewed
target, and prepare only after approving the exact candidate values. The existing
admission owner refuses source drift; relocking alone cannot approve a new source.

For target-project Python Goons, reference declared inputs from `uv.project`,
`uv.group`, or individual entries in `uv.extras`. Commands default to that
project working directory.
Package-owned Python Goons keep their package source and attempt working roots
distinct from the target repository. Native tools own their project configuration,
including discovery and coverage policy. Output/artifact paths are authored
relative to the command working directory and resolved before execution.
