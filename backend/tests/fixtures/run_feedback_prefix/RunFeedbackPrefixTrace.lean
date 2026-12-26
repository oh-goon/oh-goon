import RunFeedbackPrefix

open RunFeedbackPrefix

def main : IO Unit := do
  for total in [1:17] do
    for cut in [:total] do
      IO.println s!"{total},{cut},{linear cut total},{optimized total cut}"
