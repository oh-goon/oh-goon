import StepObservations

/- Two direct imports with no redistribution. Only the right input changes.
   Emit visibility and equality, never payloads. -/
namespace SiblingTrace
open StepPermissions StepObservations

def left : Actor := ⟨1, 1, .execute⟩
def right : Actor := ⟨1, 2, .execute⟩
def input (a : Actor) : Resource := ⟨1, .secret, a.occurrence⟩

def policy : Policy where
  run := 1
  admitted a := decide (a = left ∨ a = right)
  frozen r := decide (r = input left ∨ r = input right)
  needed a r := decide (r = input a)
  permitted a r := decide (r = input a)
  fixedSupport _ := false
  opens _ := 0
  expires _ := 3
  revokedAt _ _ := none

def rules : Rules where
  permissions := policy
  origin r := ⟨r.run, r.object, .execute⟩
  recipient r a := decide (r = input a)
  transfer _ _ _ := false

def baseline : Store := fun r => r.object
def changed : Store := fun r => if r = input right then 3 else baseline r

def actors := [("left", left), ("right", right)]

def mainRows : List String := actors.flatMap fun (label, viewer) =>
  actors.map fun (name, owner) =>
    let e : Event := ⟨owner.occurrence, .direct owner (input owner)⟩
    let a := observe rules viewer baseline e
    let b := observe rules viewer changed e
    let visible := if !a.accepted || !b.accepted then "refused" else
      if a.payload.isSome && b.payload.isSome then "visible" else
      if a.payload.isNone && b.payload.isNone then "hidden" else "inconsistent"
    String.intercalate "," [label, name, visible, if a == b then "same" else "changed"]

end SiblingTrace

def main : IO Unit := do
  IO.println "observer,input,visibility,relation"
  SiblingTrace.mainRows.forM IO.println
