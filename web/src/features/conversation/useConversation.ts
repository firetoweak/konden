import {useCallback, useEffect, useRef, useState} from "react";
import type {AgentActivity} from "../../AgentActivity";
import type {Interactions} from "../../Interactions";
import {request} from "../../request";
import {applyDelta, insertPage, windowKey, type Windows, type Directory, type Page, type Delta} from "./pages";

type Status = Interactions & {
  modelSettings?:boolean;
  agents?: AgentActivity[];
  space: string; revision: number; directoryVersion?: number; busy: boolean; failure?: string;
  topics?: Directory["topics"];
  moreTopics?: boolean;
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
  const refreshTail = useRef<() => Promise<void>>(undefined);
  type Read = Status & Directory & (Page | Delta);
  const cursorRef = useRef<Pick<Status,"space"|"revision"> | undefined>(undefined);
  function update(next: Read | Status, follow = false) {
    cursorRef.current = {space:next.space,revision:next.revision};
    const pinned = follow ? null : reading.current;
    setData(old => {
      if (!follow && old && old.space === next.space && old.revision === next.revision) {
        if (old.busy === next.busy && old.failure === next.failure &&
            old.directoryVersion === next.directoryVersion &&
            !("topics" in next) &&
            JSON.stringify(old.agents) === JSON.stringify(next.agents) &&
            JSON.stringify(old.approvals) === JSON.stringify(next.approvals) &&
            JSON.stringify(old.controls) === JSON.stringify(next.controls) &&
            JSON.stringify(old.authorizations) === JSON.stringify(next.authorizations) &&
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
  const renameTopic = useCallback(async (id: string, title: string) => {
    const response = await request("topics/" + encodeURIComponent(id) + "/title", {title});
    const saved: {id: string; title: string | null} = await response.json();
    setData(old => {
      if (!old) return old;
      const apply = (topic: Directory["topics"][number]) => {
        if (topic.id !== saved.id) return topic;
        if (saved.title) return {...topic, title: saved.title};
        const rest = {...topic};
        delete rest.title;
        return rest;
      };
      const windows = Object.fromEntries(Object.entries(old.windows).map(([key, view]) =>
        [key, view.info?.id === saved.id ? {...view, info: apply(view.info)} : view],
      ));
      return {...old, topics: old.topics.map(apply), windows};
    });
    return saved;
  }, []);
  const pinTopic = useCallback(async (id: string, pinned: boolean) => {
    const response = await request("topics/" + encodeURIComponent(id) + "/pin", {pinned});
    const saved: {
      id: string; pinned: boolean; directoryVersion?: number;
      topics?: Directory["topics"]; moreTopics?: boolean;
    } = await response.json();
    setData(old => {
      if (!old) return old;
      const nextTopics = saved.topics ?? old.topics;
      const byId = new Map(nextTopics.map(t => [t.id, t]));
      const windows = Object.fromEntries(Object.entries(old.windows).map(([key, view]) =>
        [key, view.info && byId.has(view.info.id) ? {...view, info: byId.get(view.info.id)!} : view],
      ));
      return {
        ...old,
        topics: nextTopics,
        ...(saved.moreTopics !== undefined ? {moreTopics: saved.moreTopics} : {}),
        ...(saved.directoryVersion !== undefined ? {directoryVersion: saved.directoryVersion} : {}),
        windows,
      };
    });
  }, []);
  useEffect(() => {
    let poll = new AbortController();
    let confirmed: (() => void) | undefined;
    let timer: number;
    const space = localStorage.getItem("konden.lastSpace");
    const saved = space && localStorage.getItem("konden.currentTopic."+space);
    let cursor = space && saved ? "?"+new URLSearchParams({space,topic:saved}) : "";
    async function refresh() {
      // Keep one read in flight. Changes during this window share the next snapshot.
      const {signal} = poll;
      let delay = 50;
      try {
        const response = await request("conversation" + cursor, undefined, signal);
        const next: Read | Status = await response.json();
        if (signal.aborted) return;
        if ("messages" in next) localStorage.setItem("konden.lastSpace",next.space);
        update(next, !!confirmed);
        setOffline(false);
        const params = new URLSearchParams({space: next.space, after: String(next.revision)});
        if (next.directoryVersion !== undefined) params.set("directory_version", String(next.directoryVersion));
        cursor = "?" + params;
        confirmed?.();
        confirmed = undefined;
      } catch {
        delay = 2000;
        if (!signal.aborted) setOffline(true);
      }
      if (!signal.aborted) timer = window.setTimeout(refresh, delay);
    }
    refreshTail.current = () => new Promise<void>(resolve => {
      // Start a fresh read after the send was accepted. An earlier poll can
      // still return the old topic and must never replace the new draft.
      poll.abort();
      clearTimeout(timer);
      poll = new AbortController();
      cursor = "";
      confirmed = resolve;
      void refresh();
    });
    void refresh();
    return () => { poll.abort(); clearTimeout(timer); refreshTail.current = undefined; };
  }, []);
  return {data,offline,load,reading,refreshTail: () => refreshTail.current?.(),renameTopic,pinTopic};
}
