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
