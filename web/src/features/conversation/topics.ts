import type {Message, TimedReply} from "../../ConversationRail";
import {splitQuote} from "./quote";

export type Summary = Pick<Message, "id" | "topic" | "sequence" | "at" | "text" | "user" | "bookmarkTitle" | "saved" | "parentText" | "updateCount">;

export type Topic = {
  id: string;
  title: string;
  user: boolean;
  tail: string;
  source: Summary;
  latest: TimedReply;
};

export function title(m: Summary) {
  if (m.bookmarkTitle) return m.bookmarkTitle;
  const original = (!m.user && m.parentText) || splitQuote(m.text).body;
  if (!m.saved) return original.slice(0, 60);
  const chars = Array.from(original.trim().slice(0, 22));
  return chars.length > 10 ? chars.slice(0, 9).join("") + "…" : chars.join("");
}

// Display order is independent of both the originating turn and the next reply target.
export function timeline(path: Message[]) {
  const rows: {message: Message; pathIndex: number; reply: TimedReply; count: number}[] = [];
  path.forEach((message,pathIndex)=>{
    if (!message.sourceOnly) rows.push({message,pathIndex,reply:message,count:0});
    message.updates.forEach((reply,i)=>rows.push({message,pathIndex,reply,count:reply.ordinal ?? i+1}));
  });
  return rows.sort((a,b)=>a.reply.sequence-b.reply.sequence);
}

export type SpeechTurn = {speaker: "user" | "bot"; text: string};

export function recentTranscript(rows: ReturnType<typeof timeline> | SpeechTurn[], through?: number, draft = "") {
  const turns: SpeechTurn[] = [];
  let remaining = 500;
  function append(speaker: SpeechTurn["speaker"], text: string, limit: number) {
    const tail = Array.from(text.slice(-2 * limit)).slice(-limit);
    if (tail.length) turns.push({speaker, text: tail.join("")});
    remaining -= tail.length;
  }
  append("user", draft, 100);
  for (let i = rows.length - 1; i >= 0 && remaining > 0; i--) {
    const row = rows[i];
    if ("speaker" in row) {
      append(row.speaker,row.text,remaining);
      continue;
    }
    const {message,reply,count} = row;
    if ((through !== undefined && reply.sequence > through) || !reply.text) continue;
    const user = message.user && !count;
    append(user ? "user" : "bot", user ? splitQuote(reply.text).body : reply.text, remaining);
  }
  return turns.reverse();
}
