"""Read the user's path without moving the Session's decision cursor."""

from konden.assistant.clarification import (
    ANSWER_SOURCE,
    DEADLINE_REACHED,
    QUESTION_SENT,
    question_text,
)
from konden.assistant.commands import COMMAND_FINISHED
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.external_execution import CATALOG as EXTERNAL_CATALOG
from konden.assistant.external_execution import SOURCE as EXTERNAL
from konden.automation.once import TIME_REACHED
from konden.automation.routines import ROUTINE_DUE
from konden.events.ingress import subscription_id
from konden.events.tool import SUBSCRIBE
from konden.events.types import EVENT_FACT
from konden.runtime import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    StepCommitted,
    UserMessageReceived,
)

BOOKMARK = "attention.bookmark"
BOOKMARK_TITLE = "attention.bookmark_title"
NOTE = "attention.note"


def conversation_id(topic_sequence):
    return f"C{topic_sequence}"


def _work_result(fact_type):
    return (
        fact_type in (COMMAND_FINISHED, TIME_REACHED, DEADLINE_REACHED, ROUTINE_DUE)
        or (fact_type.startswith(EXTERNAL + ".") and fact_type != EXTERNAL_CATALOG)
    )


def _primary_trigger(step, users):
    # An urgent report can interrupt a user turn without taking its topic.
    ids = step.trigger_event_ids
    return next((key for key in reversed(ids) if key in users), ids[-1])


def originating_command(events, command_id):
    """Follow a worker's actual trigger, including later mail to a sleeping worker."""
    users = set()
    sources = {}
    issued = {}
    for event in events:
        payload = event.payload
        if isinstance(payload, DomainFactCommitted) and payload.fact_type in ("session.message", "session.delegated"):
            sources[event.event_id] = event.causation_id or event.delivery.delivery_id
        elif isinstance(payload, DomainFactCommitted) and _work_result(payload.fact_type):
            sources[event.event_id] = issued.get(event.causation_id)
        elif isinstance(payload, UserMessageReceived):
            users.add(event.event_id)
            if event.delivery and event.delivery.source == ANSWER_SOURCE:
                sources[event.event_id] = issued.get(event.delivery.delivery_id)
        elif isinstance(payload, CommandOutcomeReceived):
            sources[event.event_id] = issued.get(payload.command_id)
        elif isinstance(payload, StepCommitted):
            source = sources.get(_primary_trigger(payload.step, users))
            for command in payload.step.commands:
                if command.command_id == command_id:
                    return source
                issued[command.command_id] = source
    return None


class ConversationProjection:
    """One per main session. Only append to a matching history and answer set."""

    def __init__(self):
        self.events = ()
        self.history = _History()

    def update(self, events):
        if events is self.events:
            return
        history = self.history
        if events[:len(self.events)] != self.events:
            history = _History()
            self.events = ()
        additions = events[len(self.events):]
        # Do not retain a partial update if projecting a malformed event fails.
        self.events = ()
        self.history = _History()
        history.apply(additions)
        self.events = events
        self.history = history


