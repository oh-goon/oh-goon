# Blind verification threat model

This is the M02 record for the workspace-safety-blind-verification campaign
(revision 1). It states, for each exposure path, what blindness guarantees,
how that guarantee is enforced today, and what remains unenforced. It is a
record, not a fix: M02 does not implement blind preparation (that is M06),
a new sandbox engine, or a history/object scan. Where a path is unenforced
today, this document says so instead of upgrading a name check, a prompt, or
a marker file into a guarantee.

The agent-authoring owner that enforces the capture-side controls described
here is `backend/src/oh_goon/services/agent_authoring_sources.py`; the
canonical excluded namespace is `docs/certification/answers`
(`GRADER_PRIVATE_SOURCE_ROOT` in `core/source_tree_policy.py`).

## What "blind" means

A blind verification (candidate or verifier) agent must derive its verdict
from public and evidence inputs only. It must not be able to read excluded,
grader-only material — the canonical `docs/certification/answers` tree and
any material a later phase excludes by the same mechanism — directly or
indirectly, through any path the agent can actually reach with the tools it
is given. A prompt instruction such as "do not read the answers" is not a
boundary. Blindness is an access property of the workspace, context, and
execution environment, not of the agent's intentions.

"Blindness" in this model is access isolation for the candidate process.
It is not confidentiality against a host operator who can read the
filesystem outside the candidate process, and it does not govern what a
model already knows from training. Those are out of scope.

## Adversary model

The adversary is the candidate/verifier agent itself, acting within the
workspace and tools it is given: it can list and read files, run `git`
(`show`, `log`, `cat-file`, `rev-list`, `fetch`), follow symlinks, inspect
its environment and configuration, resume or inherit prior sessions when
the harness allows it, and use the network and tools admitted to its
execution profile. The controls below are therefore evaluated against an
agent that actively tries to recover excluded material, not against an
agent that merely avoids the obvious path.

## Guarantee vocabulary

- **Enforced** — a fail-closed check in an existing owner rejects the
  exposure before the agent can use it.
- **Names-only** — only path names are inspected. Renamed, copied, or
  content-only copies of excluded material are not detected.
- **Conditional** — enforced only when a specific profile, backend, or
  caller selection is used; the default or unsandboxed path has no such
  enforcement.
- **Not enforced** — no current owner inspects or blocks this path.
  A fixture in
  `backend/tests/unit/services/test_blind_verification_git_history.py`
  proves the Git cases are currently reachable.
- **Caller/harness** — the only control is who exposes what to the agent
  and which session/network/tool selection is made. Oh-Goon records or
  requires evidence of it, but does not physically enforce it.

## Exposure paths

### 1. Working tree

- **Guarantee:** the working tree handed to a native agent contains no
  grader-only or live-dotenv path, and the frozen capture handed to a
  later Step contains no grader-only member.
- **Enforcement today:** `agent_authoring_sources._snapshot_authorized_tree`
  walks the tree fd-anchored with `O_NOFOLLOW`, stats entries without
  following symlinks, skips `.git` and transient paths, and omits
  grader-private paths from a public capture; for a native repository
  workspace it rejects them instead. `_require_blind_native_workspace` performs a separate
  fd-anchored, names-only, bounded walk of the whole native workspace
  (rejecting grader-private and live-dotenv names and any non-regular
  entry, failing closed over budget) when the captured evidence scope is
  a strict subdirectory of the workspace. Explicit selection of a
  grader-only path is refused before any byte is opened, and
  `FrozenSourceTree.verify()` rejects any grader-private member.
- **Limitations:** the blind-workspace walk runs only for a strict
  subdirectory evidence scope; a whole-workspace capture relies on the
  capture walk itself. The walk is names-only: excluded content copied
  under an innocuous name is invisible to it. Deleting a file from the
  working tree does not remove it from Git (see paths 2–4). A change
  made after the scan is not re-scanned by the scan.

### 2. Git HEAD

- **Guarantee (intended):** the checked-out `HEAD` tree contains no
  excluded material, so `git show HEAD:<path>` cannot recover it.
- **Enforcement today:** **Not enforced.** Neither the blind scan nor
  capture inspects `HEAD` as a Git object; both skip `.git` entirely.
  A working-tree deletion that leaves `HEAD` intact passes the blind
  scan while `git show HEAD:docs/certification/answers/...` still
  returns the excluded content (fixture-proven).
- **Limitations:** this is the central M02 gap. Any plain clone whose
  answers were only deleted from the working tree is not blind.
  M06 must produce a target whose `HEAD` (and history, see below) is
  sanitized, or fail closed; M02 only records the gap.

### 3. Git history

- **Guarantee (intended):** no commit reachable from the workspace —
  ancestors, merge bases, or any other ref — contains excluded material,
  so `git log -p`, `git show <commit>:<path>`, and pickaxe searches
  cannot recover it.
