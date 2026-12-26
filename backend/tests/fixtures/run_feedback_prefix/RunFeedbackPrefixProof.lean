import RunFeedbackPrefix

namespace RunFeedbackPrefix

-- Kernel reduction checks all 136 admissible pairs, including no fitting Step.
set_option maxHeartbeats 2000000 in
theorem verified : Contract := by
  unfold Contract
  decide

end RunFeedbackPrefix
