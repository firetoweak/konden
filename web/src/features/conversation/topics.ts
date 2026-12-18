import {excerpt, type Message, type TimedReply} from "../../ConversationRail";
import {splitQuote} from "./quote";

export type Topic = {
  id: string;
  title: string;
  messages: Message[];
  latest: TimedReply;
  tail: string;
};

// A late reply changes the preview, never the parent of the next turn.
export function collectTopics(messages: Record<string, Message>) {
  const topics = new Map<string, Topic>();
  for (const message of Object.values(messages)) {
    const id = message.topic;
    let topic = topics.get(id);
    if (!topic) {
      const root = messages[id];
      const title = (root.topicAnchor && messages[root.topicAnchor].bookmarkTitle) || excerpt(root);
      topic = {id, title, messages: [], latest: message, tail: id};
      topics.set(id, topic);
    }
    topic.messages.push(message);
    topic.latest = message;
    if (!message.keepTail) topic.tail = message.id;
  }
  return topics;
}

export type SpeechTurn = {speaker: "user" | "bot"; text: string};

export function recentTranscript(rows: Message[], through?: number, draft = "") {
  const turns: SpeechTurn[] = [];
  let remaining = 500;
  function append(speaker: SpeechTurn["speaker"], text: string, limit: number) {
    const tail = Array.from(text.slice(-2 * limit)).slice(-limit);
    if (tail.length) turns.push({speaker, text: tail.join("")});
    remaining -= tail.length;
  }
  append("user", draft, 100);
  for (let i = rows.length - 1; i >= 0 && remaining > 0; i--) {
    const reply = rows[i];
    if ((through !== undefined && reply.sequence > through) || !reply.text) continue;
    const user = reply.user;
    append(user ? "user" : "bot", user ? splitQuote(reply.text).body : reply.text, remaining);
  }
  return turns.reverse();
}
