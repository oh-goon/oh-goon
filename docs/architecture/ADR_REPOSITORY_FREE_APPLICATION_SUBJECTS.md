# ADR — Run an independent application without a registered repository

**Accepted · [#340](https://github.com/oh-goon/oh-goon/issues/340).**
See [application authoring](../development/GOON_AUTHORING.md#running-without-a-registered-repository)
for the manual CLI contract. Ordinary CLI P0/P1 work proceeds independently.

## Decision

Allow a caller to select **one captured application as the subject of one
manual Fleet Run**. The Atomic Goon still declares where its code comes from.
The Run owns the execution workspace and retained references. The caller
grants no effects on a League repository.

Consider an operator who has a training project and a separate Plan. When
the only result is a model, they can run the captured trainer,
inspect the original Step and export the model without registering a directory.
If the work needs to modify a checkout, the operator must still select that
repository and satisfy its existing admission policy.

## Evidence at the time of the decision

Baseline reviewed at [90f8004c](https://github.com/oh-goon/oh-goon/commit/90f8004ce764d9c57422578111a442209464725c).
The [Python Goon ADR](ADR_PYTHON_GOON_PROJECTS.md#independent-application-binding)
separates executable source from the effect target. The
[current walkthrough](../../examples/independent-application/README.md)
retains the initializer's target. Git metadata is optional for an exact
registered filesystem root. Registration and subject identity still matter.

| Merged evidence | What it establishes | Remaining boundary |
| --- | --- | --- |
| [#72](https://github.com/oh-goon/oh-goon/pull/72) and [#177](https://github.com/oh-goon/oh-goon/pull/177) · [independent application journeys][journeys] | Local Python and plain commands use captured code. The copied example preserves its generated target and reopens the Run. | The plain shell journey initializes Git and registers the target. It does not exercise an unregistered non-Git application. |
| [#86](https://github.com/oh-goon/oh-goon/pull/86) · [filesystem selection][filesystem] and [native export][journeys] | An explicitly registered non-Git directory can run and export a Python application. A broad scan need not discover it. | The recorded Step still belongs to a repository ID. The current [v2 selection][selection] uses paths. |
| [#228](https://github.com/oh-goon/oh-goon/pull/228) · [live refresh][refresh] | An admitted Run keeps its Git commit during refresh. Equal output bytes can share storage while each producer retains a distinct reference. | The fixture uses a local Git origin and repository-owned references. A pinned remote without a registered target needs its own proof. |

The gap extends beyond CLI validation. [`project_source_transport`][lifecycle]
required one delivery per repository ID and project digest at the baseline. With
zero repositories that set is empty. The [executor][executor] still needs an
owned delivery, and [export][retention] still needs a recorded owner. None of
the merged journeys qualifies repository-free execution.

## Selection and compatibility

Extend the v2 `run.yml` target choice with an explicit application variant.
The Plan still imports the Goon and the
Goon's existing `application` field is the sole source selector.

```yaml
version: 2
source: {kind: file-plan, path: ./plan.yml}
target: {kind: application}
```

Accept an ordinary trusted-local verification Plan whose executable Steps
are commands bound to the same independent application. Check the entire
resolved graph, including conditional Steps. Preserve occurrence order and
distinct outputs. Require one source selection, captured identity and runtime
policy across occurrences. Equal bytes from different origins do not satisfy
that rule. Start with a local file Plan so a remote **application** and remote
workflow authoring can be tested independently.

| Selection | Baseline behavior | Approved first scope |
| --- | --- | --- |
| Local non-Git Python directory | Supported with a registered target | Allow a literal local application with native project metadata, lock and installed command. |
| Pinned remote Git Python project | Git application source with a registered target | Allow a public origin, ref and contained project path with the exact commit pinned in `goon.lock`. Apply the same native Python requirements. No local target checkout or private authentication. |
| Local non-Git plain application | Plain commands supported with a registered target | Allow explicit argv such as `sh scripts/hello.sh` with a resolved tool over captured files. No implicit uv or Python metadata requirement. |
| Existing `target.repository` or `target.repositories` | Existing singular or plural selection rules | Unchanged, including registered filesystem roots, independent application inputs and package-owned Goons. |
| Missing, null, empty or mixed target | Existing validation applies | Refuse implicit application mode. Reject `--register-target`, reviewed repository tokens, repository IDs or an all-repositories request combined with this variant. |
| Outside the first scope | Existing repository rules apply | **UNSUPPORTED** for this variant. Refuse other source combinations, repository-dependent Steps, Shared Runs, Schedules, Agents, repair, candidate execution, strict placement, rerun and readmission. |

The initial entry is the installed CLI. Expose readback and cancellation
through the existing Run interfaces. Reject application submission on any
ingress that cannot carry the same typed selection and checks. Dispatch on the
subject before [`requested_fleet_repository_scope`][admission-model]. Keep its
refusal of a Plan with neither IDs nor an explicit all-repositories request.
The lower-level `fleet_repository_scope(None)` means all repositories.

## What must be bound

| Fact | Approved rule |
| --- | --- |
| Work to execute | Keep `FleetPlanTarget` and the [execution lock][lock]. [Build and verify][lock-owner] the exact caller-file digest and resolved Plan, ordered Steps, inputs, runtime and application identity. Run IDs and scratch paths stay out of the lock. |
| Source and freshness | Reuse [`CapturedProjectSource`][project] and [source provenance][git]. A local path names the exact root. Bind its observed filesystem instance separately from Hashmarks content identity. A Git source binds origin, requested ref, commit and subdirectory. A cache path has no subject identity. |
| Admitted subject | Extend [Fleet admission][admission-model] with a discriminated choice between the existing repository selection with its receipts and one application admission. Bind the latter to the Run ID, Plan and lock identity, captured source, ordered consumers and permitted effects. No repository list, fabricated repository ID, Git fingerprint or League enrollment on that branch. |
| Physical custody | Extend [`RepositoryWorkspaceAuthority`][workspace] with an application allocation. Bind the worker claim, subject, allocation, version and exclusive lease to the materialized copy. Give each Step attempt private writable scratch. Neither a digest nor a path grants possession. |
| Retained bytes | Give [project deliveries][target] and [content references][store] a typed owner. For this variant the key is `(application, fleet_run_id)`. Bind outputs to the producing Step occurrence, attempt and declared path. Content deduplication never transfers access. |

Keep the [existing identity distinctions][identities]. An in-place edit may
leave the local root instance unchanged. Replacing the root may preserve every
file byte. Check both from capture through admission. A new invocation must
capture and verify its own source against the lock. Once admitted, the worker
consumes the retained delivery. Moving a ref, editing the original or preparing
another lock cannot retarget it. Existing caller-file and execution freshness
checks still apply. A detected conflict stops work instead of selecting new bytes.

## Owner call graph

The links identify current owners. Each row describes the required change
at that point in the existing [execution path][boundary].

| Order | Existing caller → owner | Application behavior |
| --- | --- | --- |
| 1. Select | [`prepare_configuration`][cli] → [`capture_run_configuration_source`][configuration] | Parse one snapshot. Branch on the explicit target before League lookup. Reject incompatible requests before acquisition. Preserve passive inspection and preview limits. |
| 2. Freeze | [`FleetPlanResolver`][resolver] → [`analyze_fleet_plan_sources`][graph] → [`capture_project_source`][capture] | Resolve one graph. Reuse bounded capture, native Git acquisition and lock verification. Preserve Hashmarks membership and freshness. A missing or changed pin cannot select a branch tip during Run. Only `workflow prepare --refresh applications` may advance an existing application pin. |
| 3. Admit | [`FleetPlanService.run`][plans] → [`FleetRunControlPlane.start_prepared_plan`][control] → [`FleetAdmissionPlanner.plan`][planner] | Keep the prepared Plan. The [selector][selector] must return one typed subject. Validate source, command applicability, resources, capacity, path separation, storage and permitted effects before durable admission. |
| 4. Commit | [`FleetRunLifecycle.project_source_transport` and `admit`][lifecycle] → [`ExecutionCoordinator`][coordinator] and [`Journal.admit_run_in`][journal] | Stage verified references under the reserved Run identity. Recheck the revision and caller. Commit the exact subject, deliveries and ticket with `RUN_ADMITTED`. Release only unadmitted references on a proven abort. Resolve an uncertain commit or duplicate ID against the original Journal before cleanup or retry. |
| 5. Claim | [`RunExecutionSupervisor.submit`][supervisor] → [`execute_handoff`][worker] → [`FleetRunExecution.execute`][execution] → [`FleetTargetScheduler.execute`][scheduler] | One fresh worker claims the ticket atomically, activates the original session and consumes the admitted subject once. Revalidate custody without rediscovery or reselection. Preserve the existing capacity and concurrency policy. |
| 6. Fence | [`RepositoryEffectExecution`][effect] → [attempt store][attempts] → [`CapabilityExecutor`][capability] → [`FleetPlanRunner`][runner] | Extend the existing attempt and report types with the application owner. Bind verified inputs and the [workspace lease][workspace]. Check cancellation, worker, lease, version and containment before `EFFECT_STARTED` and before publication. Keep the Git-specific fence on repository work. |
| 7. Execute | [`FleetPlanRunExecutor`][executor] → [project materialization][capture] → [`FleetPlanStepSequence`][sequence] → [command Step][step] | Verify the retained archive and restored content. Use [Run and Attempt layouts][layouts], existing native uv or plain argv, process supervision and [artifact collection][publication]. No synthetic repository baseline. |
| 8. Settle | [`RepositoryEffectSettlement`][settlement] → [Journal][journal] → [Fleet lifecycle][lifecycle] → [Game Tape][tape] | Match the operation, Run and subject before committing the report. Record Step and process events, outcome and cleanup independently. Project the same facts to CLI and API. Worker exit and logs cannot establish success. |

This requires a change to the typed contract throughout the chain. Today
[`RunAdmittedEvent`][events], [Run state][run], [`OperationReport`][report]
and [Game Tape][tape-model] all carry repository-shaped data. Preserve their
repository cases, including historical records. An application Run must show
one application execution with its own Steps and counts. An empty repository
collection must never produce an apparent success. Generate API and frontend
contracts from the backend when the public shape changes.

## Effects, failure and recovery

- **Read and prepare.** Keep authored paths contained and refuse escaping
  links, live dotenv state and foreign source or lock authority. Separate
  acquisition credentials from workload inputs. Native Git may acquire only
  the authorized selection. Native uv owns dependency preparation and its
  cache. The captured project's `uv.lock` still governs Python dependencies.
  Preserve frozen versus locked semantics and explicit group selection.
  A failed install cannot authorize a host-command fallback.
- **Execute.** Allow writes only to the owned attempt, managed environment,
  scratch and declared outputs under their existing owners. No writes to
  developer source, the developer environment, Git state, other workspaces
  or acquisition storage. No implicit host secrets, mounts, publication or
  network grant. Reject requests for unsupported capabilities before launch.
  The [standard trust model][trust] still assumes trusted code. A private
  copy alone cannot confine hostile code or prove network isolation.
- **Retain and export.** Follow [artifact policy][retention]. Collect after
  physical settlement. A settled failure may retain diagnostics. Evidence
  alone, a digest or a historical `PRESENT` cannot authorize export. Check the
  live owner, reference, kind, lease, digest, size and exclusive destination
  at export. Reject foreign, released, corrupt or missing references and
  cancelled or uncertain execution. Never fall back to live source.
- **Recover.** Use [original effect recovery][recovery] and [workspace
  reconciliation][reconcile]. Distinguish proven pre-effect abort, committed
  result and possibly started work. Preserve unknown effects, leases and
  scratch until reconciled. A new Run ID cannot bypass an unresolved fence.
  Stale workers cannot publish, release another lease or overwrite history.
  Cleanup failure stays visible. Never auto-replay ambiguous work.

## Consequences and follow-up

The cost is carrying a subject choice through every existing owner, including
historical readers. Leaving registration mandatory excludes the remote case
with no local target. Registering scratch would grant repository rights to
disposable paths. Making repository identity optional would leave ownership
ambiguous. A second runner or scheduler would split admission and recovery.

The decision covers explicit selection, the three supported source types
and Run ownership of effects and stored references. Recovery qualification
remains separate from admission and execution.

### [#339](https://github.com/oh-goon/oh-goon/issues/339) — implement admission and execution

1. Implement the typed path through durable settlement. Run all three source
   cases with real native commands. Match the exact source, lock, output and
   cleanup to the admitted subject. Check that the developer environment,
   original source and an unrelated Git checkout remain unchanged.
2. Start from working controls. Change files in place, replace a local root
   with equal bytes, corrupt a pin or lock, substitute a foreign delivery and
   lose a lease. Refuse each at the first responsible boundary before use.
3. Race admissions and worker claims. A duplicate request with the same ID
   and identical admission may return the original Run. Conflicting reuse
   must fail. Prove one execution, no cross-Run access and no bypass of
   capacity limits. Require current owner and architecture checks.

### [#343](https://github.com/oh-goon/oh-goon/issues/343) — recovery and historical readback

The [application journeys][journeys] check that a settled Run can be read
after its source disappears. Worker loss requires separate recovery proof.

1. Run each source through fresh installed CLI processes. Move or remove the
   source after admission. Reopen the original Journal in another process
   and compare Run, Step, events, Game Tape, outputs, handoff, [API][api],
   CLI and export. Preserve prior Runs without reacquisition or replay.
2. In separate focused PRs, interrupt Git/network acquisition, uv/cache
   preparation and output publication. Exercise cancellation, worker loss,
   unknown cleanup and restart. Pair each fault with a healthy control.
   Verify that partial state cannot look complete or erase a prior result.
3. Prove refusal at [Schedule creation][schedules] and before a [scheduled
   child][schedule-execution] can run. Refuse application-only candidate
   recapture. For repository work, [recapture][graph] must keep the
   [frozen independent verifier][recapture] and reject a changed binding.

Final signoff stays **BLOCKED** until the applicable original tests and
these separate journeys pass. Missing evidence remains **INCOMPLETE**.

[selection]: ../../backend/src/oh_goon/core/models/run_configuration.py
[filesystem]: ../../backend/tests/unit/entrypoints/test_run_configuration_cli.py
[journeys]: ../../backend/tests/integration/services/test_independent_application_sources.py
[refresh]: ../../backend/tests/integration/services/test_live_application_refresh.py
[lock]: ../goon-lock.md#independent-application-sources
[lock-owner]: ../../backend/src/oh_goon/core/execution_lock_identity.py
[project]: ../../backend/src/oh_goon/core/models/fleet_plan_resources.py
[git]: ../../backend/src/oh_goon/core/models/git_sources.py
[admission-model]: ../../backend/src/oh_goon/core/models/run_admission.py
[target]: ../../backend/src/oh_goon/core/models/target.py
[store]: ../../backend/src/oh_goon/integrations/fleet_content_store.py
[identities]: ../development/ARCHITECTURE_DECISIONS.md#git-is-optional-repository-native-metadata-not-source-authority
[boundary]: ../execution-boundary.md
[cli]: ../../backend/src/oh_goon/cli_configuration.py
[configuration]: ../../backend/src/oh_goon/services/run_configuration.py
[resolver]: ../../backend/src/oh_goon/services/fleet_plan_resolver.py
[graph]: ../../backend/src/oh_goon/services/fleet_plan_source_graph.py
[capture]: ../../backend/src/oh_goon/integrations/python_goon_projects.py
[plans]: ../../backend/src/oh_goon/services/fleet_plans.py
[control]: ../../backend/src/oh_goon/services/fleet_run_control_plane.py
[planner]: ../../backend/src/oh_goon/services/fleet_admission.py
[selector]: ../../backend/src/oh_goon/services/target_selection.py
[lifecycle]: ../../backend/src/oh_goon/services/fleet_run_lifecycle.py
[coordinator]: ../../backend/src/oh_goon/runtime/execution/coordinator.py
[journal]: ../../backend/src/oh_goon/runtime/journal.py
[supervisor]: ../../backend/src/oh_goon/runtime/execution/run_supervisor.py
[worker]: ../../backend/src/oh_goon/_application_worker.py
[execution]: ../../backend/src/oh_goon/services/fleet_run_execution.py
[scheduler]: ../../backend/src/oh_goon/services/fleet_target_scheduler.py
[effect]: ../../backend/src/oh_goon/services/repository_effect_execution.py
[attempts]: ../../backend/src/oh_goon/runtime/effect_attempts.py
[capability]: ../../backend/src/oh_goon/services/capability_executor.py
[runner]: ../../backend/src/oh_goon/integrations/fleet_plans.py
[workspace]: ../../backend/src/oh_goon/runtime/workspaces.py
[executor]: ../../backend/src/oh_goon/integrations/fleet_plan_run_execution.py
[sequence]: ../../backend/src/oh_goon/integrations/_fleet_plan_step_sequence.py
[step]: ../../backend/src/oh_goon/integrations/fleet_plan_step_execution.py
[layouts]: ../../backend/src/oh_goon/core/path_layouts.py
[publication]: ../../backend/src/oh_goon/integrations/fleet_plan_step_publication.py
[settlement]: ../../backend/src/oh_goon/services/repository_effect_settlement.py
[events]: ../../backend/src/oh_goon/core/models/run_events.py
[run]: ../../backend/src/oh_goon/core/models/run.py
[report]: ../../backend/src/oh_goon/core/models/operation.py
[tape]: ../../backend/src/oh_goon/core/game_tape_projection.py
[tape-model]: ../../backend/src/oh_goon/core/models/game_tape.py
[trust]: ADR_EXECUTION_FIRST_PROPORTIONAL_SECURITY.md
[retention]: ../development/TEMPLATE_ARTIFACT_RETENTION.md
[recovery]: ../../backend/src/oh_goon/services/effect_recovery.py
[reconcile]: ../../backend/src/oh_goon/runtime/run_workspace_reconciliation.py
[api]: ../../backend/src/oh_goon/api/routes/fleet_runs.py
[schedules]: ../../backend/src/oh_goon/services/schedules.py
[schedule-execution]: ../../backend/src/oh_goon/services/schedule_execution.py
[recapture]: ../../backend/tests/unit/services/test_application_sources.py
