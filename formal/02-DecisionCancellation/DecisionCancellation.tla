---- MODULE DecisionCancellation ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANTS Inputs, Workers
VARIABLES interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack
vars == <<interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Batches == {decisions[i].batch : i \in 1..Len(decisions)}
Consumed == UNION Batches
Position == Cardinality(arrived) + Len(decisions) + Cardinality(cancelled)

Init ==
    /\ interrupt = 0
    /\ arrived = {} /\ pending = {} /\ prep = {} /\ claims = {} /\ decisions = <<>>
    /\ validated = FALSE /\ atValidation = 0
    /\ cancelled = {} /\ closed = {} /\ ticket = {} /\ cancelScope = {} /\ rolledBack = FALSE

Arrive(i, urgent) ==
    /\ i \notin arrived /\ arrived' = arrived \cup {i} /\ pending' = pending \cup {i}
    /\ claims' = IF urgent THEN {} ELSE claims
    /\ interrupt' = IF urgent THEN Position + 1 ELSE interrupt
    /\ UNCHANGED <<prep, validated, atValidation, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>

Prepare(w) ==
    /\ prep = {} /\ pending # {}
    /\ prep' = {[worker |-> w, batch |-> pending, seen |-> Position]}
    /\ UNCHANGED <<interrupt, arrived, pending, validated, atValidation, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Validate(p) ==
    /\ ~validated /\ p.seen = Position /\ p.batch \subseteq pending
    /\ validated' = TRUE /\ atValidation' = Position
    /\ UNCHANGED <<interrupt, arrived, pending, prep, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Acquire(p) ==
    /\ validated /\ p.seen >= interrupt /\ claims = {} /\ p.batch \subseteq pending
    /\ ticket \cap p.batch = {} \/ ticket = p.batch
    /\ claims' = claims \cup {[worker |-> p.worker, batch |-> p.batch, seen |-> p.seen,
                              atValidation |-> atValidation, atClaim |-> Position]}
    /\ prep' = {} /\ validated' = FALSE /\ atValidation' = 0
    /\ UNCHANGED <<interrupt, arrived, pending, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>
Discard(p) ==
    /\ p.seen < interrupt \/ (~validated /\ p.seen # Position) \/ ~(p.batch \subseteq pending)
    /\ prep' = {} /\ validated' = FALSE /\ atValidation' = 0
    /\ UNCHANGED <<interrupt, arrived, pending, claims, decisions, cancelled, closed, ticket, cancelScope, rolledBack>>

Commit(f) ==
    /\ f.batch \cap Consumed = {} /\ f.batch \cap cancelled = {}
    /\ decisions' = Append(decisions, [batch |-> f.batch, seen |-> f.seen, atValidation |-> f.atValidation,
                                    lastInterrupt |-> interrupt]) /\ pending' = pending \ f.batch /\ claims' = claims \ {f}
    /\ UNCHANGED <<interrupt, arrived, prep, validated, atValidation, cancelled, closed, ticket, cancelScope, rolledBack>>
Release(f) ==
    /\ (f.batch \cap cancelled # {} \/ ~rolledBack)
    /\ rolledBack' = TRUE /\ claims' = claims \ {f}
    /\ UNCHANGED <<interrupt, arrived, pending, prep, validated, atValidation, decisions, cancelled, closed, ticket, cancelScope>>

RequestCancel ==
    /\ cancelScope = {} /\ claims # {}
    /\ ticket' = (CHOOSE f \in claims : TRUE).batch /\ cancelScope' = ticket'
    /\ UNCHANGED <<interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, closed, rolledBack>>
CancelIdle ==
    /\ cancelScope = {} /\ claims = {} /\ pending # {}
    /\ cancelScope' = pending /\ cancelled' = cancelled \cup pending /\ pending' = {}
    /\ UNCHANGED <<interrupt, arrived, prep, validated, atValidation, claims, decisions, closed, ticket, rolledBack>>
Cancel ==
    /\ ticket # {} /\ ticket \subseteq pending
    /\ cancelled' = cancelled \cup ticket /\ pending' = pending \ ticket /\ ticket' = {}
    /\ UNCHANGED <<interrupt, arrived, prep, validated, atValidation, claims, decisions, closed, cancelScope, rolledBack>>
CloseContinuation ==
    /\ ticket # {} /\ ticket \in Batches /\ closed' = closed \cup {ticket} /\ ticket' = {}
    /\ UNCHANGED <<interrupt, arrived, pending, prep, validated, atValidation, claims, decisions, cancelled, cancelScope, rolledBack>>

Work == \/ \E w \in Workers : Prepare(w)
        \/ \E p \in prep : Validate(p) \/ Acquire(p) \/ Discard(p)
        \/ \E f \in claims : Commit(f) \/ Release(f)
        \/ Cancel \/ CloseContinuation
Next == Work \/ RequestCancel \/ CancelIdle \/ \E i \in Inputs, urgent \in BOOLEAN : Arrive(i, urgent)
Spec == Init /\ [][Next]_vars /\ WF_vars(Work)

AtMostOnceConsume == \A i \in 1..Len(decisions), j \in 1..Len(decisions) :
    i # j => decisions[i].batch \cap decisions[j].batch = {}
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
