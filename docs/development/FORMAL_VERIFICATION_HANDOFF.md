# Formal verification and boundary qualification — coding-team handoff

Status: proposed delivery plan, not implemented or qualified behavior.
Reviewed baseline: 24375f8162fdf8d217b744068133dbde48f30d74.
Inspiration: [Alien verification](https://github.com/alienlang/alien/blob/main/docs/verification-and-security.md). No Alien runtime dependency or source port is required.

## Authority and scope

Read [contributor rules](../../AGENTS.md), [backend rules](../../backend/AGENTS.md), [canonical lifecycle](OH_GOON_CANONICAL_EXECUTION_LIFECYCLE_REQUIREMENTS.md), [Hashmarks SSOT](OH_GOON_HASHMARKS_MANDATORY_SSOT_API_REQUIREMENTS.md), [native authority](NATIVE_TOOL_AUTHORITY.md), [anti-drift](DOCUMENTATION_ANTI_DRIFT.md), [test quality](TEST_QUALITY.md), [privacy](../PRIVACY.md), [network authority](TEMPLATE_NETWORK_AUTHORITY.md), [supervisor](EXECUTION_SUPERVISOR.md), [Game Tape](GAME_TAPE.md) and [evidence-driven orchestration](EVIDENCE_DRIVEN_ORCHESTRATION_REQUIREMENTS.md). These remain normative owners; this plan routes qualification work and does not supersede them.

Preserve resolve once, transport once, execute once, report once. No new executor, scheduler, permission authority, Journal, repository analyzer, runtime state machine, compatibility shim or proof substitute. Formal models are development-only specifications of OH-Goon obligations, never execution authority or substitutes for native Git, SQLite, OS or tool semantics. Hashmarks supplies repository facts; OH-Goon owns policy and execution; EvalShot owns independent comparative evaluation; agentsCookbook owns portable review methods. No new UI or APP certification prerequisite is implied.

## Work packages

| ID | Deliverable and acceptance | Prerequisites |
|---|---|---|
| WP00 | Pin accessible revision; inventory actual owners, checks, tests, existing proofs, open work and gaps; record exact source references and baseline results | none |
| WP01 | Threat model and scope; distinguish trusted local and selected strict isolation; enumerate trusted computing base, attacker powers and exclusions | WP00 |
| WP02 | Crosswalk existing normative requirements to invariant IDs, owner, evidence, negative control and qualification status; no duplicate normative registry | WP01 |
| WP03 | Extend existing architecture checks for uncovered ownership and dependency violations; demonstrate allowed and forbidden cases | WP02 |
| WP04 | Pilot Hypothesis properties and stateful tests against real owners; retain minimized failures and deterministic reproduction | WP02 |
| WP05 | Targeted mutation controls on passing baseline; demonstrate specific defect detection, not unrelated failures | WP03, WP04 |
| WP06 | Lean 4 ownership, capability attenuation, admission, revocation and receipt integrity proofs; audit axioms and positive reachability | WP02 |
| WP07 | Lean noninterference with explicit observations, resource identity and authorized disclosure; prove integrity separately | WP06 |
| WP08 | TLA+/TLC bounded custody, cancellation, recovery, resource and progress models; report bounds, fairness, counterexamples and completeness | WP02 |
| WP09 | Independent model-to-native trace conformance, including invalid transitions and positive progress; do not reuse production decision logic as oracle | WP04, WP06–08 |
| WP10 | Evaluate static taint and semantic checks against synthetic source-to-sink fixtures; record false positives and dynamic-language limitations | WP02 |
| WP11 | Native isolation, crash/fault injection, resource exhaustion and recovery qualification; retain actual OS and SQLite evidence | WP02 |
| WP12 | Tool/dependency provenance, pinned artifacts, vulnerability and reproducibility checks; reuse native locks and existing release owners | WP01 |
| WP13 | Anti-bypass controls, candidate-bound evidence, independent policy review, stale receipt rejection and proof-assumption audit | WP03–12 |
| WP14 | Measure cost and effectiveness, remove duplication, integrate appropriate focused checks through existing frontdoors | WP13 |
| WP15 | Independent scope-based final qualification, traceability and residual-risk review | all applicable packages |

## Invariant inventory seed

WP02 must crosswalk these topics to existing requirements rather than declare them new runtime semantics.

- ARCH: single execution path, unique semantic owner, allowed dependencies/public APIs, read-only Game Tape and frontend, Hashmarks boundary.
- EXEC: immutable admission, exclusive ticket claim, stale/replayed ticket rejection, ordered Steps, cancellation, terminal truth, exact candidate identity.
- CAP: resource-scoped permissions, attenuation, no self-granted authority, revocation, expiration, capacity conservation.
- INFO: cross-Run, repository, agent, Step, credential and private/public isolation; authorized disclosure and observation policy.
- REC: crash consistency, atomicity, linearizability of claims, causal ordering, uncertain effect quarantine, no blind replay, cleanup and concurrent recovery.
- FORM: safety, conditional liveness, termination, determinism of pure transformations, idempotence only where specified, trace refinement, proof fidelity and non-vacuity.
- VER: negative controls, independent oracle, candidate/policy/tool/environment identity, no stale evidence or gate bypass.
- SUP: dependency provenance, artifact integrity, reproducibility, trusted toolchain.
- PERF: bounded verification cost, no redundant reads or analyses, reproducible two-core comparisons.

## Threat and leakage checklist

Model authorized principals, resource identities, sensitive sources, observable sinks, allowed disclosures, capability lifetime and enforcement. Distinguish logical access from physical enforcement. Include process memory, environment, descriptors, filesystem/symlinks and path races, temporary directories, caches, SQLite/Journal, logs/errors, prompts/responses, external providers, Git/patches, network/DNS, API/browser storage, verification artifacts, recovery/workspaces, timing/shared-resource side channels, subprocess arguments, cross-Run outputs, credential brokers and dependency/build hooks. Use synthetic secrets and isolated fixtures; never publish private data. Explicitly record unmodeled channels and residual risks. No blanket zero-leak claim.

## Tool selection and evidence

Existing Ruff, mypy, pytest and architecture checker (24 registered checks at earlier inspection) are first choice. Hypothesis, targeted mutations, Lean and TLA+ are priority pilots. Evaluate CrossHair, CodeQL, Semgrep, Atheris, Z3, Alloy, Import Linter, OSV/pip-audit, CycloneDX, Sigstore/in-toto and strace/eBPF only for demonstrated gaps. Avoid duplicate analysis and mandatory runtime dependencies. Use native uv lock and existing tool ownership; pin external proof tools with reviewed provenance. Do not silently install or broaden network authority.

Lean: check required theorems with pinned kernel; reject sorry/admit and unauthorized axioms (audit transitive assumptions); document definitions, assumptions, observations and exclusions; show valid transitions reachable and deliberately broken models rejected. Noninterference compares permitted observations across executions differing in unauthorized secrets, subject to explicit disclosure and scheduling assumptions. Abstract proof is not Python or OS proof.
TLC: report exact model/config, bounds, fairness, explored states and termination; bounded success is not unbounded proof. Hypothesis: report settings, seeds/reproduction and actual tested owner. Mutations: start from passing fixture, isolate one defect, retain surviving/equivalent mutations and distinguish unrelated failures.
Native: test real worker claims, cancellation, crash/reopen, ambiguous commits, symlink/descriptor/credential/network boundaries, disk-full, resource exhaustion, lost witnesses and stale recovery; require positive legitimate behavior as well as denial. Strict isolation evidence is scoped to actual host/backend; ordinary trusted execution is not strict qualification.

For each invariant retain requirement reference, owner, source/candidate identity, tool and policy versions, environment, scope, assumptions, command, observed outcome, bounded artifact references, positive and negative controls, limitations and reviewer. Reuse existing evidence owners; do not introduce runtime prose gates or a second result store. PASS requires completed applicable evidence; FAIL retains counterexample; missing/skipped/timed-out required evidence is INCOMPLETE; justified exclusions are not PASS. Distinguish static, behavioral, abstract proof, conformance, physical and adversarial evidence; none substitutes for another.

## Delivery and post-review

Before substantial implementation inspect current source, overlapping PRs and existing tests; establish exact baseline and acceptance. Open focused ready-for-review PRs, use existing owner locations and native commands, preserve public contracts and remove obsolete internal duplication rather than maintain compatibility shims. Use focused local verification and two CPU cores for comparable benchmarks; avoid heavy hosted CI. Record elapsed time, memory, coverage of critical invariants, mutation detection, false positives, flakiness and negative results. No arbitrary coverage target or new APP prerequisite. Missing tools must not be reported as pass.

Review each exact candidate for authority duplication, proof vacuity, model drift, dynamic Python behavior, legitimate workflow progress, information leakage in evidence, unauthorized axioms, test weakening, stale receipts and independent oracle integrity. Policy changes require explicit independent review; protect verification configuration from candidate self-authorization. Repeat correction and relevant native verification after changes. Merge only with applicable checks and review satisfied; record remaining blockers rather than invent evidence.

WP15 completion: all critical requirements within declared scope have owner and applicable evidence, required negative controls detected, no unresolved critical counterexamples, explicit trusted base and residual risks, no duplicate authority, and independent final candidate review. Unqualified scopes remain explicitly incomplete. WP00 is not yet complete; this document authorizes inventory and planning, not a claim that implementation gaps have been exhaustively established.


## Initial source inventory and pilot selection (WP00, partial)

The following source/test references were retrieved at the reviewed baseline. Presence of a test is not a passing result. This is a targeted inventory, not an exhaustive audit.

| Invariant seed | Existing owner and evidence locator | Next qualification |
|---|---|---|
| EXEC-claim | [ExecutionCoordinator](../../backend/src/oh_goon/runtime/execution/coordinator.py) `claim_fleet_worker`, [SQLiteExecutionLeaseStore](../../backend/src/oh_goon/runtime/execution/sqlite_lease.py) `claim_fleet_worker` | Lean exclusive custody model; TLC competing claims; native transaction conformance |
| EXEC-replay | [Lease tests](../../backend/tests/unit/runtime/test_execution_lease.py) `test_fleet_admission_replay_never_adopts_another_runtime_session` | Generate stale token/session combinations without replacing existing regression |
| EXEC-integrity | Same lease tests: `test_owner_critical_mutation_rejects_stale_token_before_write`, `test_finish_as_owner_persists_terminal_mutation_and_releases_lease_atomically` | Atomicity and negative control; real SQLite evidence |
| REC-liveness | Same lease tests: `test_live_owner_is_never_expired_by_elapsed_time`, `test_reused_live_pid_with_different_birth_identity_reclaims_stale_lease` | Model process generation, not elapsed time alone; conditional progress |
| EXEC-supervision | [Supervisor tests](../../backend/tests/unit/runtime/test_run_supervisor.py) `test_supervisor_runs_a_fresh_process_and_rejects_duplicate_or_second_active_run`, `test_two_native_workers_progress_independently_and_third_never_launches` | Model explicit capacity and distinguish per-runtime from shared-store limits |
| INFO-diagnostics | Same supervisor tests: `test_diagnostics_never_publish_native_argv_or_captured_stderr`, `test_exit_observer_failure_never_publishes_protected_transport_material` | Synthetic secret noninterference and native output controls |
| ARCH-single | [X0 contract](../../backend/src/oh_goon/repository_tooling/architecture/x0_single_execution_contract.py) `check_x0_single_execution_path` | Inventory direct/literal dynamic import checks and remaining indirect paths before adding tooling |
| ARCH-observe | [Observability contract](../../backend/src/oh_goon/repository_tooling/architecture/observability_projection_contract.py) `check_observability_projection_contract` | Trace original facts; no new observation authority |
| INFO-api | [Local access middleware](../../backend/src/oh_goon/api/local_access.py) `LocalAccessMiddleware` | Locate API authorization and child/parent binding tests; verify token not inherited by subprocesses |

First executable pilot after WP00–02: exclusive ticket custody. Freeze actual admissible transitions and original transaction owner; exercise positive admission/claim/finish, duplicate/stale/replayed claim denial, cancellation and finish-only submission failure. Do not model all Runs as globally singular: the selected native capacity contract permits two independent Runs under specific conditions. Distinguish logical completion from physical reservation retirement. Do not treat worker exit as terminal success.

Threat model must distinguish malicious workload, mistaken coding agent, unauthorized local API client and compromised trusted host/dependency; guarantees against the last category require separate assumptions. Include cross-principal object-ID binding, revocation races, unauthorized egress and evidence redaction. The frontend is not universally read-only: only observation paths are; authorized mutation requests still pass backend admission.

Before claiming WP00 complete, inventory remaining source/test owners (including frontend, native isolation, agent harnesses, recovery, release and evidence tooling), verify existing formal tool presence and overlapping work, and run a scoped native baseline. No tests or proof tools were executed for this initial source inventory.


## Security authority crosswalk (WP01–02, partial)

These are existing contract obligations, not new runtime policy or established proof results.

| Candidate invariant | Normative/current owner reference | Required positive and negative evidence |
|---|---|---|
| SAFE-REV | [Safety](../SAFETY.md): revision-bound safety cut and admission CAS | Current revision admits; intervening durable mutation invalidates stale proof |
| SAFE-EFFECT | [Safety](../SAFETY.md): generic effect attempt and recovery | Claimed effect progresses; uncertain EFFECT_STARTED cannot automatically replay or roll back |
| SAFE-ATOMIC | [Safety](../SAFETY.md): lifecycle and session finish | Successful owned commit; injected transaction failure/lost response cannot split lease and terminal truth |
| CAP-POLICY | [Policy](../POLICY.md): immutable PolicySnapshot | Correct precedence and deterministic identity; adapter cannot independently change defaults |
| CAP-STEP | [Frozen tool authority](FROZEN_TOOL_AUTHORITY.md): per-Step subset | Authorized Step receives its tools; sibling cannot inherit run-wide inventory or another Step's secrets |
| CAP-NEED | [Frozen tool authority](FROZEN_TOOL_AUTHORITY.md): discovery is not permission | Declared permitted need executes; discovered but unauthorized executable is refused |
| INFO-HARNESS | [Agent runtime owners](AGENT_RUNTIME_OWNERS.md): fresh admission and untrusted prior context | Authorized bounded handoff works; native session/readiness or model text cannot grant effect authority |
| INFO-SOURCE | [Agent runtime owners](AGENT_RUNTIME_OWNERS.md): source closure privacy | Public fixture captured; private answer subtree and live dotenv refused/omitted as specified before acquisition |
| INFO-RECEIPT | [Enforcer receipts](ENFORCER_RECEIPTS.md): privacy-safe projection | Permitted variable names and identities retained; raw imported values and resolved addresses absent |
| ARCH-RECEIPT | [Enforcer receipts](ENFORCER_RECEIPTS.md): Journal authority | Same frozen facts project deterministically; receipt cannot authorize execution or overwrite canonical outcome |

Second pilot after exclusive custody: Step-specific capability isolation. Represent principals by admitted Run and Step occurrence (not merely display names), resources by scoped identity and kind, and permission by the existing admitted policy. Model run-wide capture separately from permission. Prove that a Step cannot receive a resource solely because a sibling is authorized or because it appears in the frozen inventory. Include fixed runtime support only where the existing contract permits it. Use a two-Step synthetic fixture with disjoint tools and secret canaries, positive access for each owner, negative cross-access, and observed subprocess environment/tool availability in the applicable native profile. Compare permitted observations under changes to a sibling's secret, explicitly excluding or separately qualifying timing and authorized disclosure. Test that removing the Step subset guard breaks the property. Do not equate name-only set membership with physical executable identity, path confinement or network enforcement.

WP00 must still locate actual policy, effect-attempt, tool materialization, source capture and receipt implementation/test owners and execute baseline checks. The crosswalk above is contract-backed, not an assertion of source-level coverage. Do not claim exactly-once external effects.


## FORMAL001 — exact claim refinement obligations

Source inspection at the reviewed baseline: coordinator blob a8a41058683f6fa9fa3d70d1f16e27c689a47c3d; SQLite lease blob 23ade9ca5d5665b41e01ace2b2ccef3f1db0905f (links in WP00 inventory).

The admission token remains stable on claim. Authority is the exact current lease and custodian, not token equality. Model Run, token, phase, session, PID, birth identity, cancellation, queued status and selected resource admission. The coordinator rejects recovery-only tickets and requires queued Journal state and matching concurrency in the original writer cut. The store checks exact lease equality, fresh PID/session, positive liveness, resource claim where applicable, then reobserves claimant identity before the SQL CAS. Successful claim changes custody to WORKER_OWNED; rowcount must equal one.

| Control | Expected claim result |
|---|---|
| Exact unclaimed admission, fresh live worker, matching resource evidence | Accepted |
| Same original admission presented after successful claim | Rejected |
| Same token with stale custodian/session/birth | Rejected |
| Different Run or missing lease | Rejected |
| Cancellation before claim writer cut | Rejected |
| Nonqueued Journal state or mismatched concurrency | Rejected |
| Same PID or same database session as predecessor | Rejected |
| Claimant birth/liveness changes before CAS | Rejected |
| Missing/mismatched required concurrent resource witness | Rejected |
| Worker envelope without concurrent admission | Rejected |
| Two competing claims against same original admission | At most one succeeds |
| Two distinct independently authorized admissions | May both progress under selected capacity |

Lean pilot: prove that a successful claim changes phase and exact custodian, that replay of the original lease cannot succeed, and that accepted claims preserve Run/token identity. Include a constructive successful claim witness. TLC pilot: interleave claim, cancellation and competing claim events with a declared atomic writer-cut abstraction. Hypothesis pilot: generate combinations of invalid identity and phase fields against actual owners; keep real SQLite race tests separate from fake process identity fixtures. Negative controls: remove phase/exact predecessor check, cancellation fence or identity reobservation independently; demonstrate the relevant oracle rejects each defect. Do not assume a missing SQL predicate necessarily permits a defect if another guard in the same writer cut still prevents it; classify redundant/equivalent mutations separately.

The model must explicitly assume the native transaction semantics and trustworthy process/resource observations; it cannot prove the SQLite implementation or kernel from an abstract atomic transition. Recovery-only and finish-only submission settlement are distinct from executable worker custody. No exactly-once external effect guarantee. This is a source-derived pilot specification, not an executed proof.


## MODEL001 — recovery and settlement refinement

Source: the pinned SQLite lease owner and coordinator listed above. Ordinary worker claim preserves token; recovery transfer instead creates a successor token and RECOVERY_OWNED custody. Do not reuse the claim theorem for recovery. The recovery transfer requires the original database, caller-owned writer transaction, exact Run/predecessor token, positive predecessor death (PID reuse or unknown liveness is insufficient here), fresh live replacement, no cancellation and successful CAS. The supplied predecessor epoch is validated as positive and returned in lineage; this method alone does not establish equality to an authoritative epoch. Locate and verify the caller's epoch binding before claiming replay protection across recovery generations.

| Control | Required outcome |
|---|---|
| Original unclaimed controller settles submission failure | Finish-only; no executable custody |
| Controller tries submission settlement after worker claim | Reject |
| Exact worker performs terminal settlement | Atomic canonical mutation and lease settlement |
| Concurrent worker finishes logically | RESOURCE_RESERVED persists until native closure |
| Resource closure is absent or mismatched | No slot release |
| Recovery predecessor still live or liveness unknown | Reject transfer |
| Recovery predecessor PID reused by live process | Reject transfer in this specific transfer path |
| Wrong database or stale predecessor token | Reject transfer |
| Two recovery attempts race on same predecessor | At most one successful CAS |
| Recovery successor attempts ordinary execution mutation | Reject |
| Recovery custody cancelled before recovery mutation | Reject |
| Lost response after committed settlement | Reconcile durable facts; do not blindly repeat effect |

TLC should distinguish execution, recovery and finish-only permissions from resource reservation, and model cancellation/claim/settlement interleavings. Lean should prove preservation of Run identity, revocation of predecessor authority, and non-executability of recovery custody in the declared abstraction. Native tests must cover actual writer transactions and verified closure. Investigate the epoch caller and the separate generic dead-lease reclamation path before unifying any liveness theorem: existing generic PID-generation regression and this conservative recovery transfer have different obligations. These are source-derived controls, not findings of exploitable defects or executed tests.


## PROOF-INTEGRITY001 — trusted specification and proof checking

Reference: [Lean proof validation](https://lean-lang.org/doc/reference/latest/ValidatingProofs/). Pin the toolchain and use its matching documentation. Treat unreviewed agent-generated proof code as potentially hostile executable build input, not harmless mathematics.

1. Independently review and freeze theorem statements and transitive definitions against normative owners. Keep the required theorem roster and acceptance policy outside candidate-controlled authority.
2. Build required modules with no errors or unapproved warnings. Inspect transitive axioms; allow only reviewed standard logical axioms (propext, Classical.choice, Quot.sound) where needed. Reject sorryAx, custom assumptions, native-computation axioms and legacy Lean.trustCompiler for externally checked proofs.
3. Evaluate lean4checker --fresh for kernel replay. It is not a hostile artifact parser or sandbox. For untrusted submissions evaluate comparator with --paranoid, independently authored trusted challenge, sandboxed solution build and independent kernels; verify prerequisites before claiming qualification. Challenge placeholders are not accepted solution proofs.
4. Isolate proof builds from credentials, private source, writable trusted policy and unauthorized network. Bind receipts to candidate, challenge, toolchain, required theorem roster and actual checker configuration.
5. Negative controls: indirect sorry, custom axiom, weakened statement, altered transitive definition, omitted theorem, impossible valid transition, stale receipt and failed checker. Require valid constructive witness and positive checker result; retain each counterexample and classify equivalent mutations.
6. Keep mathematical validity, semantic specification review and native conformance separate. Missing checker or unsupported toolchain is INCOMPLETE for any scope requiring it. Do not claim that external kernels establish OS isolation or correctness of the trusted challenge.

No new tool is installed by this specification. Benchmark focused checking on two CPUs before adopting additional gates; no automatic APP certification prerequisite.


## Reproduced experimental evidence (cycles 76–115)

The five original standalone Python experiments are preserved as [historical source listings](formal-verification-experiments/README.md) and as original Git blobs at commit `6531052524760dd264f73e6e5137a90eab5d83a4`. They are historical research fixtures, not production authority or certification gates. Run each with Python 3 (assertions enabled, not -O); no third-party packages required. All five were rerun locally before archival on 2026-12-17.

| File | Reproduced cases and negative results | SHA-256 |
|---|---|---|
| custody_model.py | 1024 combinations, 1 accepted, 1023 rejected; each of 10 omitted guards admits 1 invalid combination; replay rejected even with either of two overlapping guards removed | 6752e9f23ba6667e3cdf446be13557f3c267ddb0c0720642f6f43ea1f961cb35 |
| custody_state_model.py | 10368 combinations, 2 accepted, 10366 rejected; 8 mutation witnesses; 144 ordered claim pairs | dcdf739b21859ddab17c6951c9c821e458a81d9b90e7a5f2a00119d1dd32ac91 |
| step_isolation_model.py | 2048 grants, 956 nonempty; 864 observation pairs, zero leaks; scope/inventory/permission mutants each 956 counterexamples; observation mutant 608 leaks | 657e2e9becfd1e862a37a03fb5cc925215a14d1f0daa9e50b5f7054742dc29dc |
| temporal_isolation_model.py | 21844 cases, 9309 noninterference pairs; disclosure 3226, expiry 176, read 15030, revocation 1232 mutant mismatches | 0bb410b6e0c9aef438a3531889056dfb1be55583f93b66e009b3f059687d29aa |
| transitive_isolation_model.py | 78124 cases, 19531 noninterference pairs; direct/hop-only/strip-label mutants 6333/1744/1744 leaking pairs and 12666/3488/6976 oracle mismatches | bf926f2f06857710c99afc1dba27ec9cde44611e41fe709f25ad146c4b0968f8 |

For historical reproduction only, extract the five original files from the pinned commit into a disposable directory outside the checkout and run them with Python 3 and assertions enabled. Do not register these listings as native verification tests. Use two available CPU cores for timed comparisons; no timings claimed here. The earlier 6912-case report has no recovered source and is unverified, not part of this evidence.

Limitations: Boolean oracle is equivalent to conjunction; typed custody omits journal/resource conditions and only models sequential orders, not real SQLite races. Static scope uses five synthetic resources. Temporal model assumes two-tick expiration and six-event bound; prior disclosure cannot be undone. Transitive model uses three Steps, synthetic labels and six-event bound; no implicit flows, derived data, arbitrary LLM transformations, cross-Run persistence, timing, filesystem or network channels. Mutations are abstract, not production vulnerabilities. Next: implicit/derived flow and provenance, recovery epoch caller, executable Lean/TLA+, native conformance and proof integrity. Do not combine counts into a security score.

### Archive integration correction

[Failed CI run 50088980294](https://github.com/oh-goon/oh-goon/actions/runs/50088980294) rejected all five unowned Python paths with NO_QUALIFIED_VERIFIER during plan admission. The files are now historical documentation listings, not executable repository modules. No verifier exclusion or gate change is introduced. This preserves research, not executable qualification. Future native conformance tests must be authored under their actual backend owner and selected through existing verification membership; moving abstract tests alone would not prove production behavior. Archive correction CI remains unverified until the exact candidate passes.


## Separation review — implementation admission

The archive correction at bee5774ec82650e11a4634c0b39a13e8f3a66a67 passed [workflow 50140378767](https://github.com/oh-goon/oh-goon/actions/runs/50140378767). This qualifies the documentation change only.

| Responsibility | Existing owner | Explicit non-responsibility |
|---|---|---|
| Normative product semantics | Existing OH-Goon domain/runtime owners and their contracts | No proof-model-driven runtime policy |
| Repository facts, impact, flat verification membership | Hashmarks public integration | No grading, scheduling or proof-result authority |
| Execution and candidate-bound evidence admission | Existing OH-Goon execution and verification owners | No new proof scheduler or second receipt store |
| Abstract mathematical specification | Development-only reviewed Lean/TLA+ pilot | No native SQLite/OS replacement or runtime import |
| Native conformance | Existing backend owner tests, native pytest and actual host probes | No self-certification by abstract model |
| Independent comparative evaluation | EvalShot where comparative scoring is actually needed | No mandatory runtime dependency or duplicate native test runner |
| Portable review methodology | agentsCookbook | No OH-Goon-specific product policy |
| Historical evidence | This handoff and source archive | No executable verification membership |

Before opening implementation PRs, inspect the current owner and overlapping work, identify the normative requirement and existing native test, then choose the smallest missing evidence. First pilot: exclusive custody at the existing SQLite lease owner. Extend its existing test module only for a demonstrated missing native case. Independently authored abstract models may predict outcomes but must not be imported by production or determine native permission. Lean/TLA+ project placement and toolchain admission require a separate reviewed decision under the existing repository ownership rules; do not assume arbitrary executable files under docs are admissible.

Dependency direction: normative requirement -> independently reviewed model and native test expectations; native implementation -> observed trace; comparison -> existing verification evidence admission. No feedback edge grants runtime authority to model, grader or repository evidence. No proof tool installation, CI gate change, new repository or new runtime dependency is authorized by this handoff alone. Archive PASS does not imply formal or native security PASS.


## FORMAL001 — observation-cut fidelity review

The pinned claim implementation observes process identity before the transaction and again after the admitted-Journal callback, immediately before CAS. Preserve these as distinct observations in the abstract model. Do not equate an initial positive observation with a permanent process guarantee.

| Proposed control | Required native observation |
|---|---|
| Initial valid claimant, PID changes during admitted callback | Claim rejected; no custody transition |
| Initial valid claimant, birth identity changes during callback | Claim rejected; no custody transition |
| Initial valid claimant, liveness becomes false or unknown | Claim rejected; no custody transition |
| Callback rejects admission | Transaction fails; no successful custody transition |
| All observations stable and admission valid | Worker custody accepted; original token retained |
| Original submission owner attempts settlement after claim | Rejected by exact custody check |

These are proposed conformance controls, not confirmed coverage gaps. Inspect existing coordinator, lease and recovery tests before adding cases. Use the existing fake observation environment with real SQLite for deterministic observation changes, and distinguish that evidence from real OS process qualification. Compare durable custody and relevant transaction state after rejection, not merely exception text. The model assumes atomic CAS and does not prove that a process remains alive after the last observation. A callback is not a new execution authority; use the existing coordinator for Journal semantics and the lease owner for custody semantics.

The prior separation candidate a82fa8d98b8b393e6843ae2f069649f748a497f5 passed its observed workflow. This refinement is documentation only; no native test or Lean proof was executed for these controls.
