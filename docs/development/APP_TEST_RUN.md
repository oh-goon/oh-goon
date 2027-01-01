# Development test run

## Purpose

Use the [focused edit loop](../DEVELOPMENT.md#focused-edit-loop) to run the
affected case while editing. Once the change is coherent, choose **one** of
`make check` or `make test`. They select the same checks and keep separate logs.
For constrained machines, check the [local test resource budget](../DEVELOPMENT.md#local-test-resource-budget)
and [when a PASS can be reused](../DEVELOPMENT.md#resume-input-authority).

## Run

From the repository root, run `make init` to prepare a fresh checkout. Then
run `make check`. Both `make check` and `make test` rely on the prepared
environment and skip dependency installation.

By default, the comparison includes changes since `origin/main` and untracked
source. Set `VERIFY_BASE` explicitly when you need another base. The following
command checks one local commit plus any working tree edits.

```bash
make test VERIFY_BASE=HEAD^
```

Both targets call `scripts/development_check.sh`. It captures the source
identity, runs `make change-check` in focused mode and checks that the
source stayed stable. The selected tests and static checks depend on the diff.

## Result semantics

| Observation | Next step |
| --- | --- |
| `RESULT: PASSED` and `FOCUSED / NOT_FULLY_VERIFIED` | Record what ran and inspect the `unverified` list. Selected checks can pass while a changed file still lacks a verifier. |
| `SELECTION_UNVERIFIED` | Selection is incomplete. For a missing comparison commit, restore the intended base or set `VERIFY_BASE` to its available SHA. For a missing verifier, resolve the reported coverage gap. Rerun before relying on the result. |
| `BLOCKED` | The runner could not establish or retain a stable checkout. Verify setup and rerun with the source held still. |
| `FAIL` | Inspect the first failing command or selection diagnostic. Fix it and rerun. Work may stop early. |

A failed or blocked check exits nonzero. Record any unrun, interrupted or
timed-out checks as unverified. Keep APP certification and release results
separate from local feedback.

## Persistent run log

The terminal streams the result. When log storage is available, the runner
also keeps logs under
`${XDG_STATE_HOME:-~/.local/state}/oh-goon/run-logs/<repository-key>/`
by command kind. Use `make test-log` for the latest `make test` output and
`make logs` to locate other logs, including those from `make check`.

## Later boundaries

| Question | Command or evidence |
| --- | --- |
| Can I rehearse the candidate checks locally? | `make merge-check` is optional. A successful rehearsal produces selected proof for independent validation. |
| Was this candidate verified for merge? | Check the required hosted `merge-gate` for the exact candidate and base. See the [CI contract](../CI_CD_CONTRACT.md). |
| How can I diagnose the whole app? | `make verify` runs whole-app diagnostics and continues independent checks after a failure. `make broad-diagnostic` runs the broader development checks. |
| Where do I get APP PASS? | `make certify` runs the [APP certification Plan](APP_CERTIFICATION.md) on the initialized checkout. |
| What covers release regression? | `make release-check` runs the complete portable suite. `make prepare-release` packages the certified source. |

### Backend dependency staging

Use `make test-python-core-diagnostic` to sample tests against compatible
packages already on the host. This separate diagnostic excludes
`dependency_complete` cases and reports its own prerequisites. A missing
package on the host tells you nothing about the native `backend/.venv`.

Before collection, the hosted diagnostic now binds a machine-readable host-capability receipt to `backend/pyproject.toml`, the exact host interpreter, `project.requires-python`, and observed dependency versions. `cryptography` is a mandatory hosted capability: the observed version must satisfy the repository-owned minimum and the probe must exercise the product-facing Ed25519 sign/verify, PEM serialization/load, and X.509 certificate build/load surfaces, so stale distribution metadata cannot hide a broken native/OpenSSL binding. The capability probe runs isolated from ambient `PYTHONPATH`; the subsequent diagnostic replaces rather than extends ambient `PYTHONPATH`, preventing tests from importing a different cryptography copy than the one that was certified. An installed but incompatible/broken declared dependency blocks the diagnostic; missing non-required leaf packages remain explicit capability gaps rather than product failures. A native uv artifact-cache miss is a different fact from host-package availability and must never be described as “cryptography is unavailable.” The host capability receipt is diagnostic-only and can never satisfy native `.venv`, BP2, or certification authority. Its schema identity is owned by `repository_tooling.hosted_dependency_capability.SCHEMA`; the hosted diagnostic receipt verifier consumes that producer-owned identity rather than maintaining a second schema constant.

The certification-bootstrap stdout framing is also single-owned. `repository_tooling.certification_bootstrap_protocol` owns only the success/error record identities plus their JSON record framing. `cli_developer.py` constructs the success/error payloads and emits them through that protocol owner; `workflow.py` extracts the matching records through the same owner before applying workflow validation and decisions. Error classification, bootstrap authority, payload contents, and workflow policy remain outside the protocol module. Missing, malformed, or duplicate bootstrap records fail closed rather than allowing a copied private spelling to become a second transport authority.

`DIAGNOSTIC_SURFACE`, `DIAGNOSTIC_BATCH`, and `DIAGNOSTIC_BATCH_LIMIT` can widen the same runner without introducing another setup; for example `make DIAGNOSTIC_SURFACE=backend-unit DIAGNOSTIC_BATCH=5 DIAGNOSTIC_BATCH_LIMIT=4 test-python-core-diagnostic`.

`make test-python` and `make test-python-complete` offer separate fast and
complete backend checks. The [APP Plan](../../templates/plans/oh-goon/self-verification/plan.yml)
selects [backend P0](../../templates/goons/oh-goon/backend-p0/goon.yml),
which calls `make verify-p0`. Use the evidence from the Plan itself to
confirm certification.
