import type {Message} from "../src/ConversationRail";
import type {Topic} from "../src/features/conversation/topics";

// Small complete fixture histories for the composer and navigation scenarios.
export function conversationResponse(value:unknown,url="") {
  if (!value || typeof value!=="object" || !("messages" in value)) return Response.json(value);
  const {head,messages,marks} = value as {head:string;messages:Record<string,Message>;marks:string[]};
  const topics = new Map<string,Topic>();
  const params = new URL(url,"http://localhost").searchParams;
  const links = Object.fromEntries(Object.values(messages).map(m=>{
    const root = messages[m.topic];
    const source = {...m,saved:marks.includes(m.id),parentText:m.parent && messages[m.parent]?.text};
    const old = topics.get(m.topic);
    topics.set(m.topic,{id:m.topic,title:root.bookmarkTitle || root.text,
      user:root.user,tail:m.keepTail ? old!.tail : m.id,latest:m,source:m.user && old ? old.source : source});
    return [m.id,source];
  }));
  if (params.get("index")) {
    const entries = marks.map(id=>({...links[id],replies:[]})).filter(m=>
      [m.text,m.parentText,m.bookmarkTitle].some(t=>t?.includes(params.get("query"))));
    return Response.json({...value,entries,more:false});
  }
  const active = messages[head]?.topic ?? null;
  const target = params.get("target");
  const topic = target ? messages[target].topic : params.get("topic") ?? active;
  const latestUserTopic = Object.values(messages).filter(m=>m.user).at(-1)?.topic ?? null;
  const path = topic && messages[topic]?.topic !== topic ? topic : null;
  if (path && !topics.has(path)) {
    const m = links[path];
    topics.set(path,{id:path,title:m.bookmarkTitle || m.text,user:m.user,tail:path,latest:m,source:m});
  }
  const ancestors = new Set<string>();
  for (let id=path; id; id=messages[id].parent) ancestors.add(id);
  const turns = Object.keys(links).filter(k=>links[k].user).reverse();
  return Response.json({...value,sequence:Object.values(messages).at(-1)?.sequence ?? 0,active,latestUserTopic,topics:[...topics.values()],topicCount:topics.size,links,turns,
    userCount:turns.length,marks:marks.slice(0,6),markCount:marks.length,
    messages:Object.fromEntries(Object.entries(links).filter(([,m])=>m.topic===topic || ancestors.has(m.id))),
    window:{topic,start:0,newer:false,info:topics.get(topic)}});
}