- **Enforcement today:** **Not enforced.** History is inside `.git`,
  which the blind scan and capture skip. Committing a deletion leaves
  every parent commit retrievable; the fixture proves
  `HEAD~1`, `git log -p --all`, and `git log --all -S <marker>` still
  expose the answer after a committed deletion.
- **Limitations:** history rewriting, reflog expiry, and object pruning
  are preparation operations, not checks. They do not exist in the
  blind-capture owner and must not be inferred from a clean `HEAD`.

### 4. Git objects and refs

- **Guarantee (intended):** no excluded blob, tree, or commit is present
  in the object store under any ref, reflog entry, stash, or as a
  dangling object, so `git cat-file`, `git rev-list --objects --all`,
  and `git fsck` cannot recover it.
- **Enforcement today:** **Not enforced.** No owner enumerates
  `.git/objects`, `packed-refs`, reflogs, or the index for excluded
  content. `_require_standard_git_layout` (process-isolation owner)
  checks only the *shape* of the Git layout — repository-local `.git`
  directory, no `commondir`, a regular non-symlink `.git` file only for
  the `native_namespace_scope` candidate shape — never its contents.
- **Limitations:** deleting a file, or even `git gc`, is not proof of
  removal while any ref or reflog still reaches the object. The fixture
  proves a tagged/branched pre-deletion commit keeps the answer blob
  reachable via `rev-list --all --objects` and `cat-file` after the
  deletion is committed to the main branch. M04 decided (proven
  deferral, recorded at the process-isolation owner) that linked
  worktrees stay rejected: native Git discovery proves genuine
  registered worktrees, but only mounting the shared commondir makes
  Git run, and that mount would expose the shared objects, refs and
  config described here — so the shared commondir is never mounted.

### 5. Original repository

- **Guarantee (intended):** the agent can reach only the prepared blind
  target, never the original checkout (or a parent/sibling of the
  workspace) that still contains the excluded material.
- **Enforcement today:** **Conditional / caller.** The certification
  `prepare` owner (`repository_understanding_material.prepare_exam`)
  copies the tree to a destination that must be outside the source
  checkout, excluding `docs/certification/answers` and transient
  paths including `.git`, then fails closed if the answer path leaked
  into the copy; the caller must expose only that destination.
  Capture binds the evidence scope inside the explicit native workspace
  (`expected_directory` containment) and confines native workspaces to
  the resolved profile's `workspace_roots`
  (`require_native_workspace_scope`). A Bubblewrap profile mounts only
  the admitted workspace and explicit read-only runtime roots.
- **Limitations:** an unsandboxed native profile runs on the host and
  can read `../` freely; the blind scan walks only the workspace root,
  not its parents or siblings, and nothing prevents a workspace nested
  inside the original repository. Exposing only the prepared target is
  a caller obligation, and general blind preparation with candidate
  binding is M06, not M02.

### 6. Symlinks

- **Guarantee:** a symlink in the workspace must not redirect capture
  or agent reads to excluded material outside the workspace.
- **Enforcement today:** capture opens directories and files with
  `O_NOFOLLOW`, stats without following symlinks, and rejects
  non-regular entries outright; the blind scan does the same and
  rejects any entry that is neither a regular file nor a directory.
  `_require_standard_git_layout` rejects a symlinked `.git`.
  `prepare_exam` first validates the source for non-transient symlinks
  (via the exam manifest check) and copies with `symlinks=False`.
- **Limitations:** the checks are scoped to the capture/scan/prepare
  moment; a symlink created by the agent during execution is not
  re-checked by the scan, and `.git` internals are skipped rather than
  inspected (see path 4). The exam-preparation symlink validation is
  specific to that owner, not a general workspace rule.

### 7. Inherited agent context

- **Guarantee:** the prompt, Skill, and captured context given to a
  blind agent contain only public/evidence material — no grader-only
  bytes, no prior SECRET context.
- **Enforcement today:** `capture_agent_sources` returns a frozen,
  digest-verified capture whose trees exclude grader-private members
  (`FrozenSourceTree.verify()`), with preview authority
  `READ_ONLY_PREWORK_NOT_ADMITTED` and no capability authority. Blind
  review/verification phases in the repair loop do not receive the
  previous verifier's retained failure bytes; only repair and
  regression phases may consume regression feedback. Hashmarks
  repository evidence is a separate plane from grader-only SECRET
  truth, which stays grader-only.
- **Limitations:** context assembled by a caller, a Skill, or a
  harness outside these owners is not content-scanned for excluded
  answers. A frozen capture proves what *this* capture contains; it
  does not prove the whole prompt the agent eventually receives.

### 8. Previous sessions

- **Guarantee (intended):** a blind verification starts from a fresh
  session with no prior conversation, prior candidate answers, or
  grader context carried over.
- **Enforcement today:** **Caller/harness.** The prepared-exam marker
  records `fresh_session: REQUIRED` and denies prior conversation
  history and prior candidate answers, and benchmark-integrity
  comparison yields `NOT_COMPARABLE` without harness evidence that
  those denials held; candidate self-attestation is never authority.
  Session continuation is otherwise an explicit selection: Pi
  continuation requires `session: {mode: continue, prior_run_id: ...}`
  and a pinned session directory, and a headless typed review requires
  a fresh session.
