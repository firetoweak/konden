import type {Message} from "../src/ConversationRail";
import type {Topic} from "../src/features/conversation/topics";

// Small complete fixture histories for the composer and navigation scenarios.
export function conversationResponse(value:unknown,url="") {
  if (!value || typeof value!=="object" || !("messages" in value)) return Response.json(value);
  const {head,messages,titles,pins} = value as {
    head:string;messages:Record<string,Message>;titles?:Record<string,string>;pins?:string[];
  };
  const topics = new Map<string,Topic>();
  const pinnedSet = new Set(pins ?? []);
  const params = new URL(url,"http://localhost").searchParams;
  const rows=Object.values(messages);
  for (const m of rows) {
    const old=topics.get(m.topic);
    const title = titles?.[m.topic];
    topics.set(m.topic,{id:m.topic,user:messages[m.topic].user,tail:m.keepTail ? old!.tail : m.id,latest:m,
      prompt:m.user?m:old?.prompt??null,reply:m.user?old?.reply??null:{...m,files:[]},
      ...(title ? {title} : {}),
      ...(pinnedSet.has(m.topic) ? {pinned:true} : {})});
  }
  const pinnedList = (pins ?? []).map(id => topics.get(id)).filter((t): t is Topic => !!t);
  const unpinnedList = [...topics.values()]
    .filter(t => !pinnedSet.has(t.id))
    .sort((a,b) => b.latest.sequence - a.latest.sequence);
  if (params.get("index") === "topics") {
    const offset = Number(params.get("offset") ?? 0);
    const entries = unpinnedList.slice(offset, offset + 20);
    return Response.json({...value, entries, more: offset + 20 < unpinnedList.length});
  }
  if (params.get("index")) {
    const entries=rows.reverse().filter(m=>m.sequence>Number(params.get("since")) &&
      (!params.get("author") || m.user===(params.get("author")==="user")) &&
      m.text.includes(params.get("query")??"")).map(m=>({...m,files:[]}));
    return Response.json({...value,entries,more:false});
  }
  const active = messages[head]?.topic ?? null;
  const target = params.get("target") ?? rows.find(m=>m.sequence===Number(params.get("around")))?.id;
  const topic = target ? messages[target].topic : params.get("topic") ?? active;
  const latestUserTopic = Object.values(messages).filter(m=>m.user).at(-1)?.topic ?? null;
  const ancestors = new Set<string>();
  for (let id=topic && messages[topic]?.parent; id; id=messages[id].parent) ancestors.add(id);
  return Response.json({...value,sequence:rows.at(-1)?.sequence ?? 0,active,latestUserTopic,
    topics:[...pinnedList, ...unpinnedList.slice(0,5)],
    moreTopics:unpinnedList.length > 5,
    messages:Object.fromEntries(Object.entries(messages).filter(([,m])=>m.topic===topic || ancestors.has(m.id))),
    window:{topic,start:0,newer:false,info:topics.get(topic)}});
}
