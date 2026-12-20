---- MODULE ToolPairing ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANTS Calls, Relevant
VARIABLES stop, sent, partial, arrivals, answers, wakes, resting
vars == <<stop, sent, partial, arrivals, answers, wakes, resting>>
Paired == {r.call : r \in answers}
Arrived == {arrivals[i].call : i \in 1..Len(arrivals)}

Kinds == {"success", "failure", "unknown", "rejected"}
\* A rejection is a confirmed refusal, not an unknown or a generic failure.
Triggers(results) ==
    {i \in 1..Len(results) : results[i].call \in Relevant /\ (~resting \/ results[i].kind = "rejected")}
Last(indices) == CHOOSE i \in indices : \A j \in indices : j <= i

Init == /\ resting \in BOOLEAN /\ stop = {} /\ sent = FALSE /\ partial = {} /\ arrivals = <<>> /\ answers = {} /\ wakes = <<>>
DispatchGroup == /\ ~sent /\ sent' = TRUE /\ UNCHANGED <<stop, partial, arrivals, answers, wakes, resting>>
Output(c) ==
    /\ sent /\ c \notin (partial \cup Arrived) /\ partial' = partial \cup {c}
    /\ UNCHANGED <<stop, sent, arrivals, answers, wakes, resting>>
Receive(c, kind) ==
    /\ sent /\ c \notin Arrived
    /\ LET result == [call |-> c, kind |-> kind]
           results == Append(arrivals, result)
           triggers == Triggers(results)
           closes == c \in Relevant /\ Relevant \subseteq (Arrived \cup {c})
       IN /\ arrivals' = results
          /\ answers' = answers \cup {result}
          /\ wakes' = IF closes /\ triggers # {} /\ stop = {}
                      THEN Append(wakes, results[Last(triggers)].call) ELSE wakes
    /\ UNCHANGED <<stop, sent, partial, resting>>
Settle == \E c \in Calls, k \in Kinds : Receive(c, k)
Stop == /\ sent /\ stop = {} /\ stop' = {Len(wakes)}
        /\ UNCHANGED <<sent, partial, arrivals, answers, wakes, resting>>
Next == Stop \/ DispatchGroup \/ Settle \/ \E c \in Calls : Output(c)
Spec == Init /\ [][Next]_vars /\ WF_vars(Settle)

OneFollowUpPerGroup == Len(wakes) <= 1 /\ (Len(wakes) > 0 => Relevant \subseteq Arrived)
NoPartialAsTerminal ==
    /\ answers = {arrivals[i] : i \in 1..Len(arrivals)}
    /\ \A i \in 1..Len(arrivals) : arrivals[i].kind \in Kinds
ProtocolPairs == IF sent THEN answers \cup {[call |-> c, kind |-> "outstanding"] : c \in Calls \ Paired}
                 ELSE {}
EveryCallPaired ==
    /\ [](sent => {r.call : r \in ProtocolPairs} = Calls /\ Cardinality(ProtocolPairs) = Cardinality(Calls))
    /\ (sent ~> Paired = Calls)
NoWakeForIrrelevant == \A i \in 1..Len(wakes) : wakes[i] \in Relevant
NoWakeAfterStop == stop = {} \/ stop = {Len(wakes)}
WakeAfterGroup ==
    (stop = {} /\ sent /\ Relevant \subseteq Arrived /\
     (~resting \/ \E r \in answers : r.call \in Relevant /\ r.kind = "rejected"))
    => Len(wakes) = 1
RestNeedsRefusal ==
    resting => \A i \in 1..Len(wakes) : [call |-> wakes[i], kind |-> "rejected"] \in answers
====
