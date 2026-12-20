# Enforcer run receipts

`enforcer.yml` is a deterministic, non-secret debugging projection for one admitted strict CI/CD run.
It is **not** pipeline configuration and it is **not** another durable source of truth. The append-only
Journal and canonical operation evidence remain authoritative; oh-goon regenerates the receipt from
those facts for any historical run.

The goal is deliberately ordinary: save two receipts and use a text diff to answer **what changed
between these runs?**

```bash
oh-goon enforcer compare before-enforcer.yml after-enforcer.yml
```

Runs also exposes `GET /api/fleet/runs/{fleet_run_id}/enforcer.yml` and a download action.

Comparison validates both files before printing a diff. It returns 0 for
identical receipts, 1 for differences and 2 for unreadable or invalid input.
An error never quotes the rejected file's contents. Regenerate older exports
from their original Runs if they contain stream text or plain text in fields
that now require fingerprints. Existing downloaded copies remain unchanged.

## Recorded facts

The [receipt model](../../backend/src/oh_goon/core/models/enforcer_receipt.py) defines
`oh-goon/enforcer-run/v19`. The [projection](../../backend/src/oh_goon/services/enforcer_run_receipt.py)
renders fields in a stable order for comparison. The YAML excerpts below show selected fields.

The `lifecycle` field groups `status` and its validated timestamps. The separate
`outcome` records the result. A `COMPLETED` Run can have either `SUCCESS` or
`ATTENTION_REQUIRED` as its outcome.

## Source and execution identity

The required [execution reference](../../backend/src/oh_goon/core/models/execution_identity.py)
ties the selected root source to the Plan ID, Plan name and verified execution digest.
`execution_reference.source.sha256` identifies the selected file bytes.
`execution_reference.identity.digest` identifies the resolved execution definition.

```yaml
execution_reference:
  plan_id: <resolved Plan ID>
  plan_name: <resolved Plan name>
  source:
    kind: shared_plan
    plan_key: shared-quality
    sha256: <source SHA-256>
  identity:
    digest: "sha256:<execution digest>"
repositories:
  - repository_id: <selected Team A>
  - repository_id: <selected Team B>
```

Only `shared_plan` carries a `plan_key`. A `team_goon` requires exactly one
repository. A standalone `plan_file` records the digest without the host path.
The parser checks that the reference agrees with `plan.plan_id` and `plan.name`.

`plan.execution` records the resolved CI/CD policy. `fleet_execution` records
the strict placement, derived placement IDs and any rerun or readmission lineage.

```yaml
plan:
  plan_id: ...
  contract_version: <resolved Plan contract version>
  name: ...
  execution:
    purpose: cicd
    trust_repository_code: true
    resources: ...
    repositories: ...
  requirements: ...
  imports: ...
  steps: ...

fleet_execution:
  kind: strict
  placement:
    isolation_backend: ...
    executor_capacity: ...
  placement_ids:
    inventory_id: ...
    health_attestation_id: ...
    placement_id: ...
    reservation_id: ...
```

The parser checks that the IDs match the placement and that the placement
belongs to the same `fleet_run_id`.

## Repository evidence

When a Fleet Plan report exists, `operation` groups `operation_id` with its
typed `outcome`. Otherwise the receipt omits `operation`.

The optional `execution_input` records the names of imported variables and a
digest for each hostname's frozen address set. Values and raw answers stay private.

```yaml
repositories:
  - repository_id: <Team>
    execution_input:
      input_id: <stable execution-input identity>
      admission: ...
      base_workspace: {sha256: ..., byte_count: ..., entry_count: ...}
      runtime_root: {sha256: ..., byte_count: ..., entry_count: ...}
      host_environment_names: [REGISTRY_USER]
      hostname_resolutions:
        - hostname: registry.example.com
          sha256: <digest of the frozen address set>
      host_toolchain_id: ...
      host_tools: ...
      managed_inputs: ...
      content_inputs: ...
      import_applicability: ...
```

Use `host_toolchain_id` and each tool's name, digest, size and authority ID to
compare toolchains. `admission` records the validation ID, requirements ID
and requirement count when requirements were checked.

Each physical attempt appears under `repositories[].steps[].attempts`.

```yaml
attempts:
  - attempt: 1
    returncode: 1
    duration_ms: 420
    tool: ...
    cache_input: {sha256: ..., byte_count: ..., entry_count: ...}
    cache_output: {sha256: ..., byte_count: ..., entry_count: ...}
    retained_cache_reference_id: ...
    egress:
      mode: hostname_allowlist
      policy_id: ...
    resource_policy_id: ...
    retry:
      disposition: SCHEDULED
      exit_code: 1
      policy_reason: "sha256:<reason digest>"
      delay_seconds: 1.0
      next_attempt: 2
```

Cache snapshots use path-free `PlanSnapshotEvidence`. Retry uses
`PlanRetryDecisionEvidence`. Egress keeps the mode and policy ID only.
The schema rejects raw destination rules.

The receipt uses SHA-256 fingerprints for file, folder and path requirement
details, non-applicability explanations, skipped Step reasons and retry
explanations in both the Plan and its attempts. Matching fingerprints help
identify unchanged inputs. They do not make a guessable value confidential.

Each Step result records status, duration, return code when available,
repository-state fingerprints, attempts, teardown, artifact digests and outputs.

```yaml
steps:
  - step_id: tests
    status: COMPLETED
    teardown:
      status: COMPLETED
      attempt_roots_observed: 1
      step_attempts_root_absent: true
    artifact_digests:
      - ...
    outputs:
      - name: IMAGE_TAG
        sha256: ...
        byte_count: 17
```

`teardown` records reasons and counts without host paths. Each published output
keeps its name, digest, byte count and optional producer execution identity.
The original Run retains any captured stream text. The receipt removes
`retained_stream` and rejects that payload on readback. Artifact evidence
includes only the digests of present artifacts.

`plan.imports` records each import's ID, parent, `source_sha256`, requirements
and Step IDs. Each repository's `execution_input.import_applicability` refers
to the same import IDs.

## Explicitly excluded

A receipt must never become a secret dump or a substitute for raw logs. It excludes:

- imported/secret/resolved environment **values**;
- argv and raw command payloads;
- stdout/stderr payloads;
- repository/host filesystem paths;
- raw resolved IP addresses;
- ambient process environment or caller `PATH`.

Hashes and IDs are evidence for comparison; they are not permissions or executable authority.

## Why this belongs to Enforcer

Enforcer's runtime responsibility stays small: prove the resolved run is admissible before effects.
The receipt is a read-only projection of the proof and the later canonical facts. It gives the hockey
persona a useful debugging role without creating an Enforcer daemon, mutable state store, or second
validation engine.

## Resolved step policies

For `oci_build` steps, `repository_policy_id` identifies the resolved
Containerfile, context and registry policy. The root requirements remain
exactly what the author declared.

Resolved Steps preserve typed workspace and cache lineage, retry counts,
exit codes and delays. Egress records only its mode. Keep destination rules,
working directories, conditions, environment bindings, artifact paths and
extension arguments in the original Plan.
