/- The Step pilot treats each frozen object as an opaque identity, not a path.
   The resolved plan and runtime contract supply the ceiling and support set.
   Admission, time bounds and revocation are trusted lifecycle inputs.
   A request, including a forwarded one, supplies none of those facts. -/
namespace StepPermissions

inductive Role where | execute | recovery deriving DecidableEq
inductive Kind where | shell | tool | secret deriving DecidableEq

structure Actor where
  run : Nat
  occurrence : Nat
  role : Role
  deriving DecidableEq

structure Resource where
  run : Nat
  kind : Kind
  object : Nat
  deriving DecidableEq

structure Policy where
  run : Nat
  admitted : Actor → Bool
  frozen : Resource → Bool
  needed : Actor → Resource → Bool
  permitted : Actor → Resource → Bool
  fixedSupport : Resource → Bool
  opens : Actor → Nat
  expires : Actor → Nat
  revokedAt : Actor → Resource → Option Nat

/-- A finite derivation. Forwarding preserves the exact resource. A support
    request keeps the shell's recipient. Check the entire path at use time. -/
inductive Request where
  | direct (actor : Actor) (resource : Resource)
  | forward (source : Request) (recipient : Actor)
  | support (shell : Request) (resource : Resource)

def Request.actor : Request → Actor
  | .direct a _ | .forward _ a => a
  | .support q _ => q.actor

def Request.resource : Request → Resource
  | .direct _ r | .support _ r => r
  | .forward q _ => q.resource

def current (p : Policy) (now : Nat) (a : Actor) (r : Resource) : Bool :=
  decide (a.run = p.run ∧ r.run = p.run ∧ a.role = .execute ∧
          p.opens a ≤ now ∧ now < p.expires a) &&
  p.admitted a && p.frozen r &&
  match p.revokedAt a r with
  | none => true
  | some stop => decide (now < stop)

def explicitGrant (p : Policy) (a : Actor) (r : Resource) : Bool :=
  p.needed a r && p.permitted a r

def grants (p : Policy) (now : Nat) : Request → Bool
  | .direct a r => current p now a r && explicitGrant p a r
  | .forward q a =>
    grants p now q && explicitGrant p q.actor q.resource &&
    current p now a q.resource && explicitGrant p a q.resource
  | .support q r =>
    grants p now q && decide (q.resource.kind = .shell ∧ r.kind = .tool) &&
    p.fixedSupport r && current p now q.actor r

/-- Independent scope against which each accepted derivation is checked. -/
structure Live (p : Policy) (now : Nat) (a : Actor) (r : Resource) : Prop where
  actorRun : a.run = p.run
  resourceRun : r.run = p.run
  ordinary : a.role = .execute
  admitted : p.admitted a = true
  captured : p.frozen r = true
  started : p.opens a ≤ now
  unexpired : now < p.expires a
  unrevoked : ∀ stop, p.revokedAt a r = some stop → now < stop

def Binding (p : Policy) (a : Actor) (r : Resource) : Prop :=
  p.needed a r = true ∧ p.permitted a r = true

structure Authorized (p : Policy) (now : Nat) (a : Actor) (r : Resource) : Prop where
  live : Live p now a r
  scope : Binding p a r ∨
    (r.kind = .tool ∧ p.fixedSupport r = true ∧
      ∃ s, s.kind = .shell ∧ Live p now a s ∧ Binding p a s)

/-- Every forwarding edge needs a separately admitted sender and recipient.
    Shell support alone cannot confer forwarding rights. -/
def Route (p : Policy) (now : Nat) : Request → Prop
  | .direct a r => Binding p a r
  | .support q r => Authorized p now q.actor q.resource ∧ Route p now q ∧
      q.resource.kind = .shell ∧ r.kind = .tool ∧ p.fixedSupport r = true
  | .forward q a => Authorized p now q.actor q.resource ∧ Route p now q ∧
      Binding p q.actor q.resource ∧ Binding p a q.resource

structure Contract : Prop where
  bounded : ∀ p now q, grants p now q = true →
    Authorized p now q.actor q.resource ∧ Route p now q
  noInheritance : ∀ p now q, p.permitted q.actor q.resource = false →
    (q.resource.kind ≠ .tool ∨ p.fixedSupport q.resource = false) →
    grants p now q = false
  reachable : ∃ p now a b x y u v s f,
    a.occurrence ≠ b.occurrence ∧ x.kind = .tool ∧ y.kind = .tool ∧ x ≠ y ∧
    u.kind = .secret ∧ v.kind = .secret ∧ u ≠ v ∧
    grants p now (.direct a x) = true ∧ grants p now (.direct b y) = true ∧
    grants p now (.direct a u) = true ∧ grants p now (.direct b v) = true ∧
    p.permitted a y = false ∧ p.permitted b x = false ∧
    p.permitted a v = false ∧ p.permitted b u = false ∧
    p.fixedSupport x = false ∧ p.fixedSupport y = false ∧
    p.permitted a f = false ∧ grants p now (.support (.direct a s) f) = true ∧
    grants p now (.direct a y) = false ∧ grants p now (.direct b u) = false ∧
    grants p now (.forward (.direct a x) b) = false ∧
    grants p now (.forward (.direct b v) a) = false
  forwarding : ∃ p now a b c r, a ≠ b ∧ b ≠ c ∧ a ≠ c ∧
    grants p now (.forward (.forward (.direct a r) b) c) = true

end StepPermissions
