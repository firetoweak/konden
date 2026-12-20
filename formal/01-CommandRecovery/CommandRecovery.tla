---- MODULE CommandRecovery ----
EXTENDS Naturals, Sequences, FiniteSets
CONSTANT Commands
VARIABLES journal, generation, crashed, evidence
vars == <<journal, generation, crashed, evidence>>

Indices(kind, c) == {i \in 1..Len(journal) : journal[i].kind = kind /\ journal[i].cmd = c}
Started(c) == Indices("start", c) # {}
Finished(c) == Indices("outcome", c) # {}
Orphan(c) == Indices("orphan", c) # {}
Settled(c) == Finished(c) \/ Orphan(c)
Entry(kind, c, writer, value) ==
    [kind |-> kind, cmd |-> c, writer |-> writer, epoch |-> generation, value |-> value]

Init == /\ journal = <<>> /\ generation = 1 /\ crashed = FALSE
        /\ evidence = [c \in Commands |-> "unknown"]

WriterActive == generation = 2 \/ ~crashed

StepCommit ==
    /\ journal = <<>> /\ WriterActive
    /\ journal' = <<Entry("step", "group", generation, "issued")>>
    /\ UNCHANGED <<generation, crashed, evidence>>

Dispatch(c) ==
    /\ Len(journal) > 0 /\ ~Started(c) /\ WriterActive
    /\ journal' = Append(journal, Entry("start", c, generation, "attempt"))
    /\ UNCHANGED <<generation, crashed, evidence>>

Observe(c, value) ==
    /\ WriterActive /\ Started(c) /\ ~Settled(c) /\ evidence[c] = "unknown"
    /\ evidence' = [evidence EXCEPT ![c] = value]
    /\ UNCHANGED <<journal, generation, crashed>>

Complete(c, w) ==
    /\ \E i \in Indices("start", c) : journal[i].writer = w
    /\ w = generation /\ WriterActive /\ ~Finished(c)
    /\ evidence[c] # "unknown"
    /\ journal' = Append(journal, Entry("outcome", c, w, evidence[c]))
    /\ UNCHANGED <<generation, crashed, evidence>>

Crash == /\ generation = 1 /\ ~crashed /\ crashed' = TRUE
         /\ UNCHANGED <<journal, generation, evidence>>
PendingStarts == SelectSeq(journal, LAMBDA e : e.kind = "start" /\ ~Settled(e.cmd))
Takeover ==
    /\ generation = 1 /\ crashed /\ generation' = 2
    /\ journal' = journal \o [i \in 1..Len(PendingStarts) |->
        [kind |-> "orphan", cmd |-> PendingStarts[i].cmd, writer |-> 2, epoch |-> 2, value |-> "unknown"]]
    /\ UNCHANGED <<crashed, evidence>>

Progress == \/ StepCommit \/ Takeover
            \/ \E c \in Commands :
                \/ Dispatch(c)
                \/ \E v \in {"ok", "failed"} : Observe(c, v)
                \/ \E w \in 1..2 : Complete(c, w)
Next == Progress \/ Crash
Spec == Init /\ [][Next]_vars /\ WF_vars(Progress)

TakeoverSettlesBatch == generation = 2 => \A c \in Commands :
    (\E i \in Indices("start", c) : journal[i].writer = 1) => Settled(c)
NoDuplicateAttempt == \A c \in Commands : Cardinality(Indices("start", c)) <= 1
NoDoubleTerminal == \A c \in Commands : Cardinality(Indices("outcome", c)) <= 1
UnknownStaysUnknown ==
    \A c \in Commands :
        /\ \A i \in Indices("orphan", c) : journal[i].value = "unknown"
        /\ \A i \in Indices("outcome", c) :
            journal[i].value = evidence[c] /\ evidence[c] # "unknown"
SingleWriter == \A i \in 1..Len(journal) : journal[i].writer = journal[i].epoch
NoBlindRetry == \A c \in Commands : \A i \in Indices("orphan", c), j \in Indices("start", c) : j < i
EventuallyResolved == \A c \in Commands : Started(c) ~> Settled(c)
====
