import { IconArrowUp, IconLoader2, IconX } from "@tabler/icons-react";
import { useCommentVoice } from "../features/conversation/CommentVoice";
import { useLayoutEffect, useRef, useState, type PointerEvent } from "react";
import "./region.css";

type Rect = { x: number; y: number; width: number; height: number };
type Props = {
  src: string;
  /** Fractions of the original image. The result uses the same coordinates. */
  initialRect?: Rect;
  badge?: number;
  submitLabel?: string;
  elementField?: string;
  onCancel: () => void;
  onConfirm: (file: File, comment: string, ratio: Rect) => Promise<void>;
};
const handles = ["nw", "n", "ne", "e", "se", "s", "sw", "w"] as const;
type Action = "create" | "move" | (typeof handles)[number];
type Drag = {
  pointer: number;
  action: Action;
  start: { x: number; y: number };
  original: Rect | null;
};

const clamp = (value: number, max: number) => Math.min(max, Math.max(0, value));

function fromFractions({ x, y, width, height }: Rect, w: number, h: number): Rect | null {
  const left = clamp(Math.round(x * w), w);
  const top = clamp(Math.round(y * h), h);
  const right = clamp(Math.round((x + width) * w), w);
  const bottom = clamp(Math.round((y + height) * h), h);
  if (left >= right || top >= bottom) return null;
  return { x: left, y: top, width: right - left, height: bottom - top };
}

function selection(drag: Drag, event: PointerEvent, image: HTMLImageElement): Rect {
  const { action, original, start } = drag;
  const point = pixel(event, image);
  if (action === "move" && original) {
    return {
      ...original,
      x: clamp(original.x + point.x - start.x, image.naturalWidth - original.width),
      y: clamp(original.y + point.y - start.y, image.naturalHeight - original.height),
    };
  }
  // Apply the delta from the grip's hit area so clicking off-center never
  // nudges an edge. The opposite edge stays fixed when crossing it.
  const box = action === "create" || !original ? { ...start, width: 0, height: 0 } : original;
  const dx = point.x - start.x, dy = point.y - start.y;
  const left = action.includes("w") ? clamp(box.x + dx, image.naturalWidth) : box.x;
  const top = action.includes("n") ? clamp(box.y + dy, image.naturalHeight) : box.y;
  const right = clamp(box.x + box.width + (action === "create" || action.includes("e") ? dx : 0), image.naturalWidth);
  const bottom = clamp(box.y + box.height + (action === "create" || action.includes("s") ? dy : 0), image.naturalHeight);
  return { x: Math.min(left, right), y: Math.min(top, bottom), width: Math.abs(right - left), height: Math.abs(bottom - top) };
}

function pixel(event: PointerEvent, image: HTMLImageElement) {
  const { left, top, width, height } = image.getBoundingClientRect();
  return {
    x: clamp(Math.round((event.clientX - left) * image.naturalWidth / width), image.naturalWidth),
    y: clamp(Math.round((event.clientY - top) * image.naturalHeight / height), image.naturalHeight),
  };
}

async function snapshot(image: HTMLImageElement, { x, y, width, height }: Rect) {
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("无法创建截图画布");
  ctx.drawImage(image, 0, 0);
  // Draw outside the selection so even small text stays readable.
  ctx.lineWidth = 5;
  ctx.strokeStyle = "white";
  ctx.strokeRect(x - 2, y - 2, width + 4, height + 4);
  ctx.lineWidth = 3;
  ctx.strokeStyle = "#1972e4";
  ctx.strokeRect(x - 1, y - 1, width + 2, height + 2);
  const png = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, "image/png"));
  if (!png) throw new Error("无法生成选区图片");
  return new File([png], `选区-${x}-${y}-${width}x${height}.png`, { type: png.type });
}

