import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { IconBookmarkFilled } from "@tabler/icons-react";
import { formatMessageTime } from "./index";
import type { Attachment } from "./Attachments";
import "./rail.css";

type Reply = {text: string; attachments?: Attachment[]};

export function excerpt(reply: Reply) {
  return reply.text || reply.attachments?.[0]?.name || "";
}

export type Message = {
  id: string; parent: string | null; user: boolean; text: string; at: string;
  updates: Reply[]; branch: boolean; attachments?: Attachment[];
};

type Props = {
  path: Message[];
  marks: string[];
  viewport: RefObject<HTMLDivElement | null>;
  unread: (m: Message) => boolean;
  navigate: (id: string) => void;
};

export function useUnreadUpdates(space: string, viewport: Props["viewport"], path: Message[]) {
  const key = (id: string) => "konden.read." + space + "." + id;
  const [, refresh] = useState(0);
  function unread(m: Message) {
    return m.updates.length > 0 && Number(localStorage.getItem(key(m.id))) < m.updates.length;
  }
  useEffect(() => {
    const root = viewport.current!;
    const targets = root.querySelectorAll<HTMLElement>("[data-unread]");
    if (!targets.length) return;
    // A long reply may exceed the whole viewport. Observe its heading.
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting || entry.intersectionRatio < 0.9 || document.hidden) continue;
        const {unread: id, count} = (entry.target as HTMLElement).dataset;
        localStorage.setItem(key(id!), count!);
        observer.unobserve(entry.target);
        refresh(n => n + 1);
      }
    }, {root, threshold: 0.9});
    function observe() {
      observer.disconnect();
      if (!document.hidden) targets.forEach(el => observer.observe(el));
    }
    observe();
    document.addEventListener("visibilitychange", observe);
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", observe);
    };
  }, [path, viewport, space]);
  return unread;
}

export function ConversationRail({path, marks, viewport, unread, navigate}: Props) {
  const nav = useRef<HTMLElement>(null);
  const timer = useRef<number | undefined>(undefined);
  const [active, setActive] = useState(0);
  const [preview, setPreview] = useState<{id: string; y: number}>();
  const turns: Message[][] = [];
  for (const m of path) {
    if (!turns.length || m.user) turns.push([]);
    turns.at(-1)!.push(m);
  }
  const saved = new Set(marks);
  const selected = turns.find(t => t[0].id === preview?.id);
  const latest = selected?.slice().reverse();
  const mark = latest?.find(m => saved.has(m.id));
  const anchor = mark ?? selected?.at(-1);
  const update = selected?.find(unread) ?? latest?.find(m => m.updates.length);
  const hide = () => { window.clearTimeout(timer.current); setPreview(undefined); };
  const leave = () => { window.clearTimeout(timer.current); timer.current = window.setTimeout(hide, 150); };

  useLayoutEffect(() => {
    const root = viewport.current!;
    const starts = root.querySelectorAll<HTMLElement>("[data-turn]");
    function track() {
      const edge = root.getBoundingClientRect().top + root.clientHeight * 0.38;
      let index = starts.length - 1;
      if (root.scrollHeight - root.clientHeight - root.scrollTop > 8) {
        let low = 0;
        while (low < index) {
          const mid = Math.ceil((low + index) / 2);
          if (starts[mid].getBoundingClientRect().top > edge) index = mid - 1;
          else low = mid;
        }
      }
      setActive(index);
    }
    track();
    root.addEventListener("scroll", track);
    const observer = new ResizeObserver(track);
    observer.observe(root);
    observer.observe(root.firstElementChild!);
    return () => { observer.disconnect(); root.removeEventListener("scroll", track); };
  }, [viewport, path.length, path.at(-1)?.id]);

  useLayoutEffect(() => {
    const list = nav.current!;
    const btn = list.children[active] as HTMLElement | undefined;
    if (!btn) return;
    if (btn.offsetTop < list.scrollTop || btn.offsetTop + btn.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = btn.offsetTop - list.clientHeight / 2;
  }, [active, turns.length]);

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
    const row = document.getElementById("msg-" + target.id)!;
    const el = row.querySelector("[data-unread]") ?? row;
    el.scrollIntoView({block:"center"});
  }
  function show(id: string, el: HTMLElement) {
    window.clearTimeout(timer.current);
    setPreview({id, y: el.getBoundingClientRect().top + el.offsetHeight / 2});
  }
  return <div className="rail" onMouseLeave={leave} onMouseEnter={() => window.clearTimeout(timer.current)}
    onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) hide(); }}>
    <nav aria-label="对话刻度" ref={nav} onScroll={hide}>
      {turns.map((turn,i) => {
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
              nav.current?.parentElement?.querySelector<HTMLButtonElement>(".rail-card button")?.focus();
            }
          }}><i/></button>;
      })}
    </nav>
    {selected && anchor && preview && <div className="rail-card" style={{top:`clamp(min(145px, 50dvh), ${preview.y}px, max(50dvh, 100dvh - 145px))`}}>
      <div className="rail-info">{mark && <><IconBookmarkFilled size={13}/>书签 · </>}
        {formatMessageTime(anchor.at).short}<small>第 {turns.indexOf(selected)+1} 轮</small></div>
      <b>{excerpt(selected[0]).slice(0,150)}</b>
      {selected.length > 1 && <p>{excerpt(selected.at(-1)!).slice(0,180)}</p>}
      {update && <p className="rail-later">后续回复 · {excerpt(update.updates.at(-1)!).slice(0,150)}</p>}
      <div className="rail-actions"><button onClick={() => locate(selected)}>定位</button>
        <button onClick={() => {hide(); navigate(anchor.id);}}>从这里接着聊 ↗</button></div>
    </div>}
  </div>;
}
