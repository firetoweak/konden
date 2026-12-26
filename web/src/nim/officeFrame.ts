import { readingIndex, visiblePages } from "./pageFlow";
import { connectLocation, connectPreview } from "./frameTarget";
import { reveal, snapshot, waitPreview } from "./location";
import { renderAsync } from "docx-preview";
import { PptxViewer, RECOMMENDED_ZIP_LIMITS } from "@aiden0z/pptx-renderer";
import readXlsx from "read-excel-file/browser";

const host = document.getElementById("content")!;
let pages: HTMLElement[] = [];
let current = -1;
let origin = 0;
let manual: number | null = null;
let reportLocation: (()=>void) | undefined;
// Keep the final short slide scrollable to the top without padding its coordinates.
const lastSheet = new ResizeObserver(reserveEnd);
function reserveEnd() {
  const last = pages.at(-1);
  if (last) host.style.setProperty("--last-sheet", last.getBoundingClientRect().height + "px");
}
function trackEnd() {
  lastSheet.disconnect();
  if (pages.length) lastSheet.observe(pages[pages.length - 1]);
  reserveEnd();
}

function track() {
  if (!host.clientHeight || !pages.length) return;
  const visible = visiblePages(pages, host);
  parent.postMessage({type:"visible-pages", pages:visible}, "*");
  const index = readingIndex(pages, host, origin);
  if (index === current) return;
  current = index;
  parent.postMessage({type:"page", current, count:pages.length, label:pages[current].dataset.pageLabel}, "*");
}

function go(index:number) {
  if (!pages[index]) return;
  host.scrollTop += pages[index].getBoundingClientRect().top - host.getBoundingClientRect().top - origin;
  track();
}

function setupWordZoom() {
  const levels = [0.25,0.5,0.75,1,1.25,1.5,1.75,2,2.5,3,4];
  let scale = 1;
  let lastWidth = 0;

  function resize(x = host.clientWidth/2, y = origin) {
    if (!pages.length || host.clientWidth<=32) return;
    lastWidth = host.clientWidth;
    const page = pages[Math.max(current,0)];
    const before = page.getBoundingClientRect();
    const width = Math.max(...pages.map(p=>p.offsetWidth));
    if (!width || !before.width || !before.height) return;
    scale = manual ?? (lastWidth-32)/width;
    for (const p of pages) p.style.zoom = String(scale);
    const after = page.getBoundingClientRect();
    host.scrollBy(
      after.left+(x-before.left)*after.width/before.width-x,
      after.top+(y-before.top)*after.height/before.height-y,
    );
    parent.postMessage({type:"word-scale",scale,fit:manual===null},"*");
    track();
    reportLocation?.();
  }
  function zoom(action:string,x?:number,y?:number) {
    if (action==="fit") manual = null;
    else if (action==="reset") manual = 1;
    else {
      const next = action==="in" ? levels.find(v=>v>scale+0.001) :
        [...levels].reverse().find(v=>v<scale-0.001);
      if (!next) return;
      manual = next;
    }
    resize(x,y);
  }
  window.addEventListener("message",e=>{
    if (e.source===parent && e.data?.type==="word-zoom") zoom(e.data.action,e.data.x,e.data.y);
  });
  host.addEventListener("wheel",e=>{
    if (!e.ctrlKey || !e.deltaY) return;
    e.preventDefault();
    zoom(e.deltaY<0?"in":"out",e.clientX,e.clientY);
  },{passive:false});
  resize();
  new ResizeObserver(()=>{
    if (host.clientWidth && host.clientWidth!==lastWidth && manual===null) resize();
  }).observe(host);
  return resize;
}

