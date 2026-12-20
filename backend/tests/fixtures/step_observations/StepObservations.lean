import StepPermissions

/- One protected input at a time. The Run, identities, public clock, schedule
   and policy are fixed independently of the payloads. Actors and resource
   labels are opaque, authenticated identifiers. -/
namespace StepObservations
open StepPermissions

abbrev Store := Resource → Nat

structure Rules where
  permissions : Policy
  origin : Resource → Actor
  recipient : Resource → Actor → Bool
  transfer : Resource → Actor → Actor → Bool

structure Event where
  tick : Nat
  request : Request

structure Delivery where
  recipient : Actor
  resource : Resource
  value : Nat
  deriving DecidableEq

structure View where
  tick : Nat
  recipient : Actor
  resource : Resource
  accepted : Bool
  payload : Option Delivery
  deriving DecidableEq

/-- Recheck the whole path for each new disclosure. The original source
    names recipients and permits transfer edges separately from use. -/
def approved (p : Rules) : Request → Bool
  | .direct a r => decide (p.origin r = a) && p.recipient r a
  | .forward q a => approved p q && p.recipient q.resource a &&
      p.transfer q.resource q.actor a
  | .support _ _ => false

def observe (p : Rules) (who : Actor) (s : Store) (e : Event) : View :=
  let q := e.request
  let accepted := grants p.permissions e.tick q &&
    decide (q.resource.kind = .secret) && approved p q
  let payload := if accepted && decide (q.actor = who) then
      some ⟨q.actor, q.resource, s q.resource⟩
    else none
  ⟨e.tick, q.actor, q.resource, accepted, payload⟩

def trace (p : Rules) (who : Actor) (s : Store) (events : List Event) : List View :=
  events.map (observe p who s)

/-- Specification independent of the executable release decision. -/
def Consented (p : Rules) : Request → Prop
  | .direct a r => p.origin r = a ∧ p.recipient r a = true
  | .forward q a => Consented p q ∧ p.recipient q.resource a = true ∧
      p.transfer q.resource q.actor a = true
  | .support _ _ => False

structure Release (p : Rules) (who : Actor) (e : Event) : Prop where
  addressed : e.request.actor = who
  input : e.request.resource.kind = .secret
  destination : Authorized p.permissions e.tick e.request.actor e.request.resource
  prior : Route p.permissions e.tick e.request
  consent : Consented p e.request

def SameExcept (r : Resource) (a b : Store) : Prop :=
  ∀ other, other ≠ r → a other = b other

def Withheld (p : Rules) (who : Actor) (r : Resource) (events : List Event) : Prop :=
  ∀ e, e ∈ events → e.request.resource = r → ¬ Release p who e

/-- An expired or revoked participant invalidates a new transfer, even if
    every downstream Step still has a live permission. -/
def Stopped (p : Policy) (t : Nat) (q : Request) : Prop :=
  p.expires q.actor ≤ t ∨
  (∃ cut, p.revokedAt q.actor q.resource = some cut ∧ cut ≤ t) ∨
  match q with
  | .direct _ _ => False
  | .forward prior _ | .support prior _ => Stopped p t prior

structure Contract : Prop where
  confidential : ∀ p who r a b events, SameExcept r a b → Withheld p who r events →
    trace p who a events = trace p who b events
  integrity : ∀ p who s e d, (observe p who s e).payload = some d →
    Release p who e ∧ d = ⟨who, e.request.resource, s e.request.resource⟩
  stopped : ∀ p who s e t, t ≤ e.tick → Stopped p.permissions t e.request →
    (observe p who s e).payload = none
  history : ∀ p who s before after, trace p who s (before ++ after) =
    trace p who s before ++ trace p who s after
  progress : ∃ p recipient sibling r a b e f, recipient ≠ sibling ∧ a r ≠ b r ∧
    SameExcept r a b ∧ Withheld p sibling r [e, f] ∧
    (observe p recipient a e).payload = some ⟨recipient, r, a r⟩ ∧
    (observe p recipient b e).payload = some ⟨recipient, r, b r⟩ ∧
    f.request.actor = sibling ∧ f.request.resource = r ∧
    grants p.permissions f.tick f.request = true ∧
    (observe p sibling a f).accepted = false

end StepObservations
