/- FORMAL001. One well-formed Fleet lease at a time, in SQLite writer order.
   Natural numbers stand for opaque identities. A missing row is rejected
   before this model starts. No clock, process lookup or signature verifier. -/
namespace WorkerCustody

inductive Phase where
  | admitted | worker | recovery | reserved
  deriving DecidableEq

structure Owner where
  session : Nat
  pid : Nat
  birth : Option Nat
  deriving DecidableEq

structure Lease where
  run : Nat
  token : Nat
  reservation : Option Nat
  phase : Phase
  owner : Owner
  envelope : Option Nat
  deriving DecidableEq

/-- Only observations of a live process with known birth produce a value. -/
abbrev LiveProcess := Nat × Nat

def observesLive (owner : Owner) (observed : Option LiveProcess) : Bool :=
  match observed with
  | some (pid, birth) => decide (pid > 0 ∧ pid = owner.pid ∧ owner.birth = some birth)
  | none => false

/-- The native verifier binds the worker envelope to this admission and process. -/
structure Scope where
  run : Nat
  reservation : Nat
  process : LiveProcess
  envelope : Nat
  verified : Bool

/-- The writer supplies cancellation and the queued Journal entry. The caller
    cannot choose those facts. The two process samples straddle admission. -/
structure Attempt where
  ticket : Lease
  recoveryOnly : Bool
  worker : Owner
  initial : Option LiveProcess
  cancelled : Bool
  queued : Option (Nat × Option Nat)
  scope : Option Scope
  final : Option LiveProcess

def scopeMatches (s : Lease) (a : Attempt) : Bool :=
  match s.reservation, a.scope with
  | none, none => true
  | some slot, some w =>
      decide (w.verified = true ∧ w.run = s.run ∧ w.reservation = slot ∧
              some w.process = a.initial)
  | some _, none => false
  | none, some _ => false

/-- Initial observation, exact predecessor and Journal checks, then a second
    observation immediately before the atomic update. Failure commits nothing. -/
def claim (s : Lease) (a : Attempt) : Option Lease :=
  if a.ticket = s ∧ s.phase = .admitted ∧ a.recoveryOnly = false ∧
     s.owner.birth ≠ none ∧ a.worker.pid ≠ s.owner.pid ∧
     a.worker.session ≠ s.owner.session ∧ observesLive a.worker a.initial = true ∧
     a.cancelled = false ∧ scopeMatches s a = true ∧
     a.queued = some (s.run, s.reservation) ∧ a.final = a.initial then
    some { s with phase := .worker, owner := a.worker, envelope := a.scope.map Scope.envelope }
  else none

/-- Count committed claims. A refused attempt leaves the previous row intact. -/
def wins (s : Lease) : List Attempt → Nat
  | [] => 0
  | a :: rest => match claim s a with
    | none => wins s rest
    | some next => wins next rest + 1

/-- Necessary ownership check at use, assuming fresh live process evidence.
    Only .worker permits execution. The original controller can only settle
    a failed submission while its exact .admitted lease is current. -/
def owns (s ticket : Lease) (caller : Owner) (required : Phase) : Prop :=
  ticket = s ∧ s.phase = required ∧ caller = s.owner

inductive Liveness where
  | alive | dead | unknown
  deriving DecidableEq

/-- A signed restart on the original database. The Journal owns the epoch
    and token fence. Native intent, issuer and reconciliation checks are inputs. -/
structure Restart where
  run : Nat
  predecessor : Nat
  expectedEpoch : Nat
  journalToken : Nat
  journalEpoch : Nat
  cancelled : Bool
  previous : Liveness
  replacement : Owner
  observed : Option LiveProcess
  transferChecksPassed : Bool

def recover (s : Lease) (r : Restart) (fresh : Nat) : Option (Lease × Nat) :=
  if r.run = s.run ∧ r.predecessor = s.token ∧ r.journalToken = r.predecessor ∧
     r.expectedEpoch > 0 ∧ r.journalEpoch = r.expectedEpoch ∧
     r.cancelled = false ∧ r.previous = .dead ∧ s.owner.birth ≠ none ∧
     r.replacement.session ≠ s.owner.session ∧ observesLive r.replacement r.observed = true ∧
     r.transferChecksPassed = true then
    some ({ s with phase := .recovery, owner := r.replacement, token := fresh },
          r.journalEpoch + 1)
  else none

def liveOwner (o : Owner) (sample : Option LiveProcess) : Prop :=
  o.pid > 0 ∧ ∃ birth, o.birth = some birth ∧ sample = some (o.pid, birth)

/-- A concurrent claim needs a verified witness for this exact admission
    and process. A serial claim cannot acquire a worker envelope. -/
def authorizedScope (s : Lease) (a : Attempt) : Prop :=
  (s.reservation = none ∧ a.scope = none) ∨
    ∃ w, a.scope = some w ∧ s.reservation = some w.reservation ∧
      w.verified = true ∧ w.run = s.run ∧ a.initial = some w.process

/-- The proof must discharge the entire roster, including positive progress.
    Token freshness on recovery is a premise about the native issuer. -/
structure Contract : Prop where
  reachable : ∀ concurrent, ∃ s a t, claim s a = some t ∧
    s.reservation.isSome = concurrent ∧ owns t t a.worker .worker
  exclusive : ∀ s attempts, wins s attempts ≤ 1
  progress : ∀ s attempts, (∃ a ∈ attempts, (claim s a).isSome = true) →
    wins s attempts = 1
  admitted : ∀ s a t, claim s a = some t →
    a.ticket = s ∧ s.phase = .admitted ∧ a.recoveryOnly = false ∧
    s.owner.birth ≠ none ∧ a.cancelled = false ∧ a.queued = some (s.run, s.reservation) ∧
    authorizedScope s a ∧ liveOwner a.worker a.initial ∧ a.final = a.initial
  transfer : ∀ s a t, claim s a = some t →
    t.run = s.run ∧ t.token = s.token ∧ t.reservation = s.reservation ∧
    t.envelope = a.scope.map Scope.envelope ∧ t.owner = a.worker ∧
    t.owner.pid ≠ s.owner.pid ∧ t.owner.session ≠ s.owner.session ∧
    owns t t a.worker .worker
  revoked : ∀ s a t, claim s a = some t →
    claim t a = none ∧ ¬ owns t s s.owner .admitted ∧
    (∀ ticket caller, ticket ≠ t → ¬ owns t ticket caller .worker) ∧
    ∀ ticket, ¬ owns t ticket s.owner .worker
  recoverable : ∃ s a t r fresh u epoch, claim s a = some t ∧
    fresh ≠ t.token ∧ recover t r fresh = some (u, epoch)
  recovery : ∀ s r fresh t epoch, fresh ≠ s.token → recover s r fresh = some (t, epoch) →
    r.run = s.run ∧ r.cancelled = false ∧ r.previous = .dead ∧ s.owner.birth ≠ none ∧
    r.replacement.session ≠ s.owner.session ∧ liveOwner r.replacement r.observed ∧
    r.transferChecksPassed = true ∧ r.predecessor = s.token ∧ r.journalToken = s.token ∧
    r.expectedEpoch > 0 ∧ r.expectedEpoch = r.journalEpoch ∧ epoch = r.expectedEpoch + 1 ∧
    t.run = s.run ∧ t.token = fresh ∧ t.token ≠ s.token ∧
    owns t t r.replacement .recovery ∧
    (∀ ticket caller, ¬ owns t ticket caller .worker) ∧
    (∀ ticket caller, ¬ owns t ticket caller .admitted) ∧
    (∀ a, claim t a = none)

end WorkerCustody
