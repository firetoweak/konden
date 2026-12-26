import type {Message, TimedReply} from "../../ConversationRail";
import {workspaceLabel} from "../document/workspace";
import {splitQuote} from "./quote";

export type Summary = Pick<Message, "id" | "topic" | "sequence" | "at" | "text" | "user" | "bookmarkTitle" | "saved" | "parentText">;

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
  const text = (!m.user && m.parentText) || splitQuote(m.text).body;
  const original = workspaceLabel(text) || text;
  if (!m.saved) return original.slice(0, 60);
  const chars = Array.from(original.trim().slice(0, 22));
  return chars.length > 10 ? chars.slice(0, 9).join("") + "…" : chars.join("");
}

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
