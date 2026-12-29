import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type VirtuosoHandle } from "react-virtuoso";
import type { RefObject } from "react";
import { formatMessageTime } from "./index";
import type { Attachment } from "./Attachments";
import {splitQuote} from "./features/conversation/quote";
import {workspaceLabel} from "./features/document/workspace";
import "./rail.css";

export type InboxQuote = {id: string; title?: string | null; text: string};
export type Reply = {
  text: string; attachments?: Attachment[];
  question?: {owner: string; id: string; answer?: string};
  inboxQuote?: InboxQuote;
};

export function excerpt(reply: Reply) {
  const {body, quote} = splitQuote(reply.text);
  return workspaceLabel(body) || body || quote?.comment || reply.attachments?.[0]?.name || "";
}

export type TimedReply = Reply & {at: string; sequence: number};
export type Message = TimedReply & {
  id: string; parent: string | null; user: boolean; topic: string;
  keepTail: boolean; parentText?: string;
};

type Props = {
  path: Message[];
  viewport: RefObject<HTMLElement | null>;
  locateMessage(id: string): void;
  unread: (m: Message) => boolean;
};

export function ConversationRail({path, viewport, locateMessage, unread}: Props) {
  const nav = useRef<VirtuosoHandle>(null);
  const timer = useRef<number | undefined>(undefined);
  const [preview, setPreview] = useState<{id: string; y: number}>();
  const {turns, turnAt} = useMemo(() => {
    const turns: Message[][] = [];
    const turnAt = path.map(m => {
      if (!turns.length || m.user || m.keepTail) turns.push([]);
      turns.at(-1)!.push(m);
      return turns.length - 1;
    });
    return {turns, turnAt};
  }, [path]);
  const [railHeight, setRailHeight] = useState(0);
  const [active, setActive] = useState(turns.length - 1);
  const selected = turns.find(t => t[0].id === preview?.id);
  const anchor = selected?.at(-1);
  const hide = () => { window.clearTimeout(timer.current); setPreview(undefined); };
  const leave = () => {
    if (window.matchMedia("(hover:none)").matches) return;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(hide, 150);
  };

  useEffect(() => {
    const root = viewport.current;
    if (!root) return;
    const track = () => {
      const edge = root.getBoundingClientRect().top + root.clientHeight * 0.38;
      let index = turns.length - 1;
      if (root.scrollHeight - root.clientHeight - root.scrollTop > 8) {
        for (const row of root.querySelectorAll<HTMLElement>("[data-row]")) {
          index = turnAt[Number(row.dataset.row)];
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
    const target = turn.find(unread) ?? turn[0];
    locateMessage(target.id);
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
        const first = turn[0], fresh = turn.some(unread);
        return <button type="button" key={first.id}
          className={"tick" + (fresh ? " dot" : "")}
          aria-label={`第 ${i+1} 轮${fresh ? "，新回复" : ""}，${excerpt(first).slice(0,48)}`}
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
      <div className="rail-info">
        {formatMessageTime(anchor.at).short}<small>第 {turns.indexOf(selected)+1} 轮</small></div>
      <b>{excerpt(selected[0]).slice(0,150)}</b>
      {selected.length > 1 && <p>{excerpt(selected.at(-1)!).slice(0,180)}</p>}
      <div className="rail-actions"><button onClick={() => locate(selected)}>定位</button></div>
    </div>}
  </div>;
}
