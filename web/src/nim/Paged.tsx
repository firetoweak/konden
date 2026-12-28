// Adapted from Nimbalyst 2ce2db3 pdf-viewer/PDFPage.tsx and Toolbar.tsx.
// Copyright (c) 2024-2026 Nimbalyst Inc. (MIT)
import { selectionIn, type SelectionTarget } from "../features/conversation/AnnotationOverlay";
import { useCommentVoice } from "../features/conversation/CommentVoice";
import { visiblePages, rangeLabel } from "./pageFlow";
import { createSheets, renderPages } from "./pdfPages";
import { useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type MouseEvent, type PointerEvent } from "react";
import { checkLocation, highlight, locationFor, regionLocator, reveal, snapshot, waitPreview,
  type PreviewController, type PreviewLocation } from "./location";
import type { OnRegion } from "./Clip";
import { usePreviewCitation } from "../features/conversation/usePreviewCitation";
import { IconArrowUp, IconArrowsHorizontal, IconX, IconChevronLeft, IconChevronRight, IconMessagePlus, IconMinus, IconPlus } from "@tabler/icons-react";
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import "./paged.css";

GlobalWorkerOptions.workerSrc = workerUrl;
const ZOOM_LEVELS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3];
type Point = { x: number; y: number };
type Rect = Point & { width: number; height: number };
type Drag = { id: number; start: Point; text: string; rect: DOMRect };

function localPoint(el: HTMLElement, e: { clientX: number; clientY: number }) {
  const box = el.getBoundingClientRect();
  return {
    x: Math.max(0, Math.min(e.clientX - box.left, el.clientWidth)),
    y: Math.max(0, Math.min(e.clientY - box.top, el.clientHeight)),
  };
}
function selectionBox(start: Point, end: Point) {
  return {
    x: Math.min(start.x, end.x), y: Math.min(start.y, end.y),
    width: Math.abs(start.x - end.x), height: Math.abs(start.y - end.y),
  };
}

function blockText(target: EventTarget) {
  return target instanceof HTMLElement && target.matches(".nim-pdf-text span") ? target.innerText.trim() : "";
}

interface PagedProps {
  onSelection(target: SelectionTarget & { label: string; location: PreviewLocation }): void;
  blob: Blob;
  reference: string;
  onCite(name: string, text: string, comment?: string, location?: PreviewLocation): void | Promise<void>;
  onRegion: OnRegion;
  controller?: PreviewController;
}

