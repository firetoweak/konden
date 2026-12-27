import { useMemo, useRef, useState, type ReactNode } from "react";
import { useLongPress } from "@mantine/hooks";
import { IconFile, IconMessage, IconX } from "@tabler/icons-react";
import {
  AnnotationPins,
  SelectionCommentPopover,
  type HighlightPin,
  type SelectionTarget,
} from "./AnnotationOverlay";
import type { MessageQuote, Quote } from "./quote";
import { isHtml, type WorkspaceTarget } from "../document/workspace";
import { Material, type Attachment } from "../../Attachments";

export function QuoteCards({
  quotes,
  jump,
  openDocument,
  images,
  remove,
}: {
  quotes: Quote[];
  jump?: (sequence: number) => void;
  openDocument?: (target: WorkspaceTarget) => void;
  images?: (Attachment | undefined)[];
  remove?: (index: number) => void;
}) {
  if (!quotes.length) return null;
  const showIndex = quotes.length > 1 || quotes.some((q) => Boolean(q.comment));
  return (
    <div className="quote-cards" role="list" aria-label="引用批注列表">
      {quotes.map((quote, index) => {
        const isMessage = quote.kind === "message";
        const web = !isMessage && /^https?:\/\//i.test(quote.fileName) && URL.canParse(quote.fileName);
        const sourceLabel = isMessage ? quote.author : web ? new URL(quote.fileName).host : quote.fileName;
        const image = images?.[index];
        const page = !isMessage && !isHtml(quote.fileName) && quote.target?.page;
        const element = !isMessage && quote.target?.anchor?.text;
        const excerpt = web ? quote.text.split("\n", 1)[0]
          : element ? "“" + element + "”"
          : image ? (page ? "第 " + page + " 页 · 选区" : "选区")
          : "“" + quote.text + "”";
        const ariaLabel = isMessage
          ? `查看 ${quote.author} 的原消息 · ${quote.text}`
          : (web ? "网页 " + sourceLabel + " · " + excerpt : `文档 ${quote.fileName} · ${element || quote.text}`);
        const visit = isMessage && jump ? () => jump(quote.sequence)
          : !isMessage && quote.target && openDocument ? () => openDocument(quote.target!) : undefined;
        const title = !isMessage && quote.target
          ? "在工作区查看 " + quote.target.path + "\n" + (element || quote.text)
          : quote.comment ? quote.comment + "\n" + quote.text : quote.text;
        const content = (
          <>
            <span className="quote-card-badge" aria-hidden="true">
              {showIndex ? (
                <span className="quote-num">{index + 1}</span>
              ) : isMessage ? (
                <IconMessage size={14} />
              ) : (
                <IconFile size={14} />
              )}
            </span>
            <span className="quote-card-body">
              {quote.comment ? (
                <>
                  <strong className="quote-card-comment">{quote.comment}</strong>
                  <span className="quote-card-excerpt">
                    {!isMessage ? `${sourceLabel} · ` : ""}{excerpt}
                  </span>
                </>
              ) : (
                <>
                  <strong className="quote-card-source">{sourceLabel}</strong>
                  <span className="quote-card-excerpt">{excerpt}</span>
                </>
              )}
            </span>
          </>
        );

        return (
          <div className="quote-card" role="listitem" key={`${quote.kind}-${sourceLabel}-${index}`}>
            {visit ? (
              <button
                type="button"
                className="quote-card-main"
                onClick={visit}
                title={title}
                aria-label={ariaLabel}
              >
                {content}
              </button>
            ) : (
              <div
                className="quote-card-main"
                title={quote.comment ? `${quote.comment}\n${quote.text}` : quote.text}
                aria-label={ariaLabel}
              >
                {content}
              </div>
            )}
            {image && <Material file={image} inline/>}
            {remove && (
              <button
                type="button"
                className="quote-card-remove"
                aria-label="取消引用"
                title="取消引用"
                onClick={() => remove(index)}
              >
                <IconX size={14} />
              </button>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function QuoteBar({
  quote,
  jump,
  remove,
}: {
  quote: Quote;
  jump: (sequence: number) => void;
  remove?: () => void;
}) {
  return <QuoteCards quotes={[quote]} jump={jump} remove={remove ? () => remove() : undefined} />;
}

function selectionIn(body: HTMLElement, x: number, y: number, context: boolean): SelectionTarget {
  const selection = window.getSelection();
  if (
    !selection ||
    selection.isCollapsed ||
    !body.contains(selection.anchorNode) ||
    !body.contains(selection.focusNode)
  ) {
    return { x, y, selected: "" };
  }
  const selected = selection.toString();
  if (!selected.trim()) return { x, y, selected: "" };
  if (context) return { x, y, selected, actions: "menu" };
  const rect = selection.getRangeAt(0).getBoundingClientRect();
  return { x: rect.left + rect.width / 2, y: rect.top, selected, actions: "add" };
}

export function MessageBody({
  source,
  nextBadgeNumber = 1,
  pins = [],
  onQuote,
  children,
}: {
  source: Omit<MessageQuote, "kind">;
  nextBadgeNumber?: number;
  pins?: HighlightPin[];
  onQuote: (quote: Quote) => void;
  children: ReactNode;
}) {
  const [target, setTarget] = useState<SelectionTarget>();
  const bodyRef = useRef<HTMLDivElement>(null);
  const stablePins = useMemo(() => pins, [pins]);

  const hold = useLongPress(
    (event) => {
      if (!("touches" in event)) return;
      const { clientX: x, clientY: y } = event.touches[0];
      const body = (event.target as Element).closest<HTMLElement>(".message");
      if (body) setTarget(selectionIn(body, x, y, true));
    },
    { events: ["touch"], cancelOnMove: true },
  );

  return (
    <div
      ref={bodyRef}
      className="message"
      tabIndex={0}
      {...hold}
      onTouchStart={(event) => {
        if (!(event.target as Element).closest("a,button,textarea,input")) hold.onTouchStart?.(event);
      }}
      onContextMenu={(event) => {
        if ((event.target as Element).closest("a,button,textarea,input")) return;
        event.preventDefault();
        setTarget(selectionIn(event.currentTarget, event.clientX, event.clientY, true));
      }}
      onMouseUp={(event) => {
        if (event.button !== 0 || (event.target as Element).closest("button,textarea,input")) return;
        const selection = selectionIn(event.currentTarget, event.clientX, event.clientY, false);
        if (selection.selected) setTarget(selection);
      }}
    >
      <AnnotationPins containerRef={bodyRef} pins={stablePins} />
      {children}
      {target && (
        <SelectionCommentPopover
          target={target}
          badgeNumber={nextBadgeNumber}
          copyText={source.text}
          onClose={() => setTarget(undefined)}
          onSubmit={(comment) => {
            onQuote({
              kind: "message",
              sequence: source.sequence,
              author: source.author,
              text: target.selected.trim() || source.text,
              ...(comment ? { comment } : {}),
            });
            window.getSelection()?.removeAllRanges();
            setTarget(undefined);
          }}
        />
      )}
    </div>
  );
}