class _History:
    def __init__(self):
        self.questions = {}
        self.question_texts = {}
        self.inbox_questions = {}
        self.edits = {}
        self.rows = {}
        self.by_topic = {}
        self.topic_tails = {}
        self.last_reply = {}
        self.latest_user_topic = None

        self.messages = {}
        self.marks = {}
        self.title_sources = {}
        self.users = set()
        self.owners = {}
        self.commands = {}
        self.subscriptions = {}
        self.tails = {}
        self.head = None
        self.note = None

    def question_reference(self, question_id):
        _, owner, _ = self.questions[question_id]
        ref = {"question_id": question_id}
        if owner is not None and self.messages[owner]["user"]:
            ref["reply_to"] = self.messages[owner]["sequence"]
        return ref

    def question_text(self, question_id):
        return self.question_texts[question_id]

    def is_inbox_answer(self, event):
        return bool(
            event.delivery
            and event.delivery.source == ANSWER_SOURCE
            and event.delivery.delivery_id in self.inbox_questions
        )

    def _row(self, message):
        sequence = message["sequence"]
        self.rows[sequence] = message
        topic = message["topic"]
        # Insertion order is the recent-topic directory, including late replies.
        sequences = self.by_topic.pop(topic, [])
        sequences.append(sequence)
        self.by_topic[topic] = sequences
        if not message["user"]:
            self.last_reply[topic] = message["id"]

    def apply(self, events):
        questions = self.questions
        messages = self.messages
        marks = self.marks
        owners = self.owners
        commands = self.commands
        subscriptions = self.subscriptions
        tails = self.tails
        head = self.head
        note = self.note
        for event in events:
            payload = event.payload
            key = event.event_id
            if isinstance(payload, StepCommitted):
                owner = owners.get(_primary_trigger(payload.step, self.users), head)
                for command in payload.step.commands:
                    commands[command.command_id] = owner
                    if command.effect.name == SUBSCRIBE:
                        subscriptions[subscription_id(event.session_id, command.command_id)] = owner
                continue
            if isinstance(payload, CommandOutcomeReceived):
                owners[key] = commands.get(payload.command_id, head)
                continue
            attachments = []
            question = {}
            inbox_quote = {}
            keep_tail = False
            if isinstance(payload, UserMessageReceived):
                self.users.add(key)
                if event.delivery and event.delivery.source == ANSWER_SOURCE:
                    ref = event.delivery.delivery_id
                    card, owner, sequence = questions[ref]
                    card["answer"] = payload.content
                    if card.get("in_inbox"):
                        # An answered inbox item starts its own conversation topic quoting the item.
                        topic = key
                        parent = None
                        owners[key] = key
                        tails[key] = head = key
                        questions[ref] = (card, key, event.sequence)
                        text = payload.content
                        user = True
                        inbox_quote = {"inboxQuote": dict(self.inbox_questions[ref])}
                    else:
                        # A late answer belongs with the card even when the user has changed topics.
                        owners[key] = owner
                        self.edits[sequence] = event.sequence
                        continue
                else:
                    anchor = event.causation_id
                    if payload.new_conversation or (self.latest_user_topic is None and not anchor):
                        topic = key
                        parent = None if payload.new_conversation else head
                        marks[key] = event.sequence
                    else:
                        topic = anchor or messages[head]["topic"]
                        parent = self.topic_tails.get(topic, topic)
                    owners[key] = key
                    tails[key] = head = key
                    text = payload.content
                    user = True
            elif isinstance(payload, DomainFactCommitted):
                data = payload.data
                if _work_result(payload.fact_type):
                    owners[key] = commands.get(event.causation_id, head)
                    continue
                if payload.fact_type == EVENT_FACT:
                    # A single delivery may match subscriptions from unrelated exchanges.
                    origins = {subscriptions.get(item["subscription_id"]) for item in data["subscriptions"]}
                    if len(origins) == 1 and None not in origins:
                        owners[key] = origins.pop()
                    continue
                if payload.fact_type == NOTE:
                    note = ({"id": key, "at": event.occurred_at.isoformat(), "text": data["text"]}
                            if data["text"] else None)
                    continue
                if payload.fact_type == BOOKMARK:
                    target = data["message"]
                    self.edits[messages[target]["sequence"]] = event.sequence
                    if data["saved"]:
                        marks.setdefault(target, event.sequence)
                        self.title_sources.setdefault(target, event.sequence)
                    else:
                        marks.pop(target, None)
                        self.title_sources.pop(target, None)
                        messages[target].pop("bookmarkTitle", None)
                    continue
                if payload.fact_type == BOOKMARK_TITLE:
                    target = data["message"]
                    if self.title_sources.get(target) == data["created"]:
                        self.edits[messages[target]["sequence"]] = event.sequence
                        messages[target]["bookmarkTitle"] = data["title"]
                    continue
                if payload.fact_type in ("session.message", "session.failure"):
                    cause = event.causation_id or data["sender"].split("/")[1]
                    owners[key] = commands.get(cause, head)
                    continue
                if payload.fact_type not in (USER_MESSAGE_SENT, QUESTION_SENT):
                    continue
                if payload.fact_type == QUESTION_SENT:
                    ref = event.delivery.delivery_id
                    self.question_texts[ref] = question_text(event)
                    if data.get("in_inbox"):
                        card = {"owner": event.session_id, "id": ref, "in_inbox": True}
                        questions[ref] = card, None, None
                        self.inbox_questions[ref] = {
                            "id": ref, "title": data.get("title"), "text": data["question"],
                        }
                        continue
                command = event.causation_id or event.delivery.delivery_id
                if "reply_to" in data:
                    commands[command] = self.rows[data["reply_to"]]["id"]
                owner = commands.get(command, head)
                parent = tails.get(owner, owner)
                text = self.question_texts[event.delivery.delivery_id] if payload.fact_type == QUESTION_SENT else data["text"]
                if payload.fact_type == QUESTION_SENT:
                    ref = event.delivery.delivery_id
                    card = {"owner": event.session_id, "id": ref}
                    questions[ref] = card, owner, event.sequence
                    question = {"question": card}
                if payload.fact_type == USER_MESSAGE_SENT and "attachment" in data:
                    attachments.append(dict(data["attachment"]))
                # Every delivery has its own address. A reply to an older turn
                # stays in its topic without taking over the next user input.
                keep_tail = parent is not None and parent != head
                if not keep_tail:
                    tails[owner] = head = key
                owners[key] = owner
                topic = messages[parent]["topic"] if parent else key
                user = False
                if data.get("bookmark"):
                    marks.setdefault(key, event.sequence)
                    self.title_sources.setdefault(key, event.sequence)
            else:
                continue
            messages[key] = {
                "topic": topic, "sequence": event.sequence,
                "id": key, "parent": parent, "text": text, "user": user,
                "at": event.occurred_at.isoformat(), "keepTail": keep_tail, "attachments": attachments,
                **question, **inbox_quote,
            }
            self._row(messages[key])
            if not keep_tail:
                self.topic_tails[messages[key]["topic"]] = key
            if user:
                self.latest_user_topic = topic
        self.head = head
        self.note = note
