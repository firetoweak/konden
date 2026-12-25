---- MODULE InboxDelivery ----
EXTENDS FiniteSets, Naturals

\* PendingInboxStore exclusively handles external events (event.received).
\* Every external event is accepted into the inbox before Journal commit,
\* released immediately when idle (or confirmed as user) and folded while busy.
VARIABLES readers, returned, complete, inbox, batch, journal
vars == <<readers, returned, complete, inbox, batch, journal>>

Init == /\ readers = {} /\ returned = FALSE /\ complete = FALSE
    /\ inbox = "none" /\ batch = "none" /\ journal = {}

ReadPending ==
    /\ ~complete /\ readers = {}
    /\ \E caller \in {"push", "loop"} \ readers : readers' = readers \union {caller}
    /\ UNCHANGED <<returned, complete, inbox, batch, journal>>

Delivering == readers # {} /\ ~returned
Accept ==
    /\ Delivering /\ inbox = "none"
    /\ inbox' = "pending" /\ returned' = TRUE
    /\ UNCHANGED <<readers, complete, batch, journal>>

ReuseReceipt ==
    /\ Delivering /\ inbox # "none"
    /\ returned' = TRUE
    /\ UNCHANGED <<readers, complete, inbox, batch, journal>>

Complete ==
    /\ returned /\ complete' = TRUE /\ readers' = {} /\ returned' = FALSE
    /\ UNCHANGED <<inbox, batch, journal>>

\* Lose only the in-flight call. The durable row is still eligible for retry.
LoseReceipt ==
    /\ readers # {} /\ readers' = {} /\ returned' = FALSE
    /\ UNCHANGED <<complete, inbox, batch, journal>>

\* Another foldable event may be present. Its own delivery is outside this slice.
Seal ==
    /\ inbox = "pending" /\ inbox' = "sealed" /\ batch' \in {"single", "folded"}
    /\ UNCHANGED <<readers, returned, complete, journal>>

\* Repeating this action models interruption before mark_delivered.
Publish ==
    /\ inbox = "sealed" /\ journal' = journal \union {batch}
    /\ UNCHANGED <<readers, returned, complete, inbox, batch>>

MarkDelivered ==
    /\ inbox = "sealed" /\ batch \in journal /\ inbox' = "delivered"
    /\ UNCHANGED <<readers, returned, complete, batch, journal>>

Done ==
    /\ complete /\ inbox = "delivered"
    /\ UNCHANGED vars

Next == ReadPending \/ Accept \/ ReuseReceipt \/ Complete \/ LoseReceipt
        \/ Seal \/ Publish \/ MarkDelivered \/ Done
Spec == Init /\ [][Next]_vars

OneConsumer == Cardinality(readers) <= 1
CompleteAfterAccept == complete => inbox # "none"
DeliveredImpliesPublished == inbox = "delivered" => batch \in journal
StablePublication == Cardinality(journal) <= 1
====
