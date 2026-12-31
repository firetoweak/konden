import {useEffect, useMemo, useState, type RefObject} from "react";
import type {Message} from "../../ConversationRail";
import {request} from "../../request";
import type {Summary, Topic} from "./topics";

export async function historyPage(params:URLSearchParams, signal:AbortSignal):Promise<{
  entries:Summary[]; more:boolean; space:string;
}> {
  params.set("index","history");
  return (await request("conversation?"+params,undefined,signal)).json();
}

export async function topicsPage(offset:number, signal:AbortSignal):Promise<{
  entries:Topic[]; more:boolean; space:string;
}> {
  const params = new URLSearchParams({index:"topics", offset:String(offset)});
  return (await request("conversation?"+params,undefined,signal)).json();
}

const readCursor = (space:string) => "konden.readThrough."+space;

// The recent topics and the visible window can both miss a late reply.
function useReplies(space:string, baseline:number, sequence:number, unread:(m:Summary)=>boolean) {
  const [page,setPage] = useState<{through:number;pending:Summary[]}>({through:baseline,pending:[]});
  const [retry,setRetry] = useState(0);
  const [readError,setError] = useState("");
  useEffect(()=>{
    if (sequence<=page.through) return;
    const controller = new AbortController();
    const {signal} = controller;
    async function collect() {
      const batch = await replyRange(space, page.through, sequence, "", signal);
      if (!signal.aborted) {
        setPage({through:sequence,pending:[...batch,...page.pending].filter(unread)});
        setError("");
      }
    }
    void collect().catch(e=>{if (!signal.aborted) setError(String(e))});
    return ()=>controller.abort();
  },[space,sequence,page,unread,retry]);
  const replies = useMemo(()=>page.pending.filter(unread),[page,unread]);
  useEffect(()=>{
    // Never skip a gap when reopening a long-running conversation.
    const since = replies.length ? replies[replies.length-1].sequence-1 : page.through;
    localStorage.setItem(readCursor(space),String(since));
  },[space,page,replies]);
  return {replies,readError,retryRead:()=>setRetry(n=>n+1)};
}

export async function replyRange(space:string, since:number, through:number, query:string, signal:AbortSignal) {
  const entries:Summary[] = [];
  while (through>since) {
    const params = new URLSearchParams({author:"agent",since:String(since),through:String(through),query});
    const page = await historyPage(params,signal);
    if (signal.aborted || page.space!==space) return [];
    entries.push(...page.entries);
    if (!page.more) break;
    through = entries[entries.length-1].sequence-1;
  }
  return entries;
}

export function useUnreadMessages(space: string, viewport:RefObject<HTMLElement|null>, path:Message[],
                                  sequence:number, covered:boolean) {
  const key = (id: string) => "konden.read." + space + "." + id;
  const [baseline] = useState(()=>Number(localStorage.getItem(readCursor(space)) ?? sequence));
  const [version, refresh] = useState(0);
  useEffect(()=>{
    function onRead(e: StorageEvent) {
      if (e.key?.startsWith("konden.read."+space+".")) refresh(n=>n+1);
    }
    window.addEventListener("storage",onRead);
    return ()=>window.removeEventListener("storage",onRead);
  },[space]);
  const unread = useMemo(()=>{
    return (m: Pick<Summary,"id"|"sequence"|"user">) => !m.user && m.sequence > baseline && localStorage.getItem(key(m.id)) === null;
  },[space,baseline,version]);
  useEffect(() => {
    const root = viewport.current;
    if (covered || !root || !path.some(unread)) return;
    // A long reply may exceed the whole viewport. Observe its heading.
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting || entry.intersectionRatio < 0.9 || document.hidden) continue;
        const {unread: id} = (entry.target as HTMLElement).dataset;
        localStorage.setItem(key(id!), "1");
        observer.unobserve(entry.target);
        refresh(n => n + 1);
      }
    }, {root, threshold: 0.9});
    function observe() {
      observer.disconnect();
      if (!document.hidden) root?.querySelectorAll("[data-unread]").forEach(el => observer.observe(el));
    }
    observe();
    const changes = new MutationObserver(observe);
    changes.observe(root, {childList:true, subtree:true});
    document.addEventListener("visibilitychange", observe);
    return () => {
      changes.disconnect();
      observer.disconnect();
      document.removeEventListener("visibilitychange", observe);
    };
  }, [path, viewport, space, unread, covered]);
  const inbox = useReplies(space,baseline,sequence,unread);
  return {unread,...inbox};
}
