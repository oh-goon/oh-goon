--------------------------- MODULE FleetCustody ---------------------------
EXTENDS Naturals, FiniteSets

\* A single Next action is one serialized decision or one external event.
\* The two direct admissions have separate tickets and reserved slots.
\* The strict admission is a separate initial state, never a third slot.
Direct == {"A", "B"}
Strict == {"S"}
Contenders == {1, 2}
VARIABLE runs

Initial(r) ==
    [phase |-> "queued", claims |-> {}, cancelledAt |-> "never",
     epoch |-> 1, recoveries |-> {}, deathObserved |-> FALSE,
     commits |-> 0, reply |-> "none",
     accepted |-> FALSE, slot |-> r \in Direct, closed |-> FALSE]

Init == \E cohort \in {Direct, Strict} : runs = [r \in cohort |-> Initial(r)]

\* Worker identities are (Run, contender) pairs. Both have already observed
\* the original admission and valid native evidence. The writer must still
\* compare the current row. A refused attempt has no durable effect.
Uncancelled(s) == s.cancelledAt = "never"
Claimable(s) == s.phase = "queued"
Claim(r, w) ==
    LET s == runs[r] IN
    /\ w \notin s.claims
    /\ Claimable(s) /\ Uncancelled(s)
    /\ runs' = [runs EXCEPT ![r].phase = "worker", ![r].claims = @ \cup {w}]

\* The ordinary cancellation writer cannot change a dead signed lease.
Cancel(r) ==
    /\ runs[r].cancelledAt = "never"
    /\ runs[r].phase \in {"queued", "worker"}
    /\ runs' = [runs EXCEPT ![r].cancelledAt = runs[r].phase]

\* Death is positive evidence from the original strict placement. Unknown
\* liveness or PID reuse supplies no such evidence.
\* Both recoverers present the same original epoch/token pair to the issuer.
\* Generation 2 denotes the fresh recovery token and incremented Journal epoch.
Death(r) ==
    /\ r \in Strict /\ runs[r].phase = "worker"
    \* Retain the observation after takeover overwrites the predecessor phase.
    /\ runs' = [runs EXCEPT ![r].phase = "dead", ![r].deathObserved = TRUE]

Recoverable(s) == s.phase = "dead" /\ s.epoch = 1
Recover(r, w) ==
    LET s == runs[r] IN
    /\ r \in Strict /\ Recoverable(s)
    /\ Uncancelled(s) /\ w \notin s.recoveries
    /\ runs' = [runs EXCEPT ![r].phase = "cleanup", ![r].epoch = @ + 1,
                            ![r].recoveries = @ \cup {w}]

\* An unclaimed controller can settle a failed submission. A claimed worker
\* can settle even after cancellation. Neither transition frees a direct slot.
Finish(r) ==
    /\ runs[r].phase \in {"queued", "worker"}
    /\ \E response \in {"received", "lost"} :
        runs' = [runs EXCEPT ![r].phase = "terminal", ![r].commits = @ + 1,
                             ![r].reply = response, ![r].accepted = (response = "received")]

\* An ambiguous response permits only exact durable readback or refusal.
Resolve(s, observation) ==
    [s EXCEPT !.reply = observation, !.accepted = (observation = "matched")]

ReadBack(r) ==
    /\ runs[r].reply = "lost"
    /\ \E observation \in {"matched", "different"} :
        runs' = [runs EXCEPT ![r] = Resolve(@, observation)]

\* This event represents verified closure for the exact controller, Run,
\* admission and envelope. Missing or mismatched evidence cannot produce it.
ObserveClosure(r) ==
    /\ r \in Direct /\ runs[r].phase = "terminal" /\ ~runs[r].closed
    /\ runs[r].reply # "lost"  \* The live caller resolves its reply before finalization.
    /\ runs' = [runs EXCEPT ![r].closed = TRUE]

CanRelease(s) == s.closed
Release(r) ==
    /\ runs[r].slot /\ runs[r].phase = "terminal" /\ CanRelease(runs[r])
    /\ runs' = [runs EXCEPT ![r].slot = FALSE]

Internal ==
    \E r \in DOMAIN runs :
       \/ \E w \in Contenders : Claim(r, w) \/ Recover(r, w)
       \/ Finish(r) \/ ReadBack(r) \/ Release(r)

\* Stop at recovery-only custody or a cancelled dead predecessor requiring
\* reconciliation. No assumption forces a native closure witness to arrive.
Settled(s) ==
    \/ s.phase = "cleanup"
    \/ s.phase = "dead" /\ s.cancelledAt # "never"
    \/ s.phase = "terminal" /\ s.reply # "lost" /\ ~(s.closed /\ s.slot)

Quiescent == \A r \in DOMAIN runs : Settled(runs[r])
Next ==
    \/ Internal
    \/ \E r \in DOMAIN runs : Cancel(r) \/ Death(r) \/ ObserveClosure(r)
    \/ Quiescent /\ UNCHANGED runs

Spec == Init /\ [][Next]_runs /\ WF_runs(Internal)
Progress == <>[]Quiescent

Exclusive ==
    \A r \in DOMAIN runs :
        /\ Cardinality(runs[r].claims) <= 1
        /\ Cardinality(runs[r].recoveries) <= 1

CancellationFence ==
    \A r \in DOMAIN runs : LET s == runs[r] IN
        /\ s.cancelledAt = "queued" => s.claims = {}
        /\ s.cancelledAt # "never" => s.recoveries = {}

RecoveryOnly ==
    \A r \in DOMAIN runs : LET s == runs[r] IN
        /\ (s.epoch = 1) <=> (s.recoveries = {})
        /\ s.recoveries # {} =>
            (r \in Strict /\ s.deathObserved /\ s.epoch = 2 /\
             s.phase = "cleanup" /\ s.commits = 0)

SingleSettlement ==
    \A r \in DOMAIN runs : LET s == runs[r] IN
        /\ s.commits = IF s.phase = "terminal" THEN 1 ELSE 0
        /\ (s.reply = "none") <=> (s.commits = 0)
        /\ s.accepted = (s.reply \in {"received", "matched"})

RetainUntilClosed ==
    \A r \in DOMAIN runs \cap Direct :
        ~runs[r].slot => (runs[r].phase = "terminal" /\ runs[r].closed)

\* Witnesses are intentionally false invariants in separate reachability runs.
NoOverlap == ~(DOMAIN runs = Direct /\ \A r \in Direct : runs[r].phase = "worker")
NoTakeover == \A r \in DOMAIN runs : runs[r].recoveries = {}
NoReadback ==
    ~(DOMAIN runs = Direct /\ runs["A"].claims # {} /\ runs["A"].reply = "matched"
      /\ ~runs["A"].slot
      /\ runs["B"].cancelledAt = "worker" /\ runs["B"].reply = "different"
      /\ runs["B"].slot)

\* TLC operator overrides used only by the negative-control configurations.
IgnoreCancel(s) == TRUE
StaleClaim(s) == s.phase \in {"queued", "worker"}
LiveRecovery(s) == s.phase \in {"worker", "dead"} /\ s.epoch = 1
StaleRecovery(s) == s.phase \in {"dead", "cleanup"}
EarlyRelease(s) == s.closed \/ s.claims # {}
BlindReplay(s, observation) ==
    [s EXCEPT !.reply = observation, !.commits = @ + 1,
              !.accepted = (observation = "matched")]
===========================================================================
