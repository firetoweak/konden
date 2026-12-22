---- MODULE SingleContinuation ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANTS MaxWork, MaxInputs
VARIABLES steps, arrived, pending, inputs, frozen
vars == <<steps, arrived, pending, inputs, frozen>>

\* A step is one committed decision. Its index also names the work it issued.
Issued == {i \in 1..Len(steps) : steps[i].work}
Running == Issued \ arrived
SeenBefore(k) == UNION {steps[j].seen : j \in 1..(k - 1)}
Latest(S) == CHOOSE i \in S : \A j \in S : j <= i

\* A result continues the turn only when no other decision has shown or will show it.
Continues(i) ==
    /\ i \in arrived /\ ~pending
    /\ i \notin SeenBefore(Len(steps) + 1)
    /\ \A j \in Running : j < i

Init == steps = <<>> /\ arrived = {} /\ pending = TRUE /\ inputs = 1 /\ frozen = <<>>
\* New input is durable at once and withdraws a decision that has not committed.
Interject ==
    /\ inputs < MaxInputs /\ inputs' = inputs + 1 /\ pending' = TRUE /\ frozen' = <<>>
    /\ UNCHANGED <<steps, arrived>>
Arrive(i) ==
    /\ i \in Running /\ arrived' = arrived \cup {i}
    /\ UNCHANGED <<steps, pending, inputs, frozen>>
Freeze ==
    /\ frozen = <<>> /\ (pending \/ \E i \in arrived : Continues(i))
    /\ frozen' = <<[by |-> IF pending THEN "input" ELSE "result", seen |-> arrived]>>
    /\ UNCHANGED <<steps, arrived, pending, inputs>>
Commit(work) ==
    /\ frozen # <<>> /\ (work => Cardinality(Issued) < MaxWork)
    /\ steps' = Append(steps, [by |-> frozen[1].by, seen |-> frozen[1].seen, work |-> work])
    /\ pending' = FALSE /\ frozen' = <<>>
    /\ UNCHANGED <<arrived, inputs>>

Next == Interject \/ Freeze \/ (\E i \in Running : Arrive(i)) \/ (\E w \in BOOLEAN : Commit(w))
Spec == Init /\ [][Next]_vars /\ WF_vars(Freeze) /\ WF_vars(\E w \in BOOLEAN : Commit(w))
        /\ \A i \in 1..(2 * MaxWork + MaxInputs) : WF_vars(Arrive(i))

ContinuesFromLatestWork == \A k \in 1..Len(steps) :
    LET earlier == {i \in Issued : i < k}
    IN steps[k].by = "result" => Latest(earlier) \in steps[k].seen
ContinuesOnlyWithNews == \A k \in 1..Len(steps) :
    steps[k].by = "result" => steps[k].seen \ SeenBefore(k) # {}
EveryResultIsSeen == \A i \in 1..(2 * MaxWork + MaxInputs) :
    (i \in arrived) ~> (\E k \in 1..Len(steps) : i \in steps[k].seen)
====