async function load(blob: Blob, kind: string) {
  host.style.scrollbarGutter = "stable";
  let viewer: PptxViewer | undefined;
  let resizeWord: (() => void) | undefined;
  if (kind === "pptx") {
    viewer = new PptxViewer(host,{fitMode:"contain",scrollContainer:host,externalMedia:"block",zipLimits:RECOMMENDED_ZIP_LIMITS});
    viewer.addEventListener("rendercomplete", () => {
      pages = Array.from(host.querySelectorAll<HTMLElement>(":scope > [data-slide-index]"));
      pages.forEach((p,i)=>p.dataset.pageLabel = "第 " + (i+1) + " 张");
      trackEnd();
      go(Math.max(0,current));
      reportLocation?.();
    });
    await viewer.open(await blob.arrayBuffer(), {renderMode:"list",listOptions:{windowed:true}});
  } else if (kind === "docx") {
    await renderAsync(blob, host, undefined, { renderAltChunks:false, useBase64URL:true, ignoreLastRenderedPageBreak:false });
    pages = Array.from(host.querySelectorAll<HTMLElement>("section.docx"));
    origin = 14;
    pages.forEach((p,i)=>p.dataset.pageLabel = "预览第 " + (i+1) + " 页");
    resizeWord = setupWordZoom();
  } else {
    const sheets = await readXlsx(await blob.arrayBuffer());
    pages = sheets.map(({data,sheet}) => {
      const section = document.createElement("section");
      section.dataset.pageLabel = sheet;
      section.className = "sheet";
      const title = document.createElement("strong");
      title.textContent = sheet;
      const table = document.createElement("table");
      const colName = (i:number):string => (i>=26 ? colName(Math.floor(i/26)-1) : "") + String.fromCharCode(65+i%26);
      const header = table.createTHead().insertRow();
      header.insertCell();
      const cols = data.reduce((v,row)=>Math.max(v,row.length),0);
      for(let c=0;c<cols;c++) header.insertCell().textContent=colName(c);
      const body = table.createTBody();
      data.forEach((row, i)=>{
        const tr = body.insertRow();
        tr.insertCell().textContent=String(i+1);
        row.forEach((v,j)=>{
          const cell=tr.insertCell();
          cell.textContent=v instanceof Date ? v.toLocaleDateString("zh-CN") : String(v??"");
          cell.dataset.cell=colName(j)+(i+1);
        });
      });
      section.append(title,table);
      return section;
    });
    host.replaceChildren(...pages);
    trackEnd();
  }
  if (!pages.length) throw new Error("没有可显示的内容");
  host.addEventListener("scroll",track);
  new ResizeObserver(track).observe(host);
  document.addEventListener("keydown", e => {
    if (e.isComposing || (e.key!=="PageDown" && e.key!=="PageUp")) return;
    e.preventDefault();
    go(current + (e.key==="PageDown" ? 1 : -1));
  });
  go(0);
  reportLocation = connectLocation(host, () => snapshot(host, pages, origin, manual), async (target, index) => {
    if (target.zoom !== undefined && target.zoom !== manual) {
      manual = target.zoom;
      if (viewer) await viewer.setZoom((manual ?? 1) * 100);
      else if (resizeWord) resizeWord();
      else {
        for (const p of pages) p.style.zoom = String(manual ?? 1);
        reserveEnd();
      }
    }
    const position = () => reveal(host, pages[index].getBoundingClientRect(), target, origin);
    position();
    if (viewer) {
      const slides = viewer;
      await waitPreview(host, () => !slides.isRendering && slides.isSlideMounted(index));
      position();
    }
    track();
  });
}

window.addEventListener("message", async e=>{
  if (e.source !== parent) return;
  const {type,blob,kind,index}=e.data;
  try {
    if(type==="open") await load(blob,kind);
    if(type==="page" && Number.isInteger(index)) go(index);
  } catch(error) {
    parent.postMessage({type:"error",message:String(error).slice(0,240)},"*");
  }
});
function block(target: Element) {
  return target.closest<HTMLElement>("[data-cell],img,svg,[data-node-id],td,p,h1,h2,h3,li") ?? target;
}
host.addEventListener("click",e=>e.preventDefault(),true);
connectPreview(target=>{
  const node=block(target);
  const value=node.textContent?.trim() || node.getAttribute("alt") || "图形";
  const cell=node.getAttribute("data-cell");
  const rect=node.getBoundingClientRect();
  const section=node.closest<HTMLElement>("[data-page-label]");
  const origin=section?.getBoundingClientRect();
  const position=cell || "左上 "+Math.round(rect.left-(origin?.left ?? -host.scrollLeft))+", "+Math.round(rect.top-(origin?.top ?? -host.scrollTop));
  const page=section?.dataset.pageLabel ?? pages[current]?.dataset.pageLabel;
  return {node,text:page+" · "+position+" · "+value.slice(0,1200)};
}, host);
