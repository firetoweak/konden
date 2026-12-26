import type {Message} from "../../ConversationRail";
import type {Summary, Topic} from "./topics";

type Messages = Record<string, Message>;
export type Directory = {
  sequence:number; active: string | null; latestUserTopic: string | null; head: string | null; topics: Topic[];
  links: Record<string,Summary>; marks: string[]; markCount:number;
};
type Bounds = {topic:string|null; start:number; newer:boolean; info:Topic|null};
export type Page = {window: Bounds; messages: Messages; revision:number; space:string};
export type Delta = {delta:true; since:number; messages: Messages};
export type WindowData = Bounds & {messages:Messages; initialStart:number};
export type Windows = Record<string,WindowData>;

export function windowKey(topic?:string|null) {
  return "topic."+(topic ?? "");
}

export function insertPage(windows:Windows, page:Page, direction?:"before"|"newer"):Windows {
  const {topic} = page.window;
  const key = windowKey(topic);
  const old = direction ? windows[key] : undefined;
  const messages = {...old?.messages,...page.messages};
  return {...windows,[key]:{...page.window,messages,initialStart:old?.initialStart ?? page.window.start,
    start:old && direction==="newer" ? old.start : page.window.start,
    newer:old && direction==="before" ? old.newer : page.window.newer}};
}

export function applyDelta(windows:Windows, delta:Delta):Windows {
  const result = {...windows};
  for (const [key,view] of Object.entries(windows)) {
    const changes = Object.values(delta.messages).filter(m=>view.messages[m.id] || m.topic===view.topic);
    if (!changes.length) continue;
    const messages = {...view.messages};
    for (const m of changes) {
      // Historical windows only receive edits to loaded messages.
      if (messages[m.id] || (!view.newer && m.sequence > delta.since)) {
        messages[m.id] = m;
      }
    }
    result[key] = {...view,messages};
  }
  return result;
}
