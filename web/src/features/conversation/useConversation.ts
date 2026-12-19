import {useCallback, useEffect, useRef, useState} from "react";
import type {AgentActivity} from "../../AgentActivity";
import type {Interactions} from "../../Interactions";
import {request} from "../../request";
import {applyDelta, insertPage, windowKey, type Windows, type Directory, type Page, type Delta} from "./pages";

type InboxItem = {
  id: string; source: string; fact_type: string; summary: string;
  created_at: string; deadline_at: string | null;
};

type Status = Interactions & {
  modelSettings?:boolean;
  agents?: AgentActivity[];
  inbox?: InboxItem[];
  space: string; revision: number; busy: boolean; failure?: string;
};

export type Snapshot = Status & Directory & {
  firstVisit?: boolean;
  note?: {id: string; text: string; at: string} | null;
  windows:Windows;
};

export type Load = (params:Record<string,string>, signal:AbortSignal, direction?:"before"|"newer")=>Promise<Page|undefined>;

export function useConversation() {
  const [data, setData] = useState<Snapshot>();
  const [offline, setOffline] = useState(false);
  const reading = useRef<string|null>(null);
  const typingAt = useRef(0);
  const noteTyping = useCallback(() => { typingAt.current = Date.now(); }, []);
  type Read = Status & Directory & (Page | Delta);
  const cursorRef = useRef<Pick<Status,"space"|"revision"> | undefined>(undefined);
  function update(next: Read | Status) {
    cursorRef.current = {space:next.space,revision:next.revision};
    const pinned = reading.current;
    setData(old => {
      if (old && old.space === next.space && old.revision === next.revision) {
        if (old.busy === next.busy && old.failure === next.failure &&
            JSON.stringify(old.agents) === JSON.stringify(next.agents) &&
            JSON.stringify(old.inbox ?? []) === JSON.stringify(next.inbox ?? []) &&
            JSON.stringify(old.approvals) === JSON.stringify(next.approvals) &&
            JSON.stringify(old.controls) === JSON.stringify(next.controls) &&
            JSON.stringify(old.questions) === JSON.stringify(next.questions)) return old;
        return {...old,...next};
      }
      if (!("messages" in next)) return old;
      const windows = "delta" in next ? applyDelta(old!.windows,next) : insertPage({},next);
      const {messages, ...snapshot} = next;
      if (old && old.space === next.space && ("delta" in next || pinned)) {
        // A poll outside the delta limit returns a bounded tail. Keep the
        // reader's contiguous range and bridge any gap via normal newer reads.
        if (!("delta" in next) && pinned && old.windows[pinned]) {
          const view = old.windows[pinned];
          const latest = next.topics.find(t=>t.id===view.topic);
          const newer = view.newer || !latest || latest.latest.sequence > old.sequence;
          if (!windows[pinned] || view.newer || next.window.start > view.start)
            windows[pinned] = newer ? {...view,newer} : view;
        }
        if (pinned === windowKey(old.active)) snapshot.active = old.active;
        const topics = new Map(old.topics.map(t=>[t.id,t]));
        for (const topic of next.topics) topics.set(topic.id,topic);
        snapshot.topics = Array.from(topics.values());
      }
      return {...snapshot,windows};
    });
  }
  const load = useCallback(async (params:Record<string,string>, signal:AbortSignal, direction?:"before"|"newer") => {
    // Only polling advances the cursor. Retry a page overtaken by a revision.
    while (!signal.aborted) {
      const response = await request("conversation?"+new URLSearchParams(params),undefined,signal);
      const page:Page = await response.json();
      if (signal.aborted || page.space!==cursorRef.current?.space) return;
      if (page.revision < cursorRef.current.revision) continue;
      setData(old=>old && {...old, windows:insertPage(old.windows,page,direction)});
      return page;
    }
  },[]);
  useEffect(() => {
    let closed = false;
    let timer: number;
    const space = localStorage.getItem("konden.lastSpace");
    const saved = space && localStorage.getItem("konden.topic."+space);
    let cursor = space && saved ? "?"+new URLSearchParams({space,topic:saved}) : "";
    async function refresh() {
      // Keep one read in flight. Changes during this window share the next snapshot.
      let delay = 50;
      try {
        const typing = Date.now() - typingAt.current < 6000;
        const response = await request(
          "conversation" + cursor, undefined, undefined,
          typing ? {"X-Konden-Typing": "1"} : undefined,
        );
        const next: Read | Status = await response.json();
        if (closed) return;
        if ("messages" in next) localStorage.setItem("konden.lastSpace",next.space);
        update(next);
        setOffline(false);
        cursor = "?" + new URLSearchParams({space: next.space, after: String(next.revision)});
      } catch {
        delay = 2000;
        if (!closed) setOffline(true);
      }
      if (!closed) timer = window.setTimeout(refresh, delay);
    }
    void refresh();
    return () => { closed = true; clearTimeout(timer); };
  }, []);
  return {data,offline,load,noteTyping,reading};
}
