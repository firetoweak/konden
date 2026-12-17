import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type VirtuosoHandle } from "react-virtuoso";
import type { RefObject } from "react";
import { IconBookmarkFilled } from "@tabler/icons-react";
import { formatMessageTime } from "./index";
import type { Attachment } from "./Attachments";
import "./rail.css";

export type Reply = {text: string; attachments?: Attachment[]; question?: {owner: string; id: string; answer?: string}};

export function excerpt(reply: Reply) {
  return reply.text || reply.attachments?.[0]?.name || "";
}

export type TimedReply = Reply & {at: string; sequence: number};
export type Message = TimedReply & {
  id: string; parent: string | null; user: boolean; topic: string; topicAnchor?: string;
  updates: TimedReply[]; branch: boolean; bookmarkTitle?: string | null;
};

type Props = {
  path: Message[];
  marks: string[];
  viewport: RefObject<HTMLElement | null>;
  list: RefObject<VirtuosoHandle | null>;
  unread: (m: Message) => boolean;
  navigate: (id: string) => void;
};

export function useUnreadUpdates(space: string, viewport: Props["viewport"], path: Message[], messages: Record<string,Message>) {
  const key = (id: string) => "konden.read." + space + "." + id;
  // Existing conversations predate read receipts. Only flag new standalone replies.
  const baselineKey = "konden.firstVisit." + space;
  const [baseline] = useState(()=>Number(localStorage.getItem(baselineKey) ?? Object.values(messages).at(-1)?.sequence ?? 0));
  useEffect(()=>localStorage.setItem(baselineKey,String(baseline)),[baselineKey,baseline]);
  const [version, refresh] = useState(0);
  const unread = useMemo(()=>{
    const pending = new Set<string>();
    for (const m of Object.values(messages)) {
      if (m.updates.length
        ? Number(localStorage.getItem(key(m.id))) < m.updates.length
        : !m.user && m.sequence > baseline && localStorage.getItem(key(m.id)) === null) pending.add(m.id);
    }
    return (m: Message)=>pending.has(m.id);
  },[space,baseline,version,messages]);
  useEffect(() => {
    const root = viewport.current;
    if (!root || !path.some(unread)) return;
    // A long reply may exceed the whole viewport. Observe its heading.
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting || entry.intersectionRatio < 0.9 || document.hidden) continue;
        const {unread: id, count} = (entry.target as HTMLElement).dataset;
        localStorage.setItem(key(id!), count ?? "0");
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
  }, [path, viewport, space, unread]);
  return unread;
}

