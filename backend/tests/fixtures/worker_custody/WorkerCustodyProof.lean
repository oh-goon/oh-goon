import WorkerCustody

namespace WorkerCustody

private theorem closed {s : Lease} (phase : s.phase ≠ .admitted) (a : Attempt) :
    claim s a = none := by
  unfold claim
  split
  · next h => exact (phase h.2.1).elim
  · rfl

private theorem noWins {s : Lease} (phase : s.phase ≠ .admitted) (xs : List Attempt) :
    wins s xs = 0 := by
  induction xs with
  | nil => rfl
  | cons a rest ih =>
    rw [wins, closed phase]
    exact ih

/-- Failed attempts leave the next claimant a chance. After the first commit
    no further attempt, even one presenting a different ticket, can win. -/
theorem singleUse (s : Lease) (xs : List Attempt) : wins s xs ≤ 1 := by
  induction xs with
  | nil => exact Nat.zero_le _
  | cons a rest ih =>
    rw [wins]
    cases result : claim s a with
    | none => exact ih
    | some t =>
      have phase : t.phase = .worker := by
        unfold claim at result
        split at result
        · cases result
          rfl
        · contradiction
      have stop : t.phase ≠ .admitted := by rw [phase]; decide
      change wins t rest + 1 ≤ 1
      rw [noWins stop]
      exact Nat.le_refl _

/-- Conditional progress in writer order. If at least one attempt can claim
    the original row, failures before the first eligible attempt cannot
    prevent exactly one win. This says nothing about scheduler fairness. -/
theorem oneWinner (s : Lease) (xs : List Attempt)
    (eligible : ∃ a ∈ xs, (claim s a).isSome = true) : wins s xs = 1 := by
  induction xs with
  | nil =>
    obtain ⟨_, member, _⟩ := eligible
    cases member
  | cons a rest ih =>
    refine Nat.le_antisymm (singleUse s (a :: rest)) ?_
    rw [wins]
    cases result : claim s a with
    | some t => exact Nat.succ_le_succ (Nat.zero_le _)
    | none =>
      obtain ⟨b, member, valid⟩ := eligible
      cases member with
      | head => rw [result] at valid; contradiction
      | tail _ later => exact Nat.le_of_eq (ih ⟨b, later, valid⟩).symm

private theorem liveEvidence {o : Owner} {sample : Option LiveProcess}
    (ok : observesLive o sample = true) : liveOwner o sample := by
  unfold observesLive at ok
  split at ok
  · next pid birth =>
    obtain ⟨positive, same, known⟩ := of_decide_eq_true ok
    cases same
    exact ⟨positive, birth, known, rfl⟩
  · contradiction

private theorem scopeEvidence {s : Lease} {a : Attempt} (ok : scopeMatches s a = true) :
    authorizedScope s a := by
  unfold scopeMatches at ok
  split at ok
  · next serial absent => exact .inl ⟨serial, absent⟩
  · next slot w admitted present =>
    obtain ⟨verified, run, bound, process⟩ := of_decide_eq_true ok
    exact .inr ⟨w, present, admitted.trans (congrArg some bound.symm), verified, run, process.symm⟩
  · contradiction
  · contradiction

private def original : Lease := ⟨7, 42, none, .admitted, ⟨1, 10, some 11⟩, none⟩
private def worker : Owner := ⟨2, 20, some 21⟩
private def live : Option LiveProcess := some (20, 21)
private def attempt : Attempt :=
  ⟨original, false, worker, live, false, some (7, none), none, live⟩
private def claimed := { original with phase := .worker, owner := worker }
private def concurrent := { original with reservation := some 3 }
private def withScope :=
  { attempt with ticket := concurrent, queued := some (7, some 3),
                 scope := some ⟨7, 3, (20, 21), 4, true⟩ }
private def replacement : Owner := ⟨3, 30, some 31⟩
private def restart : Restart :=
  ⟨7, 42, 1, 42, 1, false, .dead, replacement, some (30, 31), true⟩

theorem verified : Contract where
  reachable := by
    intro hasReservation
    cases hasReservation
    · exact ⟨original, attempt, claimed, by decide, rfl, rfl, rfl, rfl⟩
    · exact ⟨concurrent, withScope, { claimed with reservation := some 3, envelope := some 4 },
        by decide, rfl, rfl, rfl, rfl⟩
  exclusive := singleUse
  progress := oneWinner
  admitted := by
    intro s a t result
    unfold claim at result
    split at result
    · next h =>
      obtain ⟨exactTicket, phase, ordinary, known, _, _, liveBefore, active, scope, queued, same⟩ := h
      exact ⟨exactTicket, phase, ordinary, known, active, queued, scopeEvidence scope,
        liveEvidence liveBefore, same⟩
    · contradiction
  transfer := by
    intro s a t result
    unfold claim at result
    split at result
    · next h =>
      cases result
      obtain ⟨_, _, _, _, pid, session, _⟩ := h
      exact ⟨rfl, rfl, rfl, rfl, rfl, pid, session, rfl, rfl, rfl⟩
    · contradiction
  revoked := by
    intro s a t result
    unfold claim at result
    split at result
    · next h =>
      cases result
      obtain ⟨_, _, _, _, pid, _⟩ := h
      refine ⟨closed (by intro eq; cases eq) a, ?_, ?_, ?_⟩
      · intro permission
        cases permission.2.1
      · intro ticket caller stale permission
        exact stale permission.1
      · intro ticket permission
        exact pid (congrArg Owner.pid permission.2.2.symm)
    · contradiction
  recoverable := by
    exact ⟨original, attempt, claimed, restart, 43,
      { claimed with phase := .recovery, owner := replacement, token := 43 },
      2, by decide, by decide, by decide⟩
  recovery := by
    intro s r fresh t epoch distinct result
    unfold recover at result
    split at result
    · next h =>
      cases result
      obtain ⟨run, token, journal, epoch, fence, active, dead, known, session, alive, checks⟩ := h
      refine ⟨run, active, dead, known, session, liveEvidence alive, checks,
        token, journal.trans token, epoch, fence.symm, congrArg Nat.succ fence,
        rfl, rfl, distinct, ⟨rfl, rfl, rfl⟩, ?_, ?_, closed (by intro eq; cases eq)⟩
      · intro ticket caller permission
        cases permission.2.1
      · intro ticket caller permission
        cases permission.2.1
    · contradiction

end WorkerCustody
