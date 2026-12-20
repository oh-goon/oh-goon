# Release reproducibility

This is a dependency/reproducibility reference, **not a release entrypoint**. The canonical release frontdoor remains `make prepare-release`.

Python dependency intent is authored in `backend/pyproject.toml`; native uv is the sole resolver and `backend/uv.lock` is the exact committed resolution authority. `make sync` is the only normal dependency-authoring path: before it publishes new lock bytes it asks native uv to create an ephemeral venv and perform a dependency-free editable install of the backend with uv-only sources disabled. That proves the same Hatch editable-package metadata/hook mode consumed by normal project materialization without invoking the release-wheel lifecycle or mutating the canonical project environment. Native `uv lock` then authors the lock and native package managers materialize the authored locks.

For Oh-Goon's own backend, `make init` uses `uv sync --locked`. Repeated
commands may use `uv run --offline --frozen --no-sync` to consume the prepared
environment. `make backend-lock-check` checks publication policy and asks uv
to verify freshness with `uv lock --check`. If uv cannot establish freshness,
that qualification remains incomplete.

Fleet Steps use the [selected lock mode](GOON_AUTHORING.md#target-project-python-goon).
The default `frozen` consumes the lock without checking freshness. Explicit
`locked` requires uv to verify it. Strict execution also separates
[trusted and untrusted preparation](../CI_CD_CONTRACT.md#normal-trust-and-resources-are-resolved-machine-policy).
Trusted projects can warm a Run-owned cache for offline installation.
Untrusted projects defer installation and builds to the isolated attempt.
Each attempt uses its own environment and launches the prepared command with
[`uv run --no-sync --no-env-file`](NATIVE_TOOL_AUTHORITY.md#delegation-invariant).
The [release package Goon](../../templates/goons/oh-goon/release-package-store/goon.yml)
selects the backend project's build group.

The Hashmarks release wheel is intentionally declared as a standards-based PEP 508 direct reference in `project.dependencies`. Do not move release dependency identity into `tool.uv.sources`: uv documents those sources as uv-only development metadata, while Oh-Goon release dependency metadata must remain visible to standards-compliant build/install tooling. Hatch is configured to admit the direct reference because it is deliberate published metadata, not a local development shortcut.

Release-wheel construction separately uses `uv build --no-sources` after the release owner has produced `generated/release/static`. This ensures an accidental future `tool.uv.sources` entry cannot become hidden build authority while preserving the stricter rule that a standard wheel cannot be built before the frontend release payload exists. The committed uv lock must use repository-approved public registries or public GitHub release artifacts; repository-local/path/vendor dependency sources are rejected by the Oh-Goon publication policy.

Release assembly has one pre-materialization dependency-admissibility owner: `make release-locks-check`. It asks native uv and npm to validate their committed locks once, then the release path transports that decision into locked materialization and build. `make release-accept` does not re-probe the same locks, and release-version identity checking does not independently re-run package-manager compatibility checks.

Installed release acceptance uses that canonical wheel and the existing native
uv.lock-derived fresh installer. It verifies installed package origin, then runs
the CLI with Node, npm and browser tools absent from its explicit runtime PATH.
Lightweight views preserve application state; preparation and the attended Run
use the original admission/worker/Step owners. Fresh history and a missing-uv
failure must preserve the selected database, lock and earlier successful Run.
Only then does the existing UI/API acceptance use `app serve` and its restart
journey. Building the bundled UI still requires frontend tools; the CLI proof
does not claim a frontend-free release build or replace browser/APP qualification.

Acceptance removes its private installation and state only after the complete
runtime journey succeeds. Any runtime issue or exception retains that directory
and reports its path; establish original-owner quiescence before removing it.

The ordinary installed-package regression uses the same native wheel builder
with a synthetic UI fixture to protect package and CLI boundaries. Its result is
distinct from qualification of a real UI-bearing wheel produced by
`make assemble-release` after caller-owned checks. Neither path introduces
another installer or dependency resolver.

Release version stamping remains a deliberately narrower operation than dependency qualification. The version owner uses `uv version --frozen`; it must not run `uv lock --check`, resolve dependencies, or materialize an environment. The already-qualified `backend/uv.lock` must remain byte-identical across stamping. Lock freshness belongs to the earlier native qualification boundary, not to version mutation.

A same-version retry skips native authoring only when the existing source version metadata also agrees, including npm's lock version fields and certification `source_version` fields. Drift returns to the original native uv/npm and certification stamping owners; generated OpenAPI is regenerated on both paths. The transition checks the same source-version coherence used by packaging before reporting completion and restores its captured authoring state if convergence fails. This checks release identity, without resolving dependencies or requalifying lock freshness.

Frontend dependency authoring remains native npm lock authoring. There is no Oh-Goon package resolver, dependency mirror, reconstructed lock, uv-lock normalizer, retained dependency wheel authority, or hidden release source table.