export function Region({ src, initialRect, badge, submitLabel = "引用", elementField, onCancel, onConfirm }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const bar = useRef<HTMLFormElement>(null);
  const composing = useRef(false);
  const focusInput = useRef(true);
  const drag = useRef<Drag | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [rect, setRect] = useState<Rect | null>(null);
  const [dragging, setDragging] = useState(false);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const voice = useCommentVoice(comment, setComment, !!rect, input, busy);
  const [error, setError] = useState("");

  useLayoutEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.isComposing || composing.current || event.keyCode === 229) return;
      event.stopPropagation();
      if (!busy) onCancel();
    }
    window.addEventListener("keydown", escape, true);
    return () => window.removeEventListener("keydown", escape, true);
  }, [busy, onCancel]);

  useLayoutEffect(() => {
    if (dragging || busy) return;
    if (rect && focusInput.current) input.current?.focus({ preventScroll: true });
    else if (!rect || !root.current?.contains(document.activeElement)) root.current?.focus({ preventScroll: true });
    focusInput.current = false;
  }, [dragging, rect, busy]);

  // Position against the undocked image. When neither side fits, reserve
  // space for the bar below the image. Freeze the scale during pointer drags.
  useLayoutEffect(() => {
    const panel = root.current!;
    const tools = bar.current;
    if (dragging) return;
    if (!rect || !tools) {
      panel.style.removeProperty("--reserved");
      return;
    }
    const place = () => {
      const w = panel.clientWidth, h = panel.clientHeight;
      const scale = Math.min(w / size.width, h / size.height);
      const { x, y, width, height } = rect;
      const center = w / 2 + (x + width / 2 - size.width / 2) * scale;
      const top = (h - size.height * scale) / 2 + y * scale;
      const bottom = top + height * scale;
      const bw = tools.offsetWidth, bh = tools.offsetHeight;
      const room = Math.min(bh + 20, h * .75);
      const dock = top < bh + 20 && h - bottom < bh + 20;
      panel.style.setProperty("--reserved", dock ? `${room}px` : "0px");
      const left = (dock ? w / 2 : center) - bw / 2;
      tools.style.left = `${8 + clamp(left - 8, w - bw - 16)}px`;
      tools.style.top = `${dock ? Math.max(0, h - bh - 6) : h - bottom >= room ? bottom + 12 : top - bh - 12}px`;
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(panel);
    observer.observe(tools);
    return () => observer.disconnect();
  }, [dragging, rect, size]);

  function start(event: PointerEvent<HTMLDivElement>, action: Action) {
    event.stopPropagation();
    if (elementField || busy || drag.current || event.button !== 0 || !size.width) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    focusInput.current = action === "create" || document.activeElement === input.current;
    drag.current = { pointer: event.pointerId, action, start: pixel(event, image.current!), original: rect };
    setError("");
    setDragging(true);
    if (action === "create") setRect(null);
  }

  function update(event: PointerEvent, done: boolean) {
    const current = drag.current;
    if (!current || current.pointer !== event.pointerId) return;
    const next = selection(current, event, image.current!);
    setRect(done && (!next.width || !next.height) ? current.original : next);
    if (done) {
      if (current.action === "move" && next.x === current.original?.x && next.y === current.original.y) {
        focusInput.current = false;
        root.current?.focus({ preventScroll: true });
      }
      drag.current = null;
      setDragging(false);
    }
  }

  async function confirm() {
    if (!rect || busy || dragging || voice.active) return;
    setBusy(true);
    setError("");
    try {
      await onConfirm(await snapshot(image.current!, rect), comment.trim(), {
        x: rect.x / size.width, y: rect.y / size.height,
        width: rect.width / size.width, height: rect.height / size.height,
      });
    } catch (reason) {
      focusInput.current = true;
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  }

  const cancel = <button type="button" onClick={onCancel} disabled={busy} aria-label="取消" title="取消（Esc）">
    <IconX size={17} aria-hidden="true"/>
  </button>;
  const px = (x: number) => `${100 * x / size.width}%`;
  const py = (y: number) => `${100 * y / size.height}%`;
  return (
    <div ref={root} className="nim-region" role="dialog" tabIndex={-1} aria-label={elementField ? "元素批注" : "框选批注"}
      data-fixed={elementField ? "" : undefined}
      data-dragging={dragging}
      onKeyDown={e => {
        if (!rect || busy || dragging || composing.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
        if (e.key === "Enter" && !e.shiftKey && !(e.target instanceof HTMLButtonElement)) {
          e.preventDefault();
          e.stopPropagation();
          if (!e.repeat) void confirm();
          return;
        }
        if (elementField || e.target === input.current || e.altKey || e.ctrlKey || e.metaKey) return;
        const step = e.shiftKey ? 10 : 1;
        const dx = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
        const dy = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
        if (!dx && !dy) return;
        e.preventDefault();
        e.stopPropagation();
        setRect({ ...rect, x: clamp(rect.x + dx, size.width - rect.width), y: clamp(rect.y + dy, size.height - rect.height) });
      }}
      onPointerMove={e => update(e, false)}
      onPointerUp={e => update(e, true)}
      onLostPointerCapture={e => {
        if (drag.current?.pointer !== e.pointerId) return;
        setRect(drag.current.original);
        drag.current = null;
        setDragging(false);
      }}>
      <div className="nim-region-stage" style={size.width ? {
        width: `min(100cqw, (100cqh - var(--reserved, 0px)) * ${size.width / size.height})`,
        aspectRatio: `${size.width}/${size.height}`,
      } : undefined} onPointerDown={e => start(e, "create")}>
        <img ref={image} src={src} alt="待框选的截图" draggable={false}
          onLoad={({ currentTarget: { naturalWidth: width, naturalHeight: height } }) => {
            focusInput.current = true;
            setSize({ width, height });
            setRect(initialRect ? fromFractions(initialRect, width, height) : null);
          }}
          onError={() => setError("无法读取截图")} />
        {rect && <div className="nim-region-box" onPointerDown={e => start(e, "move")} style={{
          left: px(rect.x), top: py(rect.y), width: px(rect.width), height: py(rect.height),
        }}>
          <span className="nim-region-size" style={{
            ...(rect.y < size.height * .12 ? { top: 8 } : { bottom: "calc(100% + 9px)" }),
            ...(rect.x > size.width / 2 ? { right: 0 } : { left: 0 }),
          }}>
            {rect.width} × {rect.height}
          </span>
          {badge && <span className="nim-region-badge" style={{
            ...(rect.y < 16 && { top: 2 }), ...(rect.x < 16 && { left: 2 }),
          }}>{badge}</span>}
          {!elementField && handles.map(h => <div key={h} className="nim-region-grip" data-handle={h}
            style={{ cursor: h + "-resize" }} onPointerDown={e => start(e, h)} />)}
        </div>}
      </div>
      {rect && <form ref={bar} className="nim-region-bar"
          onSubmit={e => { e.preventDefault(); void confirm(); }}>
          <textarea ref={input} aria-label={elementField ?? "区域批注"} {...voice.field} rows={1} placeholder="添加批注…"
            title="Enter 引用，Shift + Enter 换行"
            onCompositionStart={e => { voice.field.onCompositionStart?.(e); composing.current = true; }}
            onCompositionEnd={e => { voice.field.onCompositionEnd?.(e); composing.current = false; }}
            onBlur={() => { composing.current = false; }}
            disabled={busy} />
          {voice.controls}
          {cancel}
          <button type="submit" disabled={busy || voice.active} aria-label={submitLabel} aria-busy={busy}
            title={submitLabel + "（Enter）"}>
            {busy ? <IconLoader2 size={17} aria-hidden="true"/> : <IconArrowUp size={18} aria-hidden="true"/>}
          </button>
        </form>}
      {!rect && !dragging && <div className="nim-region-tip">
        拖动框选区域
        {cancel}
      </div>}
      {error && <div className="nim-region-error" role="alert">{error}</div>}
    </div>
  );
}
