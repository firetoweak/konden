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
  title?: string;
  pinned?: boolean;
};

export type SpeechTurn = {speaker: "user" | "bot"; text: string};

export function recentTranscript(rows: Message[] | SpeechTurn[]) {
  const turns: SpeechTurn[] = [];
  let remaining = 500;
  function append(speaker: SpeechTurn["speaker"], text: string) {
    const tail = Array.from(text.slice(-2 * remaining)).slice(-remaining);
    if (tail.length) turns.push({speaker, text: tail.join("")});
    remaining -= tail.length;
  }
  for (let i = rows.length - 1; i >= 0 && remaining > 0; i--) {
    const row = rows[i];
    if ("speaker" in row) {
      append(row.speaker, row.text);
      continue;
    }
    if (!row.text) continue;
    const user = row.user;
    append(user ? "user" : "bot", user ? splitQuote(row.text).body : row.text);
  }
  return turns.reverse();
}