export function ConversationRail({path, marks, viewport, list, unread, navigate}: Props) {
  const nav = useRef<VirtuosoHandle>(null);
  const timer = useRef<number | undefined>(undefined);
  const [preview, setPreview] = useState<{id: string; y: number}>();
  const {turns, turnAt} = useMemo(() => {
    const turns: Message[][] = [];
    const turnAt = path.map(m => {
      if (!turns.length || m.user) turns.push([]);
      turns.at(-1)!.push(m);
      return turns.length - 1;
    });
    return {turns, turnAt};
  }, [path]);
  const [railHeight, setRailHeight] = useState(0);
  const [active, setActive] = useState(turns.length - 1);
  const saved = useMemo(() => new Set(marks), [marks]);
  const selected = turns.find(t => t[0].id === preview?.id);
  const latest = selected?.slice().reverse();
  const mark = latest?.find(m => saved.has(m.id));
  const anchor = mark ?? selected?.at(-1);
  const update = selected?.find(unread) ?? latest?.find(m => m.updates.length);
  const hide = () => { window.clearTimeout(timer.current); setPreview(undefined); };
  const leave = () => { window.clearTimeout(timer.current); timer.current = window.setTimeout(hide, 150); };

  useEffect(() => {
    const root = viewport.current;
    if (!root) return;
    const track = () => {
      const edge = root.getBoundingClientRect().top + root.clientHeight * 0.38;
      let index = turns.length - 1;
      if (root.scrollHeight - root.clientHeight - root.scrollTop > 8) {
        for (const row of root.querySelectorAll<HTMLElement>("[data-index-in-path]")) {
          index = turnAt[Number(row.dataset.indexInPath)];
          if (row.getBoundingClientRect().bottom > edge) break;
        }
      }
      setActive(index);
    }
    track();
    root.addEventListener("scroll", track);
    const changes = new MutationObserver(track);
    changes.observe(root, {childList:true, subtree:true});
    const observer = new ResizeObserver(track);
    observer.observe(root);
    return () => { changes.disconnect(); observer.disconnect(); root.removeEventListener("scroll", track); };
  }, [viewport, turns, turnAt]);

  useLayoutEffect(() => {
    if (active >= 0 && active < turns.length) nav.current?.scrollIntoView({index: active, align:"center"});
  }, [active, turns.length, railHeight]);

  useEffect(() => {
    function dismiss(e: Event) {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !(e.target as Element).closest(".rail")) hide();
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", dismiss);
    return () => {
      window.clearTimeout(timer.current);
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", dismiss);
    };
  }, []);

  function locate(turn: Message[]) {
    hide();
    const target = turn.find(unread) ?? turn.slice().reverse().find(m => saved.has(m.id)) ?? turn[0];
    function center() {
      const row = document.getElementById("msg-" + target.id);
      (row?.querySelector("[data-unread]") ?? row)?.scrollIntoView({block:"center"});
    }
    if (document.getElementById("msg-" + target.id)) center();
    else list.current?.scrollIntoView({index:path.indexOf(target), align:"center", done:center});
  }
  function show(id: string, el: HTMLElement) {
    window.clearTimeout(timer.current);
    setPreview({id, y: el.getBoundingClientRect().top + el.offsetHeight / 2});
  }
  return <div className="rail" onMouseLeave={leave} onMouseEnter={() => window.clearTimeout(timer.current)}
    onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) hide(); }}>
    <nav aria-label="对话刻度" onScrollCapture={hide} style={{height: `calc(var(--tick-height) * ${turns.length})`}}>
      <Virtuoso ref={nav} data={turns} totalListHeightChanged={setRailHeight} initialItemCount={Math.min(32,turns.length)}
        computeItemKey={(_, turn) => turn[0].id} itemContent={(i, turn) => {
        const first = turn[0], pinned = turn.some(m => saved.has(m.id)), fresh = turn.some(unread);
        return <button type="button" key={first.id}
          className={"tick" + (pinned ? " marked" : "") + (fresh ? " dot" : "")}
          aria-label={`第 ${i+1} 轮${pinned ? "，书签" : ""}${fresh ? "，新回复" : ""}，${excerpt(first).slice(0,48)}`}
          aria-current={active === i ? "location" : undefined} aria-expanded={selected === turn}
          onMouseEnter={e => show(first.id,e.currentTarget)} onFocus={e => show(first.id,e.currentTarget)}
          onClick={e => e.detail && window.matchMedia("(hover:none)").matches ? show(first.id,e.currentTarget) : locate(turn)}
          onKeyDown={e => {
            if (e.key === "ArrowRight") {
              e.preventDefault();
              e.currentTarget.closest(".rail")?.querySelector<HTMLButtonElement>(".rail-card button")?.focus();
            }
          }}><i/></button>;
      }}/>
    </nav>
    {selected && anchor && preview && <div className="rail-card" style={{top:`clamp(min(145px, 50dvh), ${preview.y}px, max(50dvh, 100dvh - 145px))`}}>
      <div className="rail-info">{mark && <><IconBookmarkFilled size={13}/>书签 · </>}
        {formatMessageTime(anchor.at).short}<small>第 {turns.indexOf(selected)+1} 轮</small></div>
      <b>{mark?.bookmarkTitle || excerpt(selected[0]).slice(0,150)}</b>
      {selected.length > 1 && <p>{excerpt(selected.at(-1)!).slice(0,180)}</p>}
      {update && <p className="rail-later">后续回复 · {excerpt(update.updates.at(-1)!).slice(0,150)}</p>}
      <div className="rail-actions"><button onClick={() => locate(selected)}>定位</button>
        <button onClick={() => {hide(); navigate(anchor.id);}}>从这里接着聊 ↗</button></div>
    </div>}
  </div>;
}
