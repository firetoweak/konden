import { checkLocation, reveal, type PreviewAnchor, type PreviewLocation, type Snapshot } from "./location";
import { readingAnchor, resolveAnchor } from "./mockup";

/** Report geometry and optional element identity without giving the host DOM access. */
export function connectLocation(
  host: HTMLElement,
  read: () => Snapshot,
  move: (target: PreviewLocation, index: number) => Promise<void | Element>,
) {
  const report = () => {
    if (host.clientHeight) parent.postMessage({ type: "preview-location", view: read() }, "*");
  };
  window.addEventListener("message", async event => {
    if (event.source !== parent || event.data?.type !== "preview-seek") return;
    const { id, target } = event.data;
    try {
      const { page, pages } = read().location;
      checkLocation(target, pages!);
      const node = await move(target, (target.page ?? page!) - 1);
      await document.fonts.ready;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const resolved = node ? node.getBoundingClientRect().toJSON() : undefined;
      parent.postMessage({ type: "preview-location", id, view: read(), resolved }, "*");
    } catch (err) {
      parent.postMessage({ type: "preview-location", id, error: String(err).slice(0, 240) }, "*");
    }
  });
  (host === document.documentElement ? window : host).addEventListener("scroll", report);
  new ResizeObserver(report).observe(host);
  report();
  return report;
}

export function connectHtmlLocation() {
  const root = document.documentElement;
  const originalZoom = document.body.style.zoom;
  let zoom: number | null = null;
  let anchor: PreviewAnchor | undefined;
  const sheet = () => ({
    page: 1, x: -window.scrollX, y: -window.scrollY,
    width: root.scrollWidth, height: root.scrollHeight,
  });
  const report = connectLocation(root, () => ({
    location: { page: 1, pages: 1, zoom, offset: window.scrollY / root.scrollHeight, anchor },
    sheets: [sheet()],
  }), async target => {
    if (target.zoom !== undefined) {
      zoom = target.zoom;
      document.body.style.zoom = zoom === null ? originalZoom : String(zoom);
    }
    if (target.anchor) {
      const node = resolveAnchor(target.anchor);
      if (node?.getClientRects().length) {
        if (target.anchor.inset === undefined) {
          node.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
          return node;
        }
        window.scrollBy({ top: node.getBoundingClientRect().top - target.anchor.inset * innerHeight, behavior: "instant" });
        return;
      }
      if (target.anchor.inset === undefined) throw new Error("无法确认原批注元素，已保留当前页面位置。");
    }
    reveal(document.scrollingElement as HTMLElement, sheet(), target, 0);
  });
  new ResizeObserver(report).observe(document.body);
  window.addEventListener("resize", report);
  // Recompute the reading anchor only after scrolling settles.
  let timer = 0;
  window.addEventListener("scroll", () => {
    anchor = undefined;
    clearTimeout(timer);
    timer = window.setTimeout(() => { anchor = readingAnchor(); report(); }, 120);
  });
}

/** Messages from the isolated preview describe a target, never an action on the host. */
export function connectPreview(describe:(target:Element)=>{node:Element; text:string}, scroller?:HTMLElement,
                               anchorOf?:(node:Element)=>PreviewAnchor | undefined) {
  const send = (type:string, data:object={}) => parent.postMessage({type,...data},"*");
  const bounds = (r:DOMRect) => ({x:r.x,y:r.y,width:r.width,height:r.height});
  window.addEventListener("message", event=>{
    if(event.source!==parent) return;
    const {type,x,y}=event.data ?? {};
    if(type==="nim-scroll") {
      (scroller ?? window).scrollBy(x,y);
      return;
    }
    if(type!=="nim-probe" && type!=="nim-pick") return;
    const target=document.elementFromPoint(x,y);
    if(!target) return;
    const {node,text}=describe(target);
    send(type==="nim-probe"?"nim-hover":"nim-mark", {
      rect:bounds(node.getBoundingClientRect()), text:text.length > 1800 ? text.slice(0,1800).replace(/[\uD800-\uDBFF]$/, "")+"…" : text,
      anchor:type==="nim-pick" ? anchorOf?.(node) : undefined,
    });
  });
  document.addEventListener("pointerdown",()=>send("nim-clear"));
  document.addEventListener("scroll",()=>send("nim-clear"),true);
  document.addEventListener("mouseup",()=>{
    const selection=getSelection();
    if(!selection?.rangeCount || selection.isCollapsed) return;
    const text=selection.toString();
    if(!text.trim()) return;
    const range=selection.getRangeAt(0);
    const node=range.startContainer.parentElement;
    if(!node) return;
    send("nim-selection",{rect:bounds(range.getBoundingClientRect()),text});
  });
  document.addEventListener("keydown",e=>{
    if (e.key==="Escape" && !e.isComposing) send("nim-clear");
    if(e.ctrlKey && e.shiftKey && e.code==="KeyM" && e.isTrusted) {
      e.preventDefault();
      send("nim-toggle");
    }
  });
}