export function Paged({ onSelection, blob, reference, onCite, onRegion, controller }: PagedProps) {
  const [pdf, setPdf] = useState<PDFDocumentProxy>();
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState<number | null>(1);
  const [width, setWidth] = useState(0);
  const [pageWidth, setPageWidth] = useState(0);
  const [error, setError] = useState("");
  const [annotating, setAnnotating] = useState(false);
  const [mark, setMark] = useState<(Point & { text: string; label: string; location: PreviewLocation }) | null>(null);
  const [box, setBox] = useState<Rect | null>(null);
  const drag = useRef<Drag | null>(null);
  const anchor = useRef<Point | null>(null);
  const [comment, setComment] = useState("");
  const noteInput = useRef<HTMLTextAreaElement>(null);
  const citation = usePreviewCitation();
  const voice = useCommentVoice(comment, setComment, mark, noteInput, citation.busy);
  const surface = useRef<HTMLDivElement>(null);
  const sheets = useRef<HTMLElement[]>([]);
  const renderedZoom = useRef<number | null>(1);
  const lastLocation = useRef<PreviewLocation>({});
  const request = useRef(0);

  useEffect(() => {
    const url = URL.createObjectURL(blob);
    const loading = getDocument({ url });
    let disposed = false;
    const el = surface.current!;
    setPageWidth(0);
    setZoom(1);
    setPage(1);
    setPdf(undefined);
    setError("");
    setMark(null);
    loading.promise.then(async doc => {
      const first = await doc.getPage(1);
      if (disposed) return;
      const size = first.getViewport({scale:1});
      sheets.current = createSheets(doc,size);
      el.append(...sheets.current);
      setPageWidth(size.width);
      setPdf(doc);
    }).catch(err => { if (!disposed) setError(err.message); });
    return () => {
      disposed = true;
      sheets.current.forEach(sheet=>sheet.remove());
      sheets.current = [];
      void loading.destroy();
      URL.revokeObjectURL(url);
    };
  }, [blob]);

  useEffect(() => {
    const el = surface.current!;
    const resize = new ResizeObserver(() => {
      if (el.clientWidth > 32) setWidth(el.clientWidth - 32);
    });
    resize.observe(el);
    return () => resize.disconnect();
  }, []);

  const fitWidth = zoom === null ? width : 0;
  const scale = zoom ?? (fitWidth && pageWidth ? fitWidth/pageWidth : 1);
  useLayoutEffect(() => {
    if (!pdf) return;
    renderedZoom.current = zoom;
    const stop = renderPages(surface.current!,sheets.current,pdf,zoom ?? 1,fitWidth,anchor.current,(n,w)=>{
      setPage(n);
      setPageWidth(w);
    });
    anchor.current = null;
    return stop;
  }, [pdf,zoom,fitWidth]);

  useImperativeHandle(controller, () => {
    const el = surface.current!;
    const view = () => snapshot(el, sheets.current, 16, renderedZoom.current);
    function read() {
      if (el.clientHeight && sheets.current[0]?.offsetHeight) lastLocation.current = view().location;
      return lastLocation.current;
    }
    return {
      element: el, read,
      async seek(target) {
        const id = ++request.current;
        function check() {
          if (id !== request.current) throw new Error("预览定位已被替换");
        }
        await waitPreview(el, () => {
          check();
          const failure = el.querySelector(':scope > [role="alert"]');
          if (failure) throw new Error(failure.textContent!);
          return !!sheets.current[0]?.offsetHeight && !!el.clientHeight;
        });
        const pages = sheets.current;
        checkLocation(target, pages.length);
        const page = target.page ?? read().page!;
        const node = pages[page - 1];
        if (target.zoom !== undefined) {
          setZoom(target.zoom);
          await waitPreview(el, () => { check(); return renderedZoom.current === target.zoom; });
        }
        let previous = "";
        await waitPreview(el, () => {
          check();
          if (!node.isConnected) throw new Error("文件已更换");
          // Mixed-size sheets acquire their true dimensions as they enter view.
          const rect = node.getBoundingClientRect(), bounds = el.getBoundingClientRect();
          reveal(el, { x: rect.x - bounds.x, y: rect.y - bounds.y, width: rect.width, height: rect.height }, target, 16);
          const visible = view().sheets.filter(s => s.y + s.height > 0 && s.y < el.clientHeight);
          for (const sheet of visible) {
            const content = pages[sheet.page - 1].firstElementChild;
            if (content?.role === "alert") throw new Error(content.textContent!);
            if (!content) return false;
          }
          const layout = JSON.stringify(visible);
          const stable = layout === previous;
          previous = layout;
          return stable;
        });
        highlight(el, view(), { ...target, page });
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        check();
        if (!el.isConnected || el.closest("[hidden]")) throw new Error("预览已关闭或隐藏");
        return read();
      },
    };
  }, [controller, blob]);

  const pageLabel = `第 ${page} 页`;
  const smaller = [...ZOOM_LEVELS].reverse().find(level => level < (zoom ?? scale));
  const larger = ZOOM_LEVELS.find(level => level > (zoom ?? scale));
  const ready = !!pdf && !error;

  function changeZoom(value: number | null, point: Point | null = null) {
    if (zoom === value) return;
    anchor.current = point;
    setZoom(value);
  }

  useEffect(() => {
    const el = surface.current!;
    function wheel(event: WheelEvent) {
      if (!event.ctrlKey || !event.deltaY) return;
      event.preventDefault();
      const level = event.deltaY > 0 ? smaller : larger;
      if (level) changeZoom(level, { x: event.clientX, y: event.clientY });
    }
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [smaller, larger, zoom]);

  function closeNote() {
    if (citation.busy) return;
    citation.reset();
    setMark(null);
    surface.current?.focus({ preventScroll: true });
  }
  useEffect(() => {
    if (mark) noteInput.current?.focus({ preventScroll: true });
  }, [mark]);

  function toggleMode() {
    if (citation.busy) return;
    closeNote();
    setAnnotating(v => !v);
    setBox(null);
    drag.current = null;
    window.getSelection()?.removeAllRanges();
  }

  useEffect(() => {
    const el = surface.current!;
    function shortcut(e: KeyboardEvent) {
      if (el.closest("[hidden]") || Array.from(document.querySelectorAll('[role="dialog"],dialog[open]'))
        .some(node => node.getClientRects().length)) return;
      if (e.isComposing || e.keyCode === 229) return;
      if (window.workBrowser && e.ctrlKey && e.shiftKey && e.code === "KeyM" && !e.repeat) {
        e.preventDefault();
        toggleMode();
      } else if (e.key === "Escape" && (drag.current || mark || annotating) &&
          !(e.target instanceof HTMLInputElement)) {
        e.stopPropagation();
        e.preventDefault();
        if (drag.current) {
          drag.current = null;
          setBox(null);
        } else if (mark) closeNote();
        else toggleMode();
      }
    }
    window.addEventListener("keydown", shortcut, true);
    return () => window.removeEventListener("keydown", shortcut, true);
  }, [mark, annotating, citation.busy]);

  function jump(next: number) {
    if (!pdf || next < 1 || next > pdf.numPages || citation.busy || citation.error) return;
    closeNote();
    anchor.current = null;
    const el = surface.current!;
    el.scrollTop += sheets.current[next-1].getBoundingClientRect().top - el.getBoundingClientRect().top - 16;
  }
  function labelFor(y:number, height=1) {
    return rangeLabel(visiblePages(sheets.current,surface.current!),y,height) ?? pageLabel;
  }
  function notePosition(bounds: DOMRect) {
    const el = surface.current!, host = el.getBoundingClientRect();
    const rect = { x: bounds.x - host.x, y: bounds.y - host.y, width: bounds.width, height: bounds.height };
    const location = locationFor(snapshot(el, sheets.current, 16, zoom), rect);
    return { label: labelFor(rect.y, rect.height), location };
  }
  function pick(event: MouseEvent<HTMLDivElement>) {
    const context = event.type === "contextmenu";
    if (annotating || (!context && event.button !== 0) || !ready || citation.busy || citation.error) return;
    const target = selectionIn(event.currentTarget, event.clientX, event.clientY, context);
    if (target.selected) {
      if (context) event.preventDefault();
      setMark(null);
      const bounds = window.getSelection()!.getRangeAt(0).getBoundingClientRect();
      onSelection({ ...target, ...notePosition(bounds) });
      return;
    }
    if (context) return;
    const text = blockText(event.target);
    if (text && event.target instanceof Element) {
      setMark({ text, ...localPoint(event.currentTarget, event), ...notePosition(event.target.getBoundingClientRect()) });
      setComment("");
    } else setMark(null);
  }
  function begin(event: PointerEvent<HTMLDivElement>) {
    if (!annotating || !ready || event.button !== 0 || !event.isPrimary || citation.busy || citation.error) return;
    if (!(event.target instanceof Element) || !event.target.closest(".nim-pdf-sheet canvas,.nim-pdf-text")) return;
    event.preventDefault();
    closeNote();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { id: event.pointerId, start: localPoint(event.currentTarget, event), text: blockText(event.target),
      rect: event.target.getBoundingClientRect() };
  }
  function update(event: PointerEvent<HTMLDivElement>, finish: boolean) {
    const origin = drag.current;
    if (!origin || origin.id !== event.pointerId) return;
    const el = event.currentTarget;
    const rect = selectionBox(origin.start, localPoint(el, event));
    const click = rect.width < 5 && rect.height < 5;
    if (!finish) {
      if (!click) setBox(rect);
      return;
    }
    drag.current = null;
    setBox(null);
    if (click && origin.text) {
      const host = el.getBoundingClientRect();
      const bounds = { x: origin.rect.x - host.x, y: origin.rect.y - host.y,
        width: origin.rect.width, height: origin.rect.height };
      const location = locationFor(snapshot(el, sheets.current, 16, zoom), bounds);
      const label = labelFor(bounds.y, bounds.height) + " · " + origin.text;
      return onRegion(el, label, {
        x: bounds.x / host.width, y: bounds.y / host.height,
        width: bounds.width / host.width, height: bounds.height / host.height,
      }, () => location, "PDF 批注内容");
    }
    if (click) {
      const { x, y } = origin.start;
      rect.x = Math.max(0, x - 80);
      rect.y = Math.max(0, y - 44);
      rect.width = Math.min(el.clientWidth, x + 80) - rect.x;
      rect.height = Math.min(el.clientHeight, y + 44) - rect.y;
    }
    if (rect.width < 2 || rect.height < 2) return;
    const { width: w, height: h } = el.getBoundingClientRect();
    requestAnimationFrame(() => {
      if (el.isConnected && !el.closest("[hidden]")) onRegion(el, labelFor(rect.y,rect.height), {
        x: rect.x / w, y: rect.y / h, width: rect.width / w, height: rect.height / h,
      }, regionLocator(snapshot(el, sheets.current, 16, zoom), el, visiblePages(sheets.current, el)));
    });
  }

  return (
    <div className="nim-pdf" onKeyDown={e => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.nativeEvent.isComposing) return;
      if (e.ctrlKey && ["+", "=", "-", "0"].includes(e.key)) {
        e.preventDefault();
        const level = e.key === "0" ? 1 : e.key === "-" ? smaller : larger;
        if (level) changeZoom(level);
        return;
      }
      if (e.ctrlKey || e.altKey || e.metaKey) return;
      switch (e.key) {
        case "PageUp": case "ArrowLeft": jump(page - 1); break;
        case "PageDown": case "ArrowRight": jump(page + 1); break;
        case "Home": jump(1); break;
        case "End": jump(pdf?.numPages ?? 1); break;
        default: return;
      }
      e.preventDefault();
    }}>
      <div className="nim-pdf-tools" role="group" aria-label="PDF 阅读">
        <button type="button" title="上一页" aria-label="上一页" disabled={page <= 1} onClick={() => jump(page - 1)}><IconChevronLeft /></button>
        <input key={page} aria-label="页码" inputMode="numeric" defaultValue={page} onFocus={e => e.target.select()}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) { e.stopPropagation(); return; }
            if (e.key === "Enter") e.currentTarget.blur();
            if (e.key === "Escape") { e.stopPropagation(); e.currentTarget.value = String(page); e.currentTarget.blur(); }
          }}
          onBlur={e => {
            const value = Number(e.target.value);
            if (Number.isInteger(value)) jump(value);
            e.target.value = String(page);
          }}
        />
        <span>/ {pdf?.numPages ?? "…"}</span>
        <button type="button" title="下一页" aria-label="下一页" disabled={!pdf || page >= pdf.numPages} onClick={() => jump(page + 1)}><IconChevronRight /></button>
        <i />
        <button type="button" title="缩小 (Ctrl −)" aria-label="缩小" disabled={!smaller} onClick={() => changeZoom(smaller!)}><IconMinus /></button>
        <button type="button" title="恢复到 100% (Ctrl 0)" onClick={() => changeZoom(1)}>{Math.round(scale * 100)}%</button>
        <button type="button" title="放大 (Ctrl +)" aria-label="放大" disabled={!larger} onClick={() => changeZoom(larger!)}><IconPlus /></button>
        <button type="button" title="适应宽度" aria-label="适宽" aria-pressed={zoom === null} onClick={() => changeZoom(null)}><IconArrowsHorizontal/></button>
        {window.workBrowser && <button type="button" title="点击文字或拖动框选，Esc 退出 (Ctrl+Shift+M)" aria-label="批注"
          aria-pressed={annotating} aria-keyshortcuts="Control+Shift+M" onClick={toggleMode}><IconMessagePlus /></button>}
      </div>
      <div className="nim-pdf-view">
        <div className="nim-pdf-scroll" tabIndex={0} ref={surface} aria-label={pageLabel} aria-busy={!ready && !error}
          data-annotating={annotating}
          onScroll={e => e.currentTarget.parentElement?.querySelector(".nim-preview-highlight")?.remove()}
          onMouseUp={pick} onContextMenu={pick} onPointerDown={begin} onPointerMove={e => update(e, false)} onPointerUp={e => update(e, true)}
          onLostPointerCapture={() => { drag.current = null; setBox(null); }}>
          {error && <p role="alert">PDF 打开失败，{error}</p>}
          {!error && !ready && <span role="status">正在渲染…</span>}
        </div>
        {box && <div className="nim-pdf-box" style={{ left: box.x, top: box.y, width: box.width, height: box.height }} />}
        {mark && <form className="nim-pdf-note" aria-busy={citation.busy} style={{
          left: `clamp(8px, ${mark.x - 146}px, 100% - 308px)`,
          top: `clamp(6px, ${mark.y + (mark.y > (surface.current?.clientHeight ?? 0) / 2 ? -166 : 16)}px, 100% - 158px)`,
        }} onSubmit={e => {
          e.preventDefault();
          if (voice.active || surface.current?.closest("[hidden]")) return;
          void citation.submit(
            () => onCite(reference, `${mark.label} · ${mark.text}`, comment.trim() || undefined, mark.location),
            () => setMark(null),
          );
        }}>
          <blockquote><b>{mark.label}</b> {mark.text}</blockquote>
          <textarea ref={noteInput} rows={2} readOnly={citation.busy} aria-label="PDF 批注内容" placeholder="添加批注…" title="Enter 引用，Shift + Enter 换行" {...voice.field}
            onKeyDown={e => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) { e.stopPropagation(); return; }
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }
            }} />
          {citation.error && <small role="alert" title={citation.error}>{citation.error}</small>}
          {voice.controls}
          <button type="button" disabled={citation.busy} aria-label="取消" title="取消（Esc）" onClick={closeNote}><IconX/></button>
          <button type="submit" disabled={citation.busy || voice.active} aria-label="引用到对话" title="引用到对话（Enter）"><IconArrowUp/></button>
        </form>}
      </div>
    </div>
  );
}
