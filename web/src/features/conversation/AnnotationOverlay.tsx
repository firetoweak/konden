import { useCommentVoice } from "./CommentVoice";
import { usePreviewCitation } from "./usePreviewCitation";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useClickOutside, useClipboard } from "@mantine/hooks";
import { IconCheck, IconCopy } from "@tabler/icons-react";

export type SelectionTarget = {
  x: number;
  y: number;
  selected: string;
  actions?: "add" | "menu";
};

export function selectionIn(body: HTMLElement, x: number, y: number, context: boolean): SelectionTarget {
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
  return { x, y, selected, actions: context ? "menu" : "add" };
}

export function SelectionCommentPopover({
  target,
  badgeNumber,
  copyText,
  onSubmit,
  onClose,
}: {
  target: SelectionTarget;
  badgeNumber: number;
  copyText?: string;
  onSubmit: (comment: string) => void | Promise<void>;
  onClose: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const actions = !editing && target.actions;
  const [endpoint, setEndpoint] = useState<{x: number; y: number; top: number}>();
  const {x, y} = target.actions === "add" && endpoint ? endpoint : target;
  const [comment, setComment] = useState("");
  const citation = usePreviewCitation();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const voice = useCommentVoice(comment, setComment, target, inputRef, citation.busy);
  const ref = useClickOutside<HTMLDivElement>(onClose, ["pointerdown"]);
  const clipboard = useClipboard();

  useEffect(() => {
    if (clipboard.copied) onClose();
  }, [clipboard.copied, onClose]);

  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      onClose();
    };
    if (actions !== "add") window.addEventListener("resize", onClose);
    window.addEventListener("keydown", escape, true);
    return () => {
      window.removeEventListener("resize", onClose);
      window.removeEventListener("keydown", escape, true);
    };
  }, [actions, onClose]);

  useLayoutEffect(() => {
    if (actions !== "add") return;
    const selection = window.getSelection()!;
    const range = selection.getRangeAt(0);
    // The focus is the end the user dragged to, including backwards selections.
    const backwards = selection.focusNode === range.startContainer && selection.focusOffset === range.startOffset;
    const viewport = selection.focusNode?.parentElement?.closest(".viewport, .doc-body, .nim-pdf-scroll");
    const position = () => {
      const rects = range.getClientRects();
      const line = rects[backwards ? 0 : rects.length - 1];
      if (!line) return;
      const bounds = viewport?.getBoundingClientRect();
      const top = bounds?.top ?? 0;
      const bottom = bounds?.bottom ?? window.innerHeight;
      setEndpoint({
        x: backwards ? line.left : line.right,
        y: Math.max(top, Math.min(bottom, line.top)),
        top: line.top < top + 42 ? Math.max(top, line.bottom + 6) : Math.min(bottom, line.top) - 42,
      });
    };
    position();
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, true);
    const observer = new ResizeObserver(position);
    if (viewport) observer.observe(viewport);
    return () => {
      window.removeEventListener("resize", position);
      window.removeEventListener("scroll", position, true);
      observer.disconnect();
    };
  }, [actions, target]);

  useEffect(() => {
    if (!actions) return;
    const changed = () => {
      if (window.getSelection()?.toString() !== target.selected) onClose();
    };
    document.addEventListener("selectionchange", changed);
    if (actions === "menu") window.addEventListener("scroll", onClose, true);
    return () => {
      document.removeEventListener("selectionchange", changed);
      window.removeEventListener("scroll", onClose, true);
    };
  }, [actions, target, onClose]);

  if (actions) {
    const margin = actions === "menu" ? 88 : 56;
    const left = Math.max(margin, Math.min(window.innerWidth - margin, x));
    const top = actions === "add" && endpoint ? endpoint.top : y < 46 ? y + 26 : y - 42;
    return createPortal(
      <div ref={ref} className="comment-popover" style={{left, top}}>
        <div className="selection-actions" onMouseDown={event => event.preventDefault()}>
          {actions === "menu" && <button type="button" onClick={() => clipboard.copy(target.selected)}>复制</button>}
          <button type="button" onClick={() => setEditing(true)}>添加到对话</button>
        </div>
        {clipboard.error && <span role="alert">请手动复制</span>}
      </div>, document.body,
    );
  }

  const confirmLabel = target.selected ? "引用选中文字" : "引用消息";
  const clampedLeft = Math.max(152, Math.min(window.innerWidth - 152, x));
  const top = y < 78 ? y + 24 : y - 66;

  return createPortal(
    <div
      ref={ref}
      role="group"
      aria-label="批注操作"
      className="comment-popover"
      style={{ left: clampedLeft, top }}
    >
      <form
        className="comment-capsule"
        onSubmit={(event) => {
          event.preventDefault();
          if (!voice.active) void citation.submit(() => onSubmit(comment.trim()));
        }}
      >
        <textarea
          ref={inputRef} autoFocus={editing}
          rows={1} readOnly={citation.busy}
          aria-label="添加可选评论"
          placeholder="添加可选评论..."
          {...voice.field}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
              e.preventDefault();
              e.currentTarget.form?.requestSubmit();
            }
          }}
        />
        {voice.controls}
        {!target.selected && copyText !== undefined && (
          <button
            type="button"
            className="comment-copy"
            title="复制消息"
            aria-label="复制消息"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => clipboard.copy(copyText)}
          >
            <IconCopy size={16} />
          </button>
        )}
        <button
          type="submit" disabled={citation.busy || voice.active}
          className="comment-confirm"
          title={confirmLabel}
          aria-label={confirmLabel}
          autoFocus={!target.selected}
        >
          <IconCheck size={16} />
        </button>
      </form>
      <span className="comment-pin-preview" aria-hidden="true">
        {badgeNumber}
      </span>
      {clipboard.error && <span role="alert">请手动复制</span>}
      {citation.error && <span role="alert">{citation.error}</span>}
    </div>,
    document.body,
  );
}

