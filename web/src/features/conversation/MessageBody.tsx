import { useMemo, useRef, useState, type ReactNode } from "react";
import { useLongPress } from "@mantine/hooks";
import { IconFile, IconMessage, IconWorld, IconX } from "@tabler/icons-react";
import {
  AnnotationPins,
  SelectionCommentPopover,
  type HighlightPin,
  type SelectionTarget,
} from "./AnnotationOverlay";
import type { MessageQuote, Quote } from "./quote";

export function QuoteCards({
  quotes,
  jump,
  remove,
}: {
  quotes: Quote[];
  jump?: (sequence: number) => void;
  remove?: (index: number) => void;
}) {
  if (!quotes.length) return null;
  const showIndex = quotes.length > 1 || quotes.some((q) => Boolean(q.comment));
  return (
    <div className="quote-cards" role="list" aria-label="引用批注列表">
      {quotes.map((quote, index) => {
        const isMessage = quote.kind === "message";
        const isElement = quote.kind === "element";
        const sourceLabel = isMessage
          ? quote.author
          : isElement
            ? quote.selector
            : quote.fileName;
        const ariaLabel = isMessage
          ? `查看 ${quote.author} 的原消息 · ${quote.text}`
          : isElement
            ? `网页元素 ${quote.selector} (${quote.url}) · ${quote.text}`
            : `文档 ${quote.fileName} · ${quote.text}`;
        const canJump = isMessage && Boolean(jump);
        const excerptText = isElement
          ? `${quote.selector}${quote.text && quote.text !== quote.selector ? ` · “${quote.text}”` : ""}`
          : `${!isMessage ? `${sourceLabel} · ` : ""}“${quote.text}”`;
        const content = (
          <>
            <span className="quote-card-badge" aria-hidden="true">
              {showIndex ? (
                <span className="quote-num">{index + 1}</span>
              ) : isMessage ? (
                <IconMessage size={14} />
              ) : isElement ? (
                <IconWorld size={14} />
              ) : (
                <IconFile size={14} />
              )}
            </span>
            <span className="quote-card-body">
              {quote.comment ? (
                <>
                  <strong className="quote-card-comment">{quote.comment}</strong>
                  <span className="quote-card-excerpt">{excerptText}</span>
                </>
              ) : (
                <>
                  <strong className="quote-card-source">{sourceLabel}</strong>
                  <span className="quote-card-excerpt">
                    {isElement ? (quote.text && quote.text !== quote.selector ? `“${quote.text}”` : quote.url) : `“${quote.text}”`}
                  </span>
                </>
              )}
            </span>
          </>
        );

        return (
          <div className="quote-card" role="listitem" key={`${quote.kind}-${sourceLabel}-${index}`}>
            {canJump ? (
              <button
                type="button"
                className="quote-card-main"
                onClick={() => jump!(quote.sequence)}
                title={quote.comment ? `${quote.comment}\n${quote.text}` : quote.text}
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

function selectionIn(body: HTMLElement) {
  const selection = window.getSelection();
  if (
    !selection ||
    selection.isCollapsed ||
    !body.contains(selection.anchorNode) ||
    !body.contains(selection.focusNode)
  ) {
    return "";
  }
  return selection.toString().trim();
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
      if (body) setTarget({ x, y, selected: selectionIn(body), context: true });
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
        setTarget({
          x: event.clientX,
          y: event.clientY,
          selected: selectionIn(event.currentTarget),
          context: true,
        });
      }}
      onMouseUp={(event) => {
        if (event.button !== 0 || (event.target as Element).closest("button,textarea,input")) return;
        const selected = selectionIn(event.currentTarget);
        if (selected) setTarget({ x: event.clientX, y: event.clientY, selected, context: false });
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
              text: target.selected || source.text,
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
