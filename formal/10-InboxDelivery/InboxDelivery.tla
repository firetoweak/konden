---- MODULE InboxDelivery ----
EXTENDS FiniteSets, Naturals

\* External events always enter the inbox. An ordinary main-session message
\* can instead be committed directly when the gate is open.
VARIABLES external, readers, returned, complete, inbox, direct, batch, journal
vars == <<external, readers, returned, complete, inbox, direct, batch, journal>>

Init == /\ external \in BOOLEAN
    /\ readers = {} /\ returned = FALSE /\ complete = FALSE
    /\ inbox = "none" /\ direct = FALSE /\ batch = "none" /\ journal = {}

ReadPending ==
    /\ ~complete /\ readers = {}
    /\ \E caller \in (IF external THEN {"push", "loop"} ELSE {"sender"}) \ readers : readers' = readers \union {caller}
    /\ UNCHANGED <<external, returned, complete, inbox, direct, batch, journal>>

Delivering == readers # {} /\ ~returned
DirectCommit ==
    /\ ~external /\ Delivering /\ inbox = "none"
    /\ direct' = TRUE /\ returned' = TRUE
    /\ UNCHANGED <<external, readers, complete, inbox, batch, journal>>

Defer ==
    /\ Delivering /\ inbox = "none" /\ ~direct
    /\ inbox' = "pending" /\ returned' = TRUE
    /\ UNCHANGED <<external, readers, complete, direct, batch, journal>>

ReuseReceipt ==
    /\ Delivering /\ (inbox # "none" \/ direct)
    /\ returned' = TRUE
    /\ UNCHANGED <<external, readers, complete, inbox, direct, batch, journal>>

Complete ==
    /\ returned /\ complete' = TRUE /\ readers' = {} /\ returned' = FALSE
    /\ UNCHANGED <<external, inbox, direct, batch, journal>>

\* Lose only the in-flight call. The durable row is still eligible for retry.
LoseReceipt ==
    /\ readers # {} /\ readers' = {} /\ returned' = FALSE
    /\ UNCHANGED <<external, complete, inbox, direct, batch, journal>>

Dismiss ==
    /\ inbox = "pending" /\ inbox' = "dismissed"
    /\ UNCHANGED <<external, readers, returned, complete, direct, batch, journal>>

\* Another foldable event may be present. Its own delivery is outside this slice.
Seal ==
    /\ inbox = "pending" /\ inbox' = "sealed" /\ batch' \in (IF external THEN {"single", "folded"} ELSE {"single"})
    /\ UNCHANGED <<external, readers, returned, complete, direct, journal>>

\* Repeating this action models interruption before mark_delivered.
Publish ==
    /\ inbox = "sealed" /\ journal' = journal \union {batch}
    /\ UNCHANGED <<external, readers, returned, complete, inbox, direct, batch>>

MarkDelivered ==
    /\ inbox = "sealed" /\ batch \in journal /\ inbox' = "delivered"
    /\ UNCHANGED <<external, readers, returned, complete, direct, batch, journal>>

Done ==
    /\ complete /\ inbox \in {"none", "delivered", "dismissed"}
    /\ UNCHANGED vars

Next == ReadPending \/ DirectCommit \/ Defer \/ ReuseReceipt \/ Complete \/ LoseReceipt
        \/ Dismiss \/ Seal \/ Publish \/ MarkDelivered \/ Done
Spec == Init /\ [][Next]_vars

OneConsumer == Cardinality(readers) <= 1
EventViaInbox == external => ~direct
DismissalFinal == [][inbox = "dismissed" => inbox' = "dismissed"]_vars
OneRoute == ~(direct /\ inbox # "none")
StablePublication == Cardinality(journal) <= 1
====
