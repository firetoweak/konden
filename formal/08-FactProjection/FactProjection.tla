---- MODULE FactProjection ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANTS MaxFacts, MaxSnapshots, MaxWrites
VARIABLES journal, state, cache, discarded, current, writes, snapshots, delivered, aborted, cursor, pages
vars == <<journal, state, cache, discarded, current, writes, snapshots, delivered, aborted, cursor, pages>>

\* A history query independent of the incremental transition below.
Last(j, kind) ==
    LET indices == {0} \cup {i \in 1..Len(j) : j[i].kind = kind}
    IN CHOOSE i \in indices : \A k \in indices : k <= i
Replay(j) ==
    LET reset == Last(j, "reset")
        seen == Last(j, "observe")
    IN [count |-> Cardinality({i \in (reset+1)..Len(j) : j[i].kind = "add"}),
        memory |-> IF seen = 0 THEN "unseen" ELSE j[seen].value]
Apply(s, e) ==
    CASE e.kind = "add" -> [s EXCEPT !.count = @ + 1]
      [] e.kind = "reset" -> [s EXCEPT !.count = 0]
      [] e.kind = "observe" -> [s EXCEPT !.memory = e.value]
Snapshot == [rev |-> Len(journal), data |-> state]
RECURSIVE Extend(_, _)
Extend(s, suffix) == IF suffix = <<>> THEN s ELSE Extend(Apply(s, Head(suffix)), Tail(suffix))
Restored == IF cache = {} THEN Replay(journal)
            ELSE LET prefix == CHOOSE p \in cache : TRUE
                 IN Extend(prefix.data, SubSeq(journal, prefix.rev + 1, Len(journal)))

Init == /\ journal = <<>> /\ state = [count |-> 0, memory |-> "unseen"]
        /\ current = "v0" /\ writes = <<current>> /\ cache = {} /\ discarded = FALSE
        /\ snapshots = <<>> /\ delivered = {} /\ aborted = {} /\ cursor = 0 /\ pages = {}
Commit(kind) ==
    /\ Len(journal) < MaxFacts
    /\ LET e == [kind |-> kind, value |-> IF kind = "observe" THEN current ELSE "none"]
       IN /\ journal' = Append(journal, e) /\ state' = Apply(state, e)
    /\ UNCHANGED <<cache, discarded, current, writes, snapshots, delivered, aborted, cursor, pages>>
WriteCurrent ==
    /\ Len(writes) <= MaxWrites
    /\ current' = IF Len(writes) = 1 THEN "v1" ELSE "deleted"
    /\ writes' = Append(writes, current')
    /\ UNCHANGED <<journal, state, cache, discarded, snapshots, delivered, aborted, cursor, pages>>
SavePrefix ==
    /\ cache' = {Snapshot}
    /\ UNCHANGED <<journal, state, discarded, current, writes, snapshots, delivered, aborted, cursor, pages>>
Discard ==
    /\ cache # {} /\ ~discarded /\ discarded' = TRUE /\ cache' = {}
    /\ UNCHANGED <<journal, state, current, writes, snapshots, delivered, aborted, cursor, pages>>
Rebuild ==
    /\ state' = Restored
    /\ UNCHANGED <<journal, cache, discarded, current, writes, snapshots, delivered, aborted, cursor, pages>>

\* One live poll. An aborted response is a stutter, even after a fresh read.
\* Independent history pages may race the poll.
Polls == {i \in 1..Len(snapshots) : snapshots[i].poll}
LivePolls == Polls \ (delivered \cup aborted)
AbortPoll ==
    /\ LivePolls # {}
    /\ aborted' = aborted \cup LivePolls
    /\ UNCHANGED <<journal, state, cache, discarded, current, writes, snapshots, delivered, cursor, pages>>
Capture(poll) ==
    /\ Len(snapshots) < MaxSnapshots
    /\ poll => LivePolls = {}
    /\ snapshots' = Append(snapshots, [rev |-> Len(journal), poll |-> poll])
    /\ UNCHANGED <<journal, state, cache, discarded, current, writes, delivered, aborted, cursor, pages>>
Deliver(i) ==
    /\ i \notin aborted
    /\ i \notin delivered /\ delivered' = delivered \cup {i}
    /\ LET response == snapshots[i]
       IN /\ cursor' = IF response.poll THEN response.rev ELSE cursor
          /\ pages' = IF ~response.poll /\ response.rev >= cursor
                      THEN pages \cup {[rev |-> response.rev, atRead |-> cursor]} ELSE pages
    /\ UNCHANGED <<journal, state, cache, discarded, current, writes, snapshots, aborted>>

Next == \/ \E k \in {"add", "reset", "observe"} : Commit(k)
        \/ WriteCurrent \/ SavePrefix \/ Discard \/ Rebuild
        \/ AbortPoll
        \/ \E poll \in BOOLEAN : Capture(poll)
        \/ \E i \in 1..Len(snapshots) : Deliver(i)
Spec == Init /\ [][Next]_vars
ReplayDeterministic == state = Replay(journal)
AbortedPollIgnored == aborted \cap delivered = {}
MonotonicProjection ==
    /\ cursor \in ({0} \cup {snapshots[i].rev : i \in Polls \cap delivered})
    /\ \A i \in Polls \cap delivered : cursor >= snapshots[i].rev
NoStalePage == \A page \in pages : page.rev >= page.atRead
NoReverseRecovery == current = writes[Len(writes)]
CacheDiscardable == Restored = Replay(journal)
AppendOnly == [][Len(journal') >= Len(journal) /\ SubSeq(journal', 1, Len(journal)) = journal]_vars
====
