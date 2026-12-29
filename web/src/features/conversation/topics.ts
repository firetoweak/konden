import {splitQuote} from "./quote";
import type {Message, TimedReply} from "../../ConversationRail";
export type Summary = Pick<Message, "id" | "topic" | "sequence" | "at" | "text" | "user"> & {files:string[]};

export type Topic = {
  id: string;
  user: boolean;
  tail: string;
  latest: TimedReply;
  prompt: TimedReply | null;
  reply: Summary | null;
};

export type SpeechTurn = {speaker: "user" | "bot"; text: string};

export function recentTranscript(rows: Message[] | SpeechTurn[], through?: number, draft = "") {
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
    if ((through !== undefined && row.sequence > through) || !row.text) continue;
    const user = row.user;
    append(user ? "user" : "bot", user ? splitQuote(row.text).body : row.text, remaining);
  }
  return turns.reverse();
}
