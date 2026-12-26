/- A complete feedback body has overflowed, verification is already settled,
   and 1..16 Steps remain. Cut is the greatest fitting nonempty prefix or zero
   if none fits. The caller separately tests the zero-Step body. -/
namespace RunFeedbackPrefix

def linear (cut : Nat) : Nat → Nat
  | 0 => 0
  | n + 1 => if n ≤ cut then n else linear cut n

-- Neither search can return 17. Exhausted fuel must fail the contract.
def upperBound (cut lo hi : Nat) : Nat → Nat
  | 0 => 17
  | fuel + 1 =>
    if lo < hi then
      let mid := (lo + hi) / 2
      if mid ≤ cut then upperBound cut (mid + 1) hi fuel
      else upperBound cut lo mid fuel
    else lo - 1

def search (total cut stop drop : Nat) : Nat → Nat
  | 0 => 17
  | fuel + 1 =>
    let keep := total - drop
    if cut < keep then search total cut keep (2 * drop) fuel
    else upperBound cut (keep + 1) stop 6

def optimized (total cut : Nat) : Nat := search total cut total 1 6

def Contract : Prop :=
  ∀ total cut : Fin 17, cut.val < total.val →
    optimized total.val cut.val = linear cut.val total.val ∧
    optimized total.val cut.val = cut.val

end RunFeedbackPrefix
