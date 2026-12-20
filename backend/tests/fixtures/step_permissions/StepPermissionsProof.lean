import StepPermissions

namespace StepPermissions

-- Eliminate a successful Boolean check directly to keep the proof axiom-free.
private theorem both {a b : Bool} (h : (a && b) = true) : a = true ∧ b = true := by
  cases a
  · contradiction
  · exact ⟨rfl, h⟩

private theorem currentLive {p : Policy} {now : Nat} {a : Actor} {r : Resource}
    (ok : current p now a r = true) : Live p now a r := by
  obtain ⟨prior, active⟩ := both ok
  obtain ⟨prior, captured⟩ := both prior
  obtain ⟨valid, admitted⟩ := both prior
  obtain ⟨actorRun, resourceRun, ordinary, started, unexpired⟩ := of_decide_eq_true valid
  refine ⟨actorRun, resourceRun, ordinary, admitted, captured, started, unexpired, ?_⟩
  intro stop revoked
  rw [revoked] at active
  exact of_decide_eq_true active

private theorem authorized {p : Policy} {now : Nat} {q : Request}
    (ok : grants p now q = true) :
    Authorized p now q.actor q.resource ∧ Route p now q := by
  induction q with
  | direct a r =>
    obtain ⟨live, bound⟩ := both ok
    exact ⟨⟨currentLive live, .inl (both bound)⟩, both bound⟩
  | forward q a ih =>
    obtain ⟨prev, received⟩ := both ok
    obtain ⟨prev, live⟩ := both prev
    obtain ⟨valid, sent⟩ := both prev
    obtain ⟨source, earlier⟩ := ih valid
    exact ⟨⟨currentLive live, .inl (both received)⟩,
      source, earlier, both sent, both received⟩
  | support q r ih =>
    obtain ⟨prev, live⟩ := both ok
    obtain ⟨prev, fixed⟩ := both prev
    obtain ⟨valid, kinds⟩ := both prev
    obtain ⟨shell, tool⟩ := of_decide_eq_true kinds
    obtain ⟨source, earlier⟩ := ih valid
    have bound : Binding p q.actor q.resource := by
      cases source.scope with
      | inl direct => exact direct
      | inr support => exact absurd (shell.symm.trans support.1) (by decide)
    exact ⟨⟨currentLive live, .inr ⟨tool, fixed, q.resource, shell, source.live, bound⟩⟩,
      source, earlier, shell, tool, fixed⟩

private def actor (n : Nat) : Actor := ⟨1, n, .execute⟩
private def tool (n : Nat) : Resource := ⟨1, .tool, n⟩
private def secret (n : Nat) : Resource := ⟨1, .secret, n⟩
private def shell : Resource := ⟨1, .shell, 1⟩

-- Everyone requests all items, including siblings' items. Only the original
-- recipient has each private binding. Tool 4 is explicitly shared.
private def examplePlan : Policy where
  run := 1
  admitted a := decide (1 ≤ a.occurrence ∧ a.occurrence ≤ 3)
  frozen r := decide (1 ≤ r.object ∧ r.object ≤ 4)
  needed _ _ := true
  permitted a r := decide (a.occurrence = r.object ∨ r = tool 4)
  fixedSupport r := decide (r = tool 3)
  opens _ := 1
  expires _ := 5
  revokedAt _ _ := some 4

-- Isolate concrete refusals, even if a changed rule also breaks a proof term.
#guard grants examplePlan 1 (.direct (actor 1) (tool 1))
#guard !grants examplePlan 2 (.direct (actor 1) (tool 2))
#guard !grants examplePlan 2 (.forward (.direct (actor 1) (secret 1)) (actor 2))
#guard !grants examplePlan 2 (.support (.direct (actor 1) shell) (tool 2))
#guard !grants examplePlan 2 (.direct (actor 1) { tool 1 with run := 2 })
#guard !grants examplePlan 2 (.direct { actor 1 with role := .recovery } (tool 1))
#guard !grants examplePlan 4 (.direct (actor 1) (tool 1))
#guard !grants { examplePlan with revokedAt := fun _ _ => none } 5 (.direct (actor 1) (tool 1))

theorem verified : Contract where
  bounded _ _ _ ok := authorized ok
  noInheritance p now q absent ordinary := by
    cases decision : grants p now q with
    | false => rfl
    | true =>
      cases (authorized decision).1.scope with
      | inl binding => exact absurd (absent.symm.trans binding.2) (by decide)
      | inr support =>
        cases ordinary with
        | inl nonTool => exact absurd support.1 nonTool
        | inr excluded => exact absurd (excluded.symm.trans support.2.1) (by decide)
  reachable := by
    refine ⟨examplePlan, 2, actor 1, actor 2, tool 1, tool 2, secret 1, secret 2,
      shell, tool 3, ?_⟩
    decide
  forwarding := by
    refine ⟨examplePlan, 2, actor 1, actor 2, actor 3, tool 4, ?_⟩
    decide

end StepPermissions