export type HighlightPin = {
  index: number;
  text: string;
};

type PinGeometry = {
  index: number;
  rects: Array<{ left: number; top: number; width: number; height: number }>;
  badgeLeft: number;
  badgeTop: number;
};

function findTextRange(container: HTMLElement, needle: string): Range | null {
  const clean = needle.trim();
  if (!clean) return null;
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  const nodes: Array<{ node: Text; start: number; end: number }> = [];
  let full = "";
  let current = walker.nextNode();
  while (current) {
    const textNode = current as Text;
    const value = textNode.nodeValue ?? "";
    if (value) {
      nodes.push({ node: textNode, start: full.length, end: full.length + value.length });
      full += value;
    }
    current = walker.nextNode();
  }
  const offset = full.indexOf(clean);
  if (offset < 0) return null;
  const endOffset = offset + clean.length;
  const startEntry = nodes.find((item) => offset >= item.start && offset < item.end);
  const endEntry = nodes.find((item) => endOffset > item.start && endOffset <= item.end);
  if (!startEntry || !endEntry) return null;
  const range = document.createRange();
  range.setStart(startEntry.node, offset - startEntry.start);
  range.setEnd(endEntry.node, endOffset - endEntry.start);
  return range;
}

export function AnnotationPins({
  containerRef,
  pins,
}: {
  containerRef: React.RefObject<HTMLElement | null>;
  pins: HighlightPin[];
}) {
  const [boxes, setBoxes] = useState<PinGeometry[]>([]);

  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container || !pins.length || typeof document.createRange !== "function") {
      setBoxes([]);
      return;
    }

    const compute = () => {
      const base = container.getBoundingClientRect();
      if (!base.width && !base.height) return;
      const next: PinGeometry[] = [];
      for (const pin of pins) {
        const range = findTextRange(container, pin.text);
        if (!range) {
          next.push({ index: pin.index, rects: [], badgeLeft: 6, badgeTop: -10 });
          continue;
        }
        const clientRects = Array.from(range.getClientRects?.() ?? []).filter(
          (r) => r.width > 0 && r.height > 0,
        );
        if (!clientRects.length) {
          next.push({ index: pin.index, rects: [], badgeLeft: 6, badgeTop: -10 });
          continue;
        }
        const rects = clientRects.map((r) => ({
          left: r.left - base.left + container.scrollLeft,
          top: r.top - base.top + container.scrollTop,
          width: r.width,
          height: r.height,
        }));
        const first = rects[0];
        next.push({
          index: pin.index,
          rects,
          badgeLeft: first.left + first.width,
          badgeTop: first.top - 12,
        });
      }
      setBoxes(next);
    };

    compute();
    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(compute) : null;
    observer?.observe(container);
    window.addEventListener("resize", compute);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", compute);
    };
  }, [containerRef, pins]);

  if (!boxes.length) return null;

  return (
    <div className="anno-overlay" aria-hidden="true">
      {boxes.map((box) => (
        <div key={box.index}>
          {box.rects.map((rect, i) => (
            <span
              key={i}
              className="anno-highlight"
              style={{
                left: rect.left,
                top: rect.top,
                width: rect.width,
                height: rect.height,
              }}
            />
          ))}
          <span
            className="anno-badge"
            style={{ left: box.badgeLeft, top: box.badgeTop }}
          >
            {box.index}
          </span>
        </div>
      ))}
    </div>
  );
}
