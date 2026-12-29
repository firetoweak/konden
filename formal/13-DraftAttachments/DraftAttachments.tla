---- MODULE DraftAttachments ----
VARIABLES active, uploading, saved, visible, sent, latest, lastUser, opened
vars == <<active, uploading, saved, visible, sent, latest, lastUser, opened>>
Topics == {"A", "B"}

Init ==
    /\ active = "B" /\ latest = "B" /\ lastUser = "B"
    /\ uploading = {} /\ saved = [d \in Topics |-> {}]
    /\ visible = {} /\ sent = {} /\ opened = FALSE

Upload ==
    /\ active \notin uploading /\ saved[active] = {}
    /\ uploading' = uploading \cup {active}
    /\ UNCHANGED <<active, saved, visible, sent, latest, lastUser, opened>>
Complete(d) ==
    /\ d \in uploading /\ uploading' = uploading \ {d}
    /\ saved' = [saved EXCEPT ![d] = {d}]
    /\ visible' = IF active = d THEN {d} ELSE visible
    /\ UNCHANGED <<active, sent, latest, lastUser, opened>>
Select(d) ==
    /\ active' = d /\ visible' = saved[d]
    /\ UNCHANGED <<uploading, saved, sent, latest, lastUser>>
Locate(d) ==
    /\ Select(d) /\ opened' = FALSE
OpenLatest ==
    /\ Select(latest) /\ opened' = TRUE
Record(d, user) ==
    /\ latest' = IF user THEN d ELSE latest
    /\ lastUser' = IF user THEN d ELSE lastUser
LateReply(d) ==
    /\ Record(d, FALSE)
    /\ UNCHANGED <<active, uploading, saved, visible, sent, opened>>
Send ==
    /\ active \notin uploading
    /\ sent' = {<<active, f>> : f \in visible}
    /\ saved' = [saved EXCEPT ![active] = {}] /\ visible' = {}
    /\ Record(active, TRUE) /\ opened' = FALSE
    /\ UNCHANGED <<active, uploading>>

Next == Upload \/ OpenLatest \/ Send \/ \E d \in Topics : Locate(d) \/ Complete(d) \/ LateReply(d)
Spec == Init /\ [][Next]_vars
OwnFiles == \A d \in Topics : saved[d] \subseteq {d}
VisibleDraft == visible = saved[active]
OwnRequest == \A pair \in sent : pair[1] = pair[2]
LatestUserTopic == opened => active = lastUser
====
