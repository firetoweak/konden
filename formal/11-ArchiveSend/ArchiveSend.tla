---- MODULE ArchiveSend ----
VARIABLES send, archived, received, busy, late
vars == <<send, archived, received, busy, late>>

Init ==
    /\ send = "new" /\ archived = FALSE /\ received = FALSE /\ busy = FALSE /\ late = FALSE

\* An initial address check permits file I/O, not delivery.
StartCopy ==
    /\ send = "new" /\ ~archived /\ send' = "copying"
    /\ UNCHANGED <<archived, received, busy, late>>

\* The final address check and Journal write exclude archive under _delivery_lock.
Admit ==
    /\ send = "copying" /\ ~archived
    /\ send' = "unconfirmed" /\ received' = TRUE /\ busy' = TRUE
    /\ late' = archived /\ UNCHANGED archived

Reject ==
    /\ send \in {"new", "copying"} /\ archived /\ send' = "rejected"
    /\ UNCHANGED <<archived, received, busy, late>>

FinishWork ==
    /\ busy /\ busy' = FALSE
    /\ UNCHANGED <<send, archived, received, late>>

Archive ==
    /\ ~archived /\ ~busy /\ archived' = TRUE
    /\ UNCHANGED <<send, received, busy, late>>

Confirm ==
    /\ send = "unconfirmed" /\ send' = "accepted"
    /\ UNCHANGED <<archived, received, busy, late>>

LoseReceipt ==
    /\ send = "unconfirmed" /\ send' = "unknown"
    /\ UNCHANGED <<archived, received, busy, late>>

Recover ==
    /\ send = "unknown"
    /\ send' = IF received THEN "accepted" ELSE "rejected"
    /\ UNCHANGED <<archived, received, busy, late>>

Done ==
    /\ archived /\ send \in {"accepted", "rejected"}
    /\ UNCHANGED vars

Next == StartCopy \/ Admit \/ Reject \/ FinishWork \/ Archive \/ Confirm
        \/ LoseReceipt \/ Recover \/ Done
Spec == Init /\ [][Next]_vars

NoLateSend == ~late
ReceiptSurvives == received => send # "rejected"
====
