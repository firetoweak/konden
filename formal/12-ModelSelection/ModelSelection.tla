---- MODULE ModelSelection ----
EXTENDS Naturals
VARIABLES current, round, decision, retry, handoff, reader, atDecision, atSnapshot
vars == <<current, round, decision, retry, handoff, reader, atDecision, atSnapshot>>

Init ==
    /\ current = "A" /\ round = 0
    /\ decision = "" /\ retry = "" /\ handoff = "" /\ reader = ""
    /\ atDecision = "" /\ atSnapshot = ""

Save ==
    /\ current = "A" /\ current' = "B"
    /\ UNCHANGED <<round, decision, retry, handoff, reader, atDecision, atSnapshot>>
Decide ==
    /\ round < 2 /\ round' = round + 1
    /\ atDecision' = current
    /\ decision' = current /\ retry' = ""
    /\ UNCHANGED <<current, handoff, reader, atSnapshot>>
Correct ==
    /\ decision # "" /\ retry = ""
    /\ retry' = decision
    /\ UNCHANGED <<current, round, decision, handoff, reader, atDecision, atSnapshot>>
Snapshot ==
    /\ handoff = ""
    /\ atSnapshot' = current
    /\ handoff' = current
    /\ UNCHANGED <<current, round, decision, retry, reader, atDecision>>
ReadHandoff ==
    /\ handoff # "" /\ reader = ""
    /\ reader' = handoff
    /\ UNCHANGED <<current, round, decision, retry, handoff, atDecision, atSnapshot>>

Next == Save \/ Decide \/ Correct \/ Snapshot \/ ReadHandoff
Spec == Init /\ [][Next]_vars
CurrentAtStart == decision = atDecision
SameCorrection == retry # "" => retry = atDecision
SameHandoff == reader # "" => reader = atSnapshot
====
