import {excerpt, type Message, type TimedReply} from "../../ConversationRail";
import {splitQuote} from "./quote";

export type Topic = {
  id: string;
  title: string;
  messages: Message[];
  latest: TimedReply;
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
      topic = {id, title, messages: [], latest: message};
      topics.set(id, topic);
    }
    topic.messages.push(message);
    const last = message.updates.at(-1) ?? message;
    if (last.sequence > topic.latest.sequence) topic.latest = last;
  }
  return topics;
}

// Display order is independent of both the originating turn and the next reply target.
export function timeline(path: Message[]) {
  const rows: {message: Message; pathIndex: number; reply: TimedReply; count: number}[] = [];
  path.forEach((message,pathIndex)=>{
    rows.push({message,pathIndex,reply:message,count:0});
    message.updates.forEach((reply,i)=>rows.push({message,pathIndex,reply,count:i+1}));
  });
  return rows.sort((a,b)=>a.reply.sequence-b.reply.sequence);
}

export type SpeechTurn = {speaker: "user" | "bot"; text: string};

export function recentTranscript(rows: ReturnType<typeof timeline>, through?: number, draft = "") {
  const turns: SpeechTurn[] = [];
  let remaining = 500;
  function append(speaker: SpeechTurn["speaker"], text: string, limit: number) {
    const tail = Array.from(text.slice(-2 * limit)).slice(-limit);
    if (tail.length) turns.push({speaker, text: tail.join("")});
    remaining -= tail.length;
  }
  append("user", draft, 100);
  for (let i = rows.length - 1; i >= 0 && remaining > 0; i--) {
    const {message, reply, count} = rows[i];
    if ((through !== undefined && reply.sequence > through) || !reply.text) continue;
    const user = message.user && !count;
    append(user ? "user" : "bot", user ? splitQuote(reply.text).body : reply.text, remaining);
  }
  return turns.reverse();
}
