import type {Message} from "../../ConversationRail";
import type {Summary, Topic} from "./topics";

type Messages = Record<string, Message>;
export type Directory = {
  sequence:number; active: string | null; head: string | null; topics: Topic[]; topicCount: number;
  links: Record<string,Summary>; turns: string[]; marks: string[]; markCount:number; userCount:number;
};
type Bounds = {topic:string|null; path:string|null; start:number; newer:boolean; info:Topic|null};
export type Page = {window: Bounds; messages: Messages; revision:number; space:string};
export type Delta = {delta:true; since:number; messages: Messages};
export type WindowData = Bounds & {messages:Messages; initialStart:number};
export type Windows = Record<string,WindowData>;

export function windowKey(topic?:string|null, path?:string|null) {
  return path ? "path."+path : "topic."+(topic ?? "");
}

// A source outside the page carries only the identity of a late reply. It must
// neither replace a loaded original nor introduce a second row for it.
function merge(old:Message|undefined, next:Message) {
  if (!old) return next;
  const updates = new Map(old.updates.map(row=>[row.sequence,row]));
  for (const row of next.updates) updates.set(row.sequence,row);
  const base = next.sourceOnly && !old.sourceOnly ? old : next;
  return {...base, saved:next.saved, bookmarkTitle:next.bookmarkTitle, updateCount:next.updateCount,
    updates:Array.from(updates.values()).sort((a,b)=>a.sequence-b.sequence)};
}

export function insertPage(windows:Windows, page:Page, direction?:"before"|"newer"):Windows {
  const {topic,path} = page.window;
  const key = windowKey(topic,path);
  const old = direction ? windows[key] : undefined;
  const messages = {...old?.messages};
  for (const m of Object.values(page.messages)) messages[m.id] = merge(messages[m.id],m);
  return {...windows,[key]:{...page.window,messages,initialStart:old?.initialStart ?? page.window.start,
    start:old && direction==="newer" ? old.start : page.window.start,
    newer:old && direction==="before" ? old.newer : page.window.newer}};
}

export function applyDelta(windows:Windows, delta:Delta):Windows {
  const result = {...windows};
  for (const [key,view] of Object.entries(windows)) {
    const changes = Object.values(delta.messages).filter(m=>m.topic===view.topic);
    if (!changes.length) continue;
    const messages = {...view.messages};
    for (const m of changes) {
      const old = messages[m.id];
      const append = !view.newer && (!view.path || !!old);
      const original = (old && !old.sourceOnly) || (append && m.sequence>delta.since && !view.path);
      const updates = m.updates.filter(u=>(append && u.sequence>delta.since) ||
        old?.updates.some(v=>v.sequence===u.sequence));
      if (!original && !updates.length && !old) continue;
      messages[m.id] = merge(old,{...m,sourceOnly:m.sourceOnly || !original,updates});
    }
    result[key] = {...view,messages};
  }
  return result;
}
