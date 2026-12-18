---- MODULE InboxDelivery ----
EXTENDS FiniteSets, Naturals

\* Follow one durable pending_deliveries row. Either consumer can retry it.
VARIABLES readers, returned, complete, inbox, direct, batch, journal
vars == <<readers, returned, complete, inbox, direct, batch, journal>>

Init ==
    /\ readers = {} /\ returned = FALSE /\ complete = FALSE
    /\ inbox = "none" /\ direct = FALSE /\ batch = "none" /\ journal = {}

ReadPending ==
    /\ ~complete /\ readers = {}
    /\ \E caller \in {"push", "loop"} \ readers : readers' = readers \union {caller}
    /\ UNCHANGED <<returned, complete, inbox, direct, batch, journal>>

Delivering == readers # {} /\ ~returned
DirectCommit ==
    /\ Delivering /\ inbox = "none"
    /\ direct' = TRUE /\ returned' = TRUE
    /\ UNCHANGED <<readers, complete, inbox, batch, journal>>

Defer ==
    /\ Delivering /\ inbox = "none" /\ ~direct
    /\ inbox' = "pending" /\ returned' = TRUE
    /\ UNCHANGED <<readers, complete, direct, batch, journal>>

ReuseReceipt ==
    /\ Delivering /\ (inbox # "none" \/ direct)
    /\ returned' = TRUE
    /\ UNCHANGED <<readers, complete, inbox, direct, batch, journal>>

Complete ==
    /\ returned /\ complete' = TRUE /\ readers' = {} /\ returned' = FALSE
    /\ UNCHANGED <<inbox, direct, batch, journal>>

\* Lose only the in-flight call. The durable row is still eligible for retry.
LoseReceipt ==
    /\ readers # {} /\ readers' = {} /\ returned' = FALSE
    /\ UNCHANGED <<complete, inbox, direct, batch, journal>>

Dismiss ==
    /\ inbox = "pending" /\ inbox' = "dismissed"
    /\ UNCHANGED <<readers, returned, complete, direct, batch, journal>>

\* Another foldable event may be present. Its own delivery is outside this slice.
Seal ==
    /\ inbox = "pending" /\ inbox' = "sealed" /\ batch' \in {"single", "folded"}
    /\ UNCHANGED <<readers, returned, complete, direct, journal>>

\* Repeating this action models interruption before mark_delivered.
Publish ==
    /\ inbox = "sealed" /\ journal' = journal \union {batch}
    /\ UNCHANGED <<readers, returned, complete, inbox, direct, batch>>

MarkDelivered ==
    /\ inbox = "sealed" /\ batch \in journal /\ inbox' = "delivered"
    /\ UNCHANGED <<readers, returned, complete, direct, batch, journal>>

Done ==
    /\ complete /\ inbox \in {"none", "delivered", "dismissed"}
    /\ UNCHANGED vars

Next == ReadPending \/ DirectCommit \/ Defer \/ ReuseReceipt \/ Complete \/ LoseReceipt
        \/ Dismiss \/ Seal \/ Publish \/ MarkDelivered \/ Done
Spec == Init /\ [][Next]_vars

OneConsumer == Cardinality(readers) <= 1
OneRoute == ~(direct /\ inbox # "none")
StablePublication == Cardinality(journal) <= 1
====
