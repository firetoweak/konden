import { TextLayer, type PDFDocumentProxy, type RenderTask } from "pdfjs-dist";
import { readingIndex } from "./pageFlow";

type Point = {x:number;y:number};

export function createSheets(doc:PDFDocumentProxy, size:{width:number;height:number}) {
  return Array.from({length:doc.numPages},(_,index)=>{
    const node = document.createElement("div");
    node.className = "nim-pdf-sheet";
    node.dataset.pageLabel = "第 " + (index+1) + " 页";
    node.dataset.index = String(index);
    node.dataset.width = String(size.width);
    node.dataset.height = String(size.height);
    return node;
  });
}

// Measure unknown pages as they approach the viewport. Keep their dimensions
// when releasing canvases so scrolling past a mixed-size page stays stable.
export function renderPages(el:HTMLElement, pages:HTMLElement[], doc:PDFDocumentProxy,
                            scale:number, fitWidth:number, anchor:Point|null, onPage:(n:number,width:number)=>void) {
  const bounds = el.getBoundingClientRect();
  const focus = anchor ?? {
    x:bounds.left + el.clientWidth/2,
    y:bounds.top + (el.scrollTop ? el.clientHeight/2 : 16),
  };
  const active = pages[readingIndex(pages,el,16)];
  const before = active.getBoundingClientRect();
  const layout = (node:HTMLElement) => {
    const width = Number(node.dataset.width);
    const factor = fitWidth ? fitWidth/width : scale;
    node.style.width = width*factor + "px";
    node.style.height = Number(node.dataset.height)*factor + "px";
    if(node===pages[pages.length-1]) el.style.setProperty("--last-page-height",node.style.height);
    return factor;
  };
  pages.forEach(layout);
  if (before.height && before.width && el.clientWidth) {
    const after = active.getBoundingClientRect();
    el.scrollBy(
      after.left + (focus.x-before.left)*after.width/before.width - focus.x,
      after.top + (focus.y-before.top)*after.height/before.height - focus.y,
    );
  }
  const track = () => {
    if (!el.clientHeight) return;
    const index = readingIndex(pages,el,16);
    onPage(index+1,Number(pages[index].dataset.width));
  };
  track();
  el.addEventListener("scroll",track);
  const jobs = new Map<HTMLElement, () => void>();
  function mount(node:HTMLElement) {
    let cancelled = false;
    let task: RenderTask | undefined;
    let layer: TextLayer | undefined;
    jobs.set(node, () => {
      cancelled = true;
      task?.cancel();
      layer?.cancel();
      node.replaceChildren();
    });
    async function draw() {
      const source = await doc.getPage(Number(node.dataset.index)+1);
      if (cancelled) return;
      const size = source.getViewport({scale:1});
      node.dataset.width = String(size.width);
      node.dataset.height = String(size.height);
      const nextScale = layout(node);
      const viewport = source.getViewport({scale:nextScale});
      const canvas = document.createElement("canvas");
      const density = Math.min(devicePixelRatio, Math.sqrt(16_777_216 / (viewport.width * viewport.height)));
      canvas.width = Math.ceil(viewport.width * density);
      canvas.height = Math.ceil(viewport.height * density);
      task = source.render({ canvas, viewport, transform: [density, 0, 0, density, 0, 0] });
      const text = document.createElement("div");
      text.className = "nim-pdf-text";
      text.style.setProperty("--total-scale-factor", String(nextScale * source.userUnit));
      layer = new TextLayer({ textContentSource: source.streamTextContent(), container: text, viewport });
      await Promise.all([task.promise, layer.render()]);
      if (cancelled) return;
      node.replaceChildren(canvas,text);
      track();
    }
    void draw().catch(err=>{
      if (cancelled) return;
      const alert = document.createElement("p");
      alert.role = "alert";
      alert.textContent = node.dataset.pageLabel + " 渲染失败，" + err.message;
      node.replaceChildren(alert);
    });
  }
  const observer = new IntersectionObserver(entries=>{
    for (const entry of entries) {
      const node = entry.target as HTMLElement;
      if (entry.isIntersecting) {
        if (!jobs.has(node)) mount(node);
      } else {
        jobs.get(node)?.();
        jobs.delete(node);
      }
    }
  },{root:el,rootMargin:"600px 0px"});
  pages.forEach(node=>observer.observe(node));
  return ()=>{
    el.removeEventListener("scroll",track);
    observer.takeRecords();
    observer.disconnect();
    jobs.forEach(cancel=>cancel());
  };
}
