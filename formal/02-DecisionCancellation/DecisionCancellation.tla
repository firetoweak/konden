---- MODULE DecisionCancellation ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANTS Inputs, Workers
VARIABLES priority, waiting, interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack
vars == <<priority, waiting, interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Batches == {decisions[i].batch : i \in 1..Len(decisions)}
Consumed == UNION {decisions[i].visible : i \in 1..Len(decisions)}
Position == Cardinality(arrived) + Len(decisions) + Cardinality(cancelled) + (IF waiting THEN 0 ELSE 1)
Ready == IF pending \cap priority # {} THEN pending \cap priority
         ELSE IF waiting THEN {} ELSE pending

Init ==
    /\ priority = {} /\ waiting = TRUE
    /\ interrupt = 0
    /\ arrived = {} /\ pending = {} /\ prep = {} /\ claims = {} /\ decisions = <<>>
    /\ validated = FALSE /\ atValidation = 0
    /\ cancelled = {} /\ closed = {} /\ ticket = {} /\ cancelScope = {} /\ rolledBack = FALSE

Finish ==
    /\ waiting /\ waiting' = FALSE
    /\ UNCHANGED <<priority, interrupt, arrived, pending, prep, validated, atValidation, claims,
                   decisions, cancelled, closed, ticket, cancelScope, rolledBack>>

Arrive(i, urgent) ==
    /\ priority' = IF urgent THEN priority \cup {i} ELSE priority
    /\ UNCHANGED waiting
    /\ i \notin arrived /\ arrived' = arrived \cup {i} /\ pending' = pending \cup {i}
    /\ claims' = IF urgent THEN {} ELSE claims
    /\ interrupt' = IF urgent THEN Position + 1 ELSE interrupt
    /\ UNCHANGED <<prep, validated, atValidation, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>

Prepare(w) ==
    /\ prep = {} /\ Ready # {}
    /\ prep' = {[worker |-> w, batch |-> Ready, visible |-> pending, seen |-> Position]}
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, validated, atValidation, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Validate(p) ==
    /\ ~validated /\ p.seen = Position /\ p.visible \subseteq pending
    /\ validated' = TRUE /\ atValidation' = Position
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, prep, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Acquire(p) ==
    /\ validated /\ p.seen >= interrupt /\ claims = {} /\ p.visible \subseteq pending
    /\ ticket \cap p.batch = {} \/ ticket = p.batch
    /\ claims' = claims \cup {[worker |-> p.worker, batch |-> p.batch, visible |-> p.visible, seen |-> p.seen,
                              atValidation |-> atValidation, atClaim |-> Position]}
    /\ prep' = {} /\ validated' = FALSE /\ atValidation' = 0
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Discard(p) ==
    /\ p.seen < interrupt \/ (~validated /\ p.seen # Position) \/ ~(p.visible \subseteq pending)
    /\ prep' = {} /\ validated' = FALSE /\ atValidation' = 0
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>

Commit(f) ==
    /\ f.visible \cap Consumed = {} /\ f.visible \cap cancelled = {}
    /\ decisions' = Append(decisions, [batch |-> f.batch, visible |-> f.visible, seen |-> f.seen, atValidation |-> f.atValidation,
                                    lastInterrupt |-> interrupt]) /\ pending' = pending \ f.visible /\ claims' = claims \ {f}
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, prep, validated, atValidation, cancelled, closed, ticket, cancelScope, rolledBack>>
Release(f) ==
    /\ (f.visible \cap cancelled # {} \/ ~rolledBack)
    /\ rolledBack' = TRUE /\ claims' = claims \ {f}
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, prep, validated, atValidation, decisions, cancelled, closed, ticket, cancelScope>>

RequestCancel ==
    /\ cancelScope = {} /\ claims # {}
    /\ ticket' = (CHOOSE f \in claims : TRUE).batch /\ cancelScope' = ticket'
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, rolledBack>>
CancelIdle ==
    /\ cancelScope = {} /\ claims = {} /\ Ready # {}
    /\ cancelScope' = Ready /\ cancelled' = cancelled \cup Ready /\ pending' = pending \ Ready
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, prep, validated, atValidation, claims, decisions, closed, ticket, rolledBack>>
Cancel ==
    /\ ticket # {} /\ ticket \subseteq pending
    /\ cancelled' = cancelled \cup ticket /\ pending' = pending \ ticket /\ ticket' = {}
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, prep, validated, atValidation, claims, decisions, closed, cancelScope, rolledBack>>
CloseContinuation ==
    /\ ticket # {} /\ ticket \in Batches /\ closed' = closed \cup {ticket} /\ ticket' = {}
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, cancelScope, rolledBack>>

Superseded ==
    /\ ticket # {} /\ ticket \notin Batches /\ ticket \cap Consumed # {}
    /\ ticket' = {}
    /\ UNCHANGED <<priority, waiting, interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, cancelScope, rolledBack>>

Work == \/ Superseded \/ Finish
        \/ \E w \in Workers : Prepare(w)
        \/ \E p \in prep : Validate(p) \/ Acquire(p) \/ Discard(p)
        \/ \E f \in claims : Commit(f) \/ Release(f)
        \/ Cancel \/ CloseContinuation
Next == Work \/ RequestCancel \/ CancelIdle \/ \E i \in Inputs, urgent \in BOOLEAN : Arrive(i, urgent)
Spec == Init /\ [][Next]_vars /\ WF_vars(Work)

EligibleBatch ==
    \A p \in prep : Position = p.seen =>
        /\ p.visible = pending
        /\ IF pending \cap priority # {} THEN p.batch = pending \cap priority
           ELSE ~waiting /\ p.batch = pending

AtMostOnceConsume == \A i \in 1..Len(decisions), j \in 1..Len(decisions) :
    i # j => decisions[i].visible \cap decisions[j].visible = {}
NoStaleDecision == \A i \in 1..Len(decisions) : decisions[i].seen = decisions[i].atValidation
NoPreemptedCommit == \A i \in 1..Len(decisions) : decisions[i].seen >= decisions[i].lastInterrupt
CancelCommitExclusive == cancelled \cap Consumed = {}
NoConcurrentDecision == Cardinality(claims) <= 1
NoSwallowedInput ==
    /\ pending = arrived \ (Consumed \cup cancelled) /\ cancelled \subseteq cancelScope
    /\ closed \subseteq Batches
    /\ (cancelScope \in Batches /\ ticket = {} => cancelScope \in closed)
EventuallyProgress == \A i \in Inputs : i \in arrived ~> i \in (Consumed \cup cancelled)
CancellationSettles == (ticket # {}) ~> (ticket = {})
====