- **Limitations:** nothing in the blind-capture owner forbids
  selecting a continued session for a blind run. A continued session
  can carry answers the agent saw earlier, and the blind scan does not
  inspect session files, which live outside the workspace. Freshness
  for blind verification is therefore a harness/control-plane
  obligation that must be evidenced, not a capture guarantee.

### 9. Environment and configuration

- **Guarantee:** environment variables and configuration visible to
  the agent must not smuggle excluded material or credentials, and
  private native configuration must stay outside captured source.
- **Enforcement today:** capture rejects live dotenv paths and native
  project configuration (`.codex`, `.opencode`, `opencode.json*`),
  separates provider key files from source/tool roots, and separates
  declared private native roots from source selections. Plan
  environments cannot replace runtime-owned or control-plane names;
  Git execution-control environment values are stripped from Git
  steps; native runtime read-only mounts refuse a Codex/OpenCode
  configuration directory in the native definition.
- **Limitations:** these are name- and scope-based checks, not content
  scans. An explicitly imported host environment binding can carry
  arbitrary text, and the unsandboxed native path passes its supplied
  environment through. Configuration outside the workspace (host
  `HOME`, XDG directories) is separated only for the selected native
  homes and provider key file, not exhaustively.

### 10. Network and tools

- **Guarantee (intended):** the agent cannot fetch excluded material
  from the original remote, a grader service, or prior artifacts, and
  cannot use a tool to bypass the workspace boundary.
- **Enforcement today:** **Conditional.** A Bubblewrap profile denies
  egress by default (`egress_mode: none`) unless an admitted
  `host_network`/egress allowlist applies, and the native runner
  refuses `host_network` without a supported admitted transport.
  The prepared-exam marker records network access as `DENIED` for
  benchmark comparison. The provider model itself is an external tool:
  only the prompt/context boundary (path 7) applies to it.
- **Limitations:** an unsandboxed native profile has host networking
  and host filesystem access. Git is itself a tool that exposes paths
  2–4, so admitting `git` in a plain clone admits the history leak
  even when the network is denied. There is no blind-specific network
  or tool allowlist in the capture owner; denial comes from the
  isolation profile, when one is selected.

## Fail-closed summary

Fail-closed today: explicit grader-only source selection, grader-only
or live-dotenv names in a native workspace (scoped-evidence path),
non-regular workspace entries, blind-scan and capture budget overruns,
capture identity/digest mismatch, and a leaked answer path in a
prepared exam copy.

Not fail-closed today: Git `HEAD`, Git history, Git objects/refs,
parent/sibling access in an unsandboxed profile, continued sessions,
and any network/tool selection that admits the original remote. A
passing blind scan must therefore never be reported as proof that a
plain clone is blind. The M02 fixture tests pin this distinction:
they assert the scan passes while `git show`, `git log`, and
`git cat-file` still recover the excluded material, and they must be
replaced by M06 negative proof (a prepared target that fails closed
on every path above) when preparation lands.

## M06 preparation

`backend/src/oh_goon/services/blind_snapshot_preparation.py` owns
sanitized blind snapshot preparation. `prepare_blind_snapshot` takes a
verified `FrozenAgentSourceCapture` and materializes only its captured
repository members — byte-for-byte, as regular files, into a fresh
staging directory that is re-verified and renamed into place. It never
re-opens the source checkout and never creates `.git` metadata,
symlinks, live dotenv state, transient material, or grader-private
paths. A manifest (`.oh-goon-blind-snapshot.json`) inside the prepared
target binds a snapshot digest to the candidate identity (the captured
repository `content_identity`) and to the full capture identity.
`verify_blind_snapshot` re-proves a prepared target from disk: exact
member set, per-member digests, digest binding, and no planted files,
symlinks, or Git metadata. Preparation fails closed — publishing no
destination — when the candidate or capture identity cannot be bound,
the destination already exists, or the destination is nested inside a
Git checkout or the grader-private namespace. Adversarial proof lives
in `backend/tests/unit/services/test_blind_snapshot_preparation.py`;
the M02 fixtures above remain characterization proof that the
names-only workspace scan alone does not blind a plain clone.
Preparation is materialization, not a sandbox or admission: the caller
must still expose only the prepared target.

## Relationship to later phases

- M04 (native Git worktree compatibility) decided linked worktrees'
  shared Git metadata may not be admitted: native Git discovery proves
  genuine registered worktrees, but no metadata-scoped mount can run
  Git without mounting the shared commondir, so the
  standard-layout restriction remains the control (not a blindness
  proof) and forged/unregistered metadata is rejected by native
  discovery at the process-isolation owner.
- M06 (enforceable blind verification preparation) is the phase that
  must close paths 2–5 and bind the prepared target to the candidate.
  This document records the requirement; it does not implement it.
- M11 requalifies Phase O in a genuinely blind environment using the
  preparation M06 provides.
