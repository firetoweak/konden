import { rangeLabel, readingIndex, visiblePages, type VisiblePage } from "./pageFlow";

export type SourceRange = { start: number; end: number };
export type PreviewRect = { x: number; y: number; width: number; height: number };
export type PreviewAnchor = { selector: string; text: string; inset?: number };
export function parseAnchor(value: unknown): PreviewAnchor | undefined {
  if (!value || typeof value !== "object") return;
  const { selector, text, inset } = value as PreviewAnchor;
  if (typeof selector !== "string" || !selector.trim() || selector.length > 384 ||
      typeof text !== "string" || text.length > 160 || /[\x00-\x1f]/.test(selector + text) ||
      (inset !== undefined && (!Number.isFinite(inset) || inset < 0 || inset > 1))) return;
  return inset === undefined ? { selector, text } : { selector, text, inset };
}
/** All fractions are relative to the page, never the current viewport. */
export type PreviewLocation = {
  page?: number;
  pages?: number;
  zoom?: number | null;
  offset?: number;
  rect?: PreviewRect;
  anchor?: PreviewAnchor;
};
export type PreviewHandle = {
  element: HTMLElement;
  read(): PreviewLocation;
  seek(location: PreviewLocation): Promise<PreviewLocation>;
  busy?(): boolean;
  hasInput?(): boolean;
  htmlTitle?(): string | undefined;
};
export type PreviewController = (handle: PreviewHandle | null) => void;

// Only the visible sheets cross the sandbox boundary. Coordinates are CSS pixels
// relative to the captured viewport, including negative offsets after scrolling.
type Sheet = PreviewRect & { page: number };
export type Snapshot = { location: PreviewLocation; sheets: Sheet[] };

const clamp = (n: number) => Math.max(0, Math.min(n, 1));

export function snapshot(host: HTMLElement, pages: HTMLElement[], inset: number, zoom: number | null): Snapshot {
  const index = readingIndex(pages, host, inset);
  const view = host.getBoundingClientRect();
  const rect = pages[index].getBoundingClientRect();
  return {
    location: { page: index + 1, pages: pages.length, zoom, offset: clamp((view.top + inset - rect.top) / rect.height) },
    sheets: visiblePages(pages, host).map(({ page, x, top, width, height }) => ({ page, x, y: top, width, height })),
  };
}

export function checkLocation(target: PreviewLocation, count: number) {
  const { page, offset, rect, zoom } = target;
  if (target.anchor !== undefined && !parseAnchor(target.anchor)) throw new Error("网页元素位置无效");
  if (page !== undefined && (!Number.isInteger(page) || page < 1 || page > count)) {
    throw new Error(`页码超出范围，共 ${count} 页`);
  }
  if (zoom != null && (!Number.isFinite(zoom) || zoom < 0.25 || zoom > 4)) throw new Error("缩放范围为 25% 至 400%");
  if (offset !== undefined && (!Number.isFinite(offset) || offset !== clamp(offset))) throw new Error("页内位置无效");
  if (rect !== undefined && (!rect || ![rect.x, rect.y, rect.width, rect.height].every(Number.isFinite) ||
      rect.x < 0 || rect.y < 0 || rect.width <= 0 || rect.height <= 0 ||
      rect.x + rect.width > 1.000001 || rect.y + rect.height > 1.000001)) throw new Error("选区超出页面范围");
}

/** Treat sandbox replies as untrusted. Never pass extra properties to a quote. */
export function parseSnapshot(value: Snapshot): Snapshot | undefined {
  const { page, pages, zoom, offset } = value?.location ?? {};
  if (!Number.isSafeInteger(pages) || !pages || pages < 1 || !Number.isInteger(page) || !page || page < 1 || page > pages ||
      !(zoom === null || (Number.isFinite(zoom) && zoom! > 0)) ||
      offset === undefined || !Number.isFinite(offset) || offset !== clamp(offset) ||
      !Array.isArray(value.sheets) || !value.sheets.length || value.sheets.length > pages) return;
  const sheets: Sheet[] = [];
  for (const box of value.sheets) {
    if (!box || !Number.isInteger(box.page) || box.page < 1 || box.page > pages ||
        ![box.x, box.y, box.width, box.height].every(Number.isFinite) || box.width <= 0 || box.height <= 0) return;
    const { page, x, y, width, height } = box;
    sheets.push({ page, x, y, width, height });
  }
  return { location: { page, pages, zoom, offset }, sheets };
}

// A quote spanning more than one sheet keeps its full text and page-range label.
// Its single jump target is the first portion actually intersecting a sheet.
export function locationFor(view: Snapshot, rect: PreviewRect): PreviewLocation {
  for (const sheet of view.sheets) {
    const x = clamp((rect.x - sheet.x) / sheet.width);
    const y = clamp((rect.y - sheet.y) / sheet.height);
    const width = clamp((rect.x + rect.width - sheet.x) / sheet.width) - x;
    const height = clamp((rect.y + rect.height - sheet.y) / sheet.height) - y;
    if (width > 0 && height > 0) return {
      ...view.location, page: sheet.page, offset: y, rect: { x, y, width, height },
    };
  }
  return view.location;
}

export function regionLocator(view: Snapshot, element: HTMLElement, labels?: VisiblePage[]) {
  const { width, height } = element.getBoundingClientRect();
  return (r: PreviewRect) => {
    const rect = { x: r.x * width, y: r.y * height, width: r.width * width, height: r.height * height };
    const where = locationFor(view, rect);
    return labels?.length ? { ...where, label: rangeLabel(labels, rect.y, rect.height) } : where;
  };
}

export function reveal(host: HTMLElement, sheet: PreviewRect, target: PreviewLocation, inset: number) {
  const { rect, page, offset } = target;
  if (rect) {
    host.scrollLeft += sheet.x + (rect.x + rect.width / 2) * sheet.width - host.clientWidth / 2;
    host.scrollTop += sheet.y + Math.max(-inset, (rect.y + rect.height / 2) * sheet.height - host.clientHeight / 2);
  } else if (page !== undefined || offset !== undefined) {
    host.scrollTop += sheet.y + (offset ?? 0) * sheet.height - inset;
  }
}

export function highlight(host: HTMLElement, view: Snapshot, target: PreviewLocation) {
  const rect = target.rect;
  const sheet = view.sheets.find(s => s.page === target.page);
  if (!rect || !sheet) return;
  const marker = document.createElement("div");
  marker.className = "nim-preview-highlight";
  Object.assign(marker.style, {
    position: "absolute", pointerEvents: "none", zIndex: "2",
    left: host.offsetLeft + sheet.x + rect.x * sheet.width + "px",
    top: host.offsetTop + sheet.y + rect.y * sheet.height + "px",
    width: rect.width * sheet.width + "px", height: rect.height * sheet.height + "px",
    background: "rgba(255,191,0,.22)", outline: "2px solid #dc8f09", borderRadius: "3px",
  });
  const parent = host.parentElement!;
  parent.querySelector(".nim-preview-highlight")?.remove();
  parent.append(marker);
  marker.animate([{ opacity: 1 }, { opacity: 1, offset: .8 }, { opacity: 0 }], 2400)
    .addEventListener("finish", () => marker.remove());
}

export async function waitPreview(element: HTMLElement, ready: () => boolean) {
  const start = performance.now();
  for (;;) {
    if (!element.isConnected || element.closest("[hidden]")) throw new Error("预览已关闭或隐藏");
    if (ready()) return;
    if (performance.now() - start > 15000) throw new Error("预览尚未完成渲染，请稍后重试");
    await new Promise(resolve => setTimeout(resolve, 24));
  }
}
