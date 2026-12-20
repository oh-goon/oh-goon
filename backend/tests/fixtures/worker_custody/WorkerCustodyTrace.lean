import WorkerCustody

/- Predictions for the SQLite traces. Use the reviewed functions for
   authority decisions. Revision offsets, callback entry and slot counts are
   explicit contract expectations, outside the Lean custody theorem. -/
namespace CustodyTrace
open WorkerCustody

def controller : Owner := ⟨1, 10, some 11⟩
def worker : Owner := ⟨2, 20, some 21⟩
def successor : Owner := ⟨3, 30, some 31⟩
def original : Lease := ⟨1, 42, none, .admitted, controller, none⟩
def attempt : Attempt :=
  ⟨original, false, worker, some (20, 21), false, some (1, none), none, some (20, 21)⟩

def row (event result : String) (s : Lease) (facts : String) : String :=
  let run := match s.run with | 1 => "run-a" | 2 => "run-one" | _ => "unknown"
  let owner := if s.owner = controller then "controller" else
               if s.owner = worker then "worker" else
               if s.owner = successor then "recovery" else "unknown"
  let token := match s.token with | 42 => "original" | 43 => "successor" | _ => "unknown"
  let phase := match s.phase with
    | .admitted => "ADMITTED_UNCLAIMED"
    | .worker => "WORKER_OWNED"
    | .recovery => "RECOVERY_OWNED"
    | .reserved => "RESOURCE_RESERVED"
  String.intercalate "," [event, result, run, phase, owner, token, facts]

def verdict (allowed : Bool) := if allowed then "ok" else "denied"

def claimRow (event : String) (s : Lease) (a : Attempt) (facts : String) : String :=
  let next := claim s a
  row event (verdict next.isSome) (next.getD s) facts

def permitted (s ticket : Lease) (actor : Owner) (phase : Phase) : Bool :=
  @decide (owns s ticket actor phase) (by unfold owns; infer_instance)

def serial : List String :=
  let stale := { original with token := 7 }
  let claimed := (claim original attempt).getD original
  let revoked := permitted claimed original controller .admitted
  let finish := permitted claimed claimed worker .worker
  [row "admit" "ok" original "0,0,RUN_ADMITTED,no,-,-,no",
   claimRow "wrong-token" original { attempt with ticket := stale } "0,0,RUN_ADMITTED,no,-,-,no",
   claimRow "claim" original attempt "1,0,RUN_ADMITTED,no,-,-,no",
   claimRow "replay" claimed attempt "1,0,RUN_ADMITTED,no,-,-,no",
   row "revoked-finish" (verdict revoked) claimed "1,0,RUN_ADMITTED,no,-,-,no",
   row "cancel" "ok" claimed "2,1,RUN_CANCEL_REQUESTED,no,-,-,yes",
   row "rollback" (if finish then "aborted" else "denied") claimed "2,1,RUN_CANCEL_REQUESTED,yes,-,-,yes",
   "finish," ++ verdict finish ++ ",run-a,-,-,-,3,2,RUN_CANCELLED,yes,-,-,-"]

def cancelled : List String :=
  [row "admit" "ok" original "0,0,RUN_ADMITTED,no,-,-,no",
   row "cancel" "ok" original "1,1,RUN_CANCEL_REQUESTED,no,-,-,yes",
   claimRow "claim" original { attempt with cancelled := true, queued := none }
     "1,1,RUN_CANCEL_REQUESTED,no,-,-,yes",
   "finish," ++ verdict (permitted original original controller .admitted) ++
     ",run-a,-,-,-,2,2,RUN_CANCELLED,yes,-,-,-"]

def restart : Restart :=
  ⟨2, 42, 1, 42, 1, false, .dead, successor, some (30, 31), true⟩

-- Supply a distinct synthetic token even when the restart request is stale.
def attemptRecovery (s : Lease) (r : Restart) := recover s r (s.token + 1)

def recoveryRow (event : String) (s : Lease) (r : Restart) : String :=
  let next := attemptRecovery s r
  let (current, epoch) := next.getD (s, r.journalEpoch)
  row event (verdict next.isSome) current
    (if epoch = 1 then "-,0,initial,no,-,1,no" else s!"-,1,transfer,no,-,{epoch},no")

def signed : List String :=
  let prior := { original with run := 2, phase := .worker, owner := worker }
  let (current, epoch) := (attemptRecovery prior restart).getD (prior, 1)
  let delayed := { attempt with ticket := { original with run := 2 }, worker := successor,
                                initial := some (30, 31), final := some (30, 31),
                                queued := some (2, none) }
  [row "start" "ok" prior "-,0,initial,no,-,1,no",
   recoveryRow "live" prior { restart with previous := .alive },
   recoveryRow "wrong-epoch" prior { restart with expectedEpoch := 2 },
   recoveryRow "recover" prior restart,
   recoveryRow "replay" current { restart with journalToken := current.token, journalEpoch := epoch },
   claimRow "delayed-claim" current delayed "-,1,transfer,no,-,2,no",
   row "execute" (verdict (permitted current current successor .worker)) current "-,1,transfer,no,-,2,no",
   row "cleanup" (verdict (permitted current current successor .recovery)) current "-,1,transfer,yes,-,2,no"]

-- FleetCustody.Finish keeps a direct reservation until verified closure.
def capacity : List String :=
  let a := { original with reservation := some 1 }
  let closing := { a with phase := .reserved }
  [row "two-slots" "ok" a "0,-,-,no,2,-,no",
   row "logical-finish" (verdict (permitted a a controller .admitted)) closing "1,-,-,yes,2,-,no",
   row "unverified-release" "denied" closing "1,-,-,no,2,-,no",
   row "third-admission" "denied" closing "1,-,-,no,2,-,no"]

def predictions : List String :=
  ["scenario,event,outcome,run,phase,owner,token,durable,journal,head,callback,slots,epoch,cancelled"] ++
  serial.map ("worker," ++ ·) ++ cancelled.map ("cancel," ++ ·) ++
  signed.map ("signed," ++ ·) ++ capacity.map ("capacity," ++ ·)

end CustodyTrace

def main : IO Unit := CustodyTrace.predictions.forM IO.println
