import StepObservations
import StepPermissionsProof

namespace StepObservations
open StepPermissions

private theorem both {a b : Bool} (h : (a && b) = true) : a = true ∧ b = true := by
  cases a
  · contradiction
  · exact ⟨rfl, h⟩

private theorem consent {p : Rules} {q : Request}
    (h : approved p q = true) : Consented p q := by
  induction q with
  | direct a r =>
    obtain ⟨source, named⟩ := both h
    exact ⟨of_decide_eq_true source, named⟩
  | forward q a ih =>
    obtain ⟨prior, edge⟩ := both h
    obtain ⟨path, named⟩ := both prior
    exact ⟨ih path, named, edge⟩
  | support => contradiction

private theorem sanctioned {p : Rules} {who : Actor} {e : Event}
    (h : (grants p.permissions e.tick e.request &&
      decide (e.request.resource.kind = .secret) && approved p e.request &&
      decide (e.request.actor = who)) = true) : Release p who e := by
  obtain ⟨accepted, addressed⟩ := both h
  obtain ⟨access, named⟩ := both accepted
  obtain ⟨permitted, input⟩ := both access
  obtain ⟨destination, prior⟩ := StepPermissions.verified.bounded _ _ _ permitted
  exact ⟨of_decide_eq_true addressed, of_decide_eq_true input, destination, prior, consent named⟩

private theorem delivered {p : Rules} {who : Actor} {s : Store} {e : Event} {d : Delivery}
    (h : (observe p who s e).payload = some d) :
    Release p who e ∧ d = ⟨who, e.request.resource, s e.request.resource⟩ := by
  unfold observe at h
  dsimp only at h
  split at h
  · next sent =>
    have allowed := sanctioned (p := p) (e := e) (who := who) sent
    cases h
    exact ⟨allowed, by rw [allowed.addressed]⟩
  · contradiction

private theorem hidden {p : Rules} {who : Actor} {r : Resource} {a b : Store} {e : Event}
    (same : SameExcept r a b) (denied : e.request.resource = r → ¬ Release p who e) :
    observe p who a e = observe p who b e := by
  unfold observe
  dsimp only
  split
  · next sent =>
    have allowed := sanctioned (p := p) (who := who) (e := e) sent
    rw [same _ (fun eq => denied eq allowed)]
  · rfl

private theorem active {p : Policy} {t earlier : Nat} {q : Request} (order : earlier ≤ t)
    (valid : Authorized p t q.actor q.resource) (route : Route p t q) : ¬ Stopped p earlier q := by
  induction q <;> intro stop <;> unfold Stopped at stop
  all_goals
    rcases stop with expired | ⟨cut, revoked, passed⟩ | prior
    · exact Nat.not_lt_of_ge (Nat.le_trans expired order) valid.live.unexpired
    · exact Nat.not_lt_of_ge (Nat.le_trans passed order) (valid.live.unrevoked cut revoked)
  · exact prior
  · next ih => exact ih route.1 route.2.1 prior
  · next ih => exact ih route.1 route.2.1 prior

private def actor (n : Nat) : Actor := ⟨1, n, .execute⟩
private def input : Resource := ⟨1, .secret, 1⟩
private def policy : Policy where
  run := 1
  admitted _ := true
  frozen _ := true
  needed _ _ := true
  permitted _ _ := true
  fixedSupport _ := false
  opens _ := 0
  expires _ := 8
  revokedAt a _ := if a = actor 1 then some 4 else none

private def rules : Rules where
  permissions := policy
  origin _ := actor 1
  recipient _ a := decide (a = actor 1 ∨ a = actor 2)
  transfer _ a b := decide (a = actor 1 ∧ b = actor 2)

private def initial : Store := fun _ => 0
private def changed : Store := fun r => if r = input then 1 else 0
private def send : Request := .forward (.direct (actor 1) input) (actor 2)
private def relay : Request := .forward send (actor 3)

-- Only the protected input changes. Receipt by actor 2 conveys no grant
-- to actor 3. Either a missing destination or a missing edge suffices.
private def named := { rules with recipient := fun _ _ => true }
private def connected := { rules with transfer := fun _ _ _ => true }
private def shared := { named with transfer := connected.transfer }
private def revokeMiddle (a : Actor) (_ : Resource) : Option Nat :=
  if a = actor 2 then some 3 else none

private def readBy (p : Rules) (t : Nat) (q : Request) : Option Delivery :=
  (observe p q.actor changed ⟨t, q⟩).payload

#guard trace rules (actor 3) initial [⟨1, send⟩, ⟨2, relay⟩] ==
       trace rules (actor 3) changed [⟨1, send⟩, ⟨2, relay⟩]
#guard readBy named 2 relay == none
#guard readBy connected 2 relay == none
#guard readBy shared 2 relay == some ⟨actor 3, input, 1⟩
#guard readBy { shared with transfer := fun _ a _ => decide (a = actor 2) } 2 relay == none
#guard readBy { shared with permissions := { policy with revokedAt := revokeMiddle } }
       3 relay == none
#guard readBy shared 4 relay == none
#guard readBy { shared with permissions := { policy with revokedAt := fun _ _ => none } }
       8 relay == none
#guard (trace rules (actor 2) changed [⟨1, send⟩, ⟨4, send⟩]).map View.payload ==
       [some ⟨actor 2, input, 1⟩, none]

theorem verified : Contract where
  confidential p who r a b events same denied := by
    induction events with
    | nil => rfl
    | cons e rest ih =>
      have first := hidden same (denied e (.head _))
      have tail := ih (fun x mem => denied x (.tail _ mem))
      exact (congrArg (fun v => v :: trace p who a rest) first).trans
        (congrArg (List.cons (observe p who b e)) tail)
  integrity _ _ _ _ _ := delivered
  stopped p who s e _ order stop := by
    cases h : (observe p who s e).payload with
    | none => rfl
    | some d =>
      have released := (delivered h).1
      exact False.elim (active order released.destination released.prior stop)
  history p who s before after := by
    induction before with
    | nil => rfl
    | cons e _ ih => exact congrArg (List.cons (observe p who s e)) ih
  progress := by
    refine ⟨rules, actor 2, actor 3, input, initial, changed, ⟨1, send⟩, ⟨2, relay⟩,
      by decide, by decide, ?_, ?_, by decide, by decide, by decide, by decide, by decide,
      by decide⟩
    · intro other different
      exact (ite_eq_right different).symm
    · intro e mem _ release
      cases mem with
      | head => exact absurd release.addressed (by decide)
      | tail _ later =>
        cases later with
        | head => exact absurd release.consent.2.1 (by decide)
        | tail _ nope => cases nope

end StepObservations
