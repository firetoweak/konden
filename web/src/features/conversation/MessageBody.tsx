import { useEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useClickOutside, useClipboard, useLongPress } from "@mantine/hooks";
import { IconCopy, IconQuote, IconX } from "@tabler/icons-react";
import type { Quote } from "./quote";

export function QuoteBar({quote, jump, remove}: {
  quote: Quote; jump: (sequence: number) => void; remove?: () => void;
}) {
  return <div className="quote-bar">
    <button type="button" onClick={() => jump(quote.sequence)} title={quote.text}
      aria-label={`查看 ${quote.author} 的原消息 · ${quote.text}`}>
      <strong>{quote.author}</strong><span>{quote.text}</span>
    </button>
    {remove && <button type="button" aria-label="取消引用" title="取消引用" onClick={remove}><IconX/></button>}
  </div>;
}

type Actions = {x: number; y: number; selected: string; context: boolean};

function selectionIn(body: HTMLElement) {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || !body.contains(selection.anchorNode) ||
      !body.contains(selection.focusNode)) return "";
  return selection.toString().trim();
}

function ActionBar({actions, quote, copy, close}: {
  actions: Actions; quote: () => void; copy: string; close: () => void;
}) {
  // A long press may synthesize mousedown after touchend. Only a new pointer should dismiss it.
  const ref = useClickOutside<HTMLDivElement>(close, ["pointerdown"]);
  const clipboard = useClipboard();
  useEffect(() => { if (clipboard.copied) close(); }, [clipboard.copied, close]);
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      close();
    };
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    window.addEventListener("keydown", escape, true);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("keydown", escape, true);
    };
  }, [close]);
  const {x,y,selected,context} = actions;
  const label = selected ? "引用选中文字" : "引用消息";
  return createPortal(<div ref={ref} role="group" aria-label="消息操作" className="message-actions"
    style={{left: Math.max(44,Math.min(innerWidth - 44,x)), top: y < 54 ? y + 20 : y - 52}} onMouseDown={e => e.preventDefault()}>
    <button type="button" title={label} aria-label={label} onClick={quote} autoFocus={context}><IconQuote/></button>
    {context && <button type="button" title="复制消息" aria-label="复制消息" onClick={() => clipboard.copy(copy)}><IconCopy/></button>}
    {clipboard.error && <span role="alert">请手动复制</span>}
  </div>, document.body);
}

export function MessageBody({source, onQuote, children}: {
  source: Quote; onQuote: (quote: Quote) => void; children: ReactNode;
}) {
  const [actions, setActions] = useState<Actions>();
  const hold = useLongPress(event => {
    if (!("touches" in event)) return;
    const {clientX:x, clientY:y} = event.touches[0];
    const body = (event.target as Element).closest<HTMLElement>(".message");
    if (body) setActions({x,y,selected:selectionIn(body),context:true});
  }, {events:["touch"], cancelOnMove:true});
  return <div className="message" tabIndex={0}
    {...hold}
    onTouchStart={event => {
      if (!(event.target as Element).closest("a,button,textarea,input")) hold.onTouchStart?.(event);
    }}
    onContextMenu={event => {
      if ((event.target as Element).closest("a,button,textarea,input")) return;
      event.preventDefault();
      setActions({x:event.clientX, y:event.clientY, selected:selectionIn(event.currentTarget), context:true});
    }}
    onMouseUp={event => {
      if (event.button !== 0 || (event.target as Element).closest("button,textarea,input")) return;
      const selected = selectionIn(event.currentTarget);
      if (selected) setActions({x:event.clientX, y:event.clientY, selected, context:false});
    }}>
    {children}
    {actions && <ActionBar actions={actions} copy={source.text} close={() => setActions(undefined)}
      quote={() => {
        onQuote({...source, text:actions.selected || source.text});
        window.getSelection()?.removeAllRanges();
        setActions(undefined);
      }}/>}
  </div>;
}
