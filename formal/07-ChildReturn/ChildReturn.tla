---- MODULE ChildReturn ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANT Child
VARIABLES delegated, phase, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks
vars == <<delegated, phase, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks>>
Reply == [child |-> Child, id |-> "reply", kind |-> "speech"]
Closure(kind) == [child |-> Child, id |-> "closed", kind |-> kind]
AcceptedIds == {accepted[i].id : i \in 1..Len(accepted)}
OwnPending == IF delegated /\ "closed" \notin AcceptedIds THEN {Child} ELSE {}

Init == /\ delegated = FALSE /\ phase = "absent" /\ starts = 0 /\ childFacts = {}
        /\ offered = {} /\ accepted = <<>> /\ view = "absent" /\ reclaim = FALSE
        /\ up = TRUE /\ relation = {} /\ fault = "none"
        /\ resources = "none" /\ worktree \in {"dirty", "clean"}
        /\ closeIntent = "none" /\ blocks = 0
Delegate ==
    /\ up /\ ~delegated /\ delegated' = TRUE /\ view' = "delegated" /\ relation' = {Child}
    /\ UNCHANGED <<phase, starts, childFacts, offered, accepted, reclaim, up, fault, resources, worktree, closeIntent, blocks>>
CreateChild ==
    /\ up /\ Child \in relation /\ phase = "absent" /\ phase' = "ready"
    /\ UNCHANGED <<delegated, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks>>
Start ==
    /\ up /\ Child \in relation /\ phase = "ready" /\ phase' = "running" /\ starts' = starts + 1 /\ resources' = "active"
    /\ UNCHANGED <<delegated, childFacts, offered, accepted, view, reclaim, up, relation, fault, worktree, closeIntent, blocks>>
Idle ==
    /\ phase = "running" /\ phase' = "idle"
    /\ UNCHANGED <<delegated, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks>>
WriteReply ==
    /\ phase \in {"running", "idle"} /\ ~reclaim /\ Reply \notin childFacts
    /\ childFacts' = childFacts \cup {Reply}
    /\ UNCHANGED <<delegated, phase, starts, offered, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks>>
RequestReclaim ==
    /\ up /\ Child \in relation /\ phase \in {"running", "idle"} /\ ~reclaim /\ reclaim' = TRUE /\ closeIntent' = "parent"
    /\ blocks = 0 \/ worktree # "dirty"
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, accepted, view, up, relation, fault, resources, worktree, blocks>>
RequestFinish ==
    /\ up /\ Child \in relation /\ phase \in {"running", "idle"} /\ ~reclaim
    /\ blocks = 0 \/ worktree # "dirty"
    /\ reclaim' = TRUE /\ closeIntent' = "child"
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, accepted, view, up, relation, fault, resources, worktree, blocks>>
StopExecution ==
    /\ phase \in {"running", "idle"}
    /\ reclaim /\ resources = "active" /\ resources' = "stopped"
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, worktree, closeIntent, blocks>>
BlockFinish ==
    /\ phase \in {"running", "idle"}
    /\ reclaim /\ resources = "stopped" /\ worktree = "dirty" /\ blocks = 0
    /\ reclaim' = FALSE /\ closeIntent' = "none" /\ blocks' = 1 /\ phase' = "idle"
    /\ UNCHANGED <<delegated, starts, childFacts, offered, accepted, view, up, relation, fault, resources, worktree>>
RepairWork ==
    /\ ~reclaim /\ blocks = 1 /\ phase = "idle" /\ worktree = "dirty" /\ worktree' = "clean"
    /\ resources' = "active"
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, closeIntent, blocks>>
ReleaseWorktree ==
    /\ phase \in {"running", "idle"}
    /\ reclaim /\ resources = "stopped" /\ worktree = "clean" /\ worktree' = "released"
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, accepted, view, reclaim, up, relation, fault, resources, closeIntent, blocks>>
Interrupt ==
    /\ fault = "none" /\ phase = "running" /\ phase' = "interrupted" /\ fault' = "interrupt"
    /\ UNCHANGED <<delegated, starts, childFacts, offered, accepted, view, reclaim, up, relation, resources, worktree, closeIntent, blocks>>
WriteClosure ==
    /\ phase = "interrupted" \/ (reclaim /\ resources = "stopped" /\ worktree = "released" /\ phase \in {"running", "idle"})
    /\ LET kind == IF phase = "interrupted" THEN "unknown" ELSE "reclaimed"
       IN childFacts' = childFacts \cup {Closure(kind)}
    /\ phase' = "closed"
    /\ UNCHANGED <<delegated, starts, offered, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks>>

Deliver(r) ==
    /\ up /\ r \in childFacts /\ offered' = offered \cup {r}
    /\ UNCHANGED <<delegated, phase, starts, childFacts, accepted, view, reclaim, up, relation, fault, resources, worktree, closeIntent, blocks>>
Accept(r) ==
    /\ up /\ r \in offered /\ r.id \notin AcceptedIds
    /\ r.id = "closed" \/ "closed" \notin AcceptedIds
    /\ accepted' = Append(accepted, r)
    /\ view' = IF r.id = "closed" THEN r.kind ELSE IF view = "delegated" THEN "heard" ELSE view
    /\ relation' = IF r.id = "closed" THEN {} ELSE relation
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, reclaim, up, fault, resources, worktree, closeIntent, blocks>>
CrashParent ==
    /\ up /\ fault = "none" /\ fault' = "parent" /\ up' = FALSE /\ relation' = {} /\ offered' = {}
    /\ UNCHANGED <<delegated, phase, starts, childFacts, accepted, view, reclaim, resources, worktree, closeIntent, blocks>>
Recover ==
    /\ ~up /\ up' = TRUE /\ relation' = OwnPending
    /\ UNCHANGED <<delegated, phase, starts, childFacts, offered, accepted, view, reclaim, fault, resources, worktree, closeIntent, blocks>>

Transport == CreateChild \/ Start \/ Recover \/ StopExecution \/ BlockFinish \/ ReleaseWorktree \/ WriteClosure
             \/ (\E r \in childFacts : Deliver(r)) \/ (\E r \in offered : Accept(r))
Next == Delegate \/ Transport \/ WriteReply \/ Idle \/ RequestReclaim \/ RequestFinish \/ RepairWork \/ Interrupt \/ CrashParent
Spec == Init /\ [][Next]_vars /\ WF_vars(Transport)
AtMostOnceAccept == Len(accepted) = Cardinality(AcceptedIds)
DispatchIsNotCompletion ==
    /\ IF Len(accepted) = 0 THEN view = (IF delegated THEN "delegated" ELSE "absent")
          ELSE view \in {"heard", "unknown", "reclaimed"}
    /\ \A i \in 1..Len(accepted) : accepted[i] \in childFacts
InterruptionStaysUnknown ==
    /\ starts <= 1
    /\ (fault = "interrupt" /\ phase = "closed" => Closure("unknown") \in childFacts)
    /\ (fault = "interrupt" /\ "closed" \in AcceptedIds => view = "unknown")
RecoveryFromOwnDelegations == up => relation = OwnPending
ReclaimIsExplicit == (Closure("reclaimed") \in childFacts \/ view = "reclaimed") => reclaim
EventuallyReported == WF_vars(WriteReply) => (delegated ~> Len(accepted) > 0)
SuccessfulCloseReleasesResources == Closure("reclaimed") \in childFacts => (resources = "stopped" /\ worktree = "released")
CloseIntentIsDurable == reclaim => closeIntent \in {"parent", "child"}
BlockedWorkIsPreserved == blocks = 1 /\ ~reclaim /\ phase # "closed" => worktree # "released"
====
