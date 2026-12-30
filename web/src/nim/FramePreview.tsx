import { usePreviewCitation } from "../features/conversation/usePreviewCitation";
import { rangeLabel, type VisiblePage } from "./pageFlow";
import { useCommentVoice } from "../features/conversation/CommentVoice";
import { IconArrowsHorizontal, IconMessagePlus, IconArrowUp, IconX, IconMinus, IconPlus } from "@tabler/icons-react";
import { useImperativeHandle, useLayoutEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";
import type { OnRegion } from "./Clip";
import { checkLocation, highlight, locationFor, parseAnchor, parseSnapshot, regionLocator, waitPreview,
  type PreviewAnchor, type PreviewController, type PreviewLocation, type Snapshot } from "./location";
import { contextLabel } from "./mockup/regionContext";
import { webAddress } from "./webQuote";
import { cleanTitle } from "./mockup";
import "./artifact.css";

type Point = {x:number;y:number};
type Rect = Point & {width:number;height:number};
type Target = {text:string; rect:Rect; location?: PreviewLocation};
type Sheet = {current:number;count:number;label:string};
export type PreviewProps = {
  frameName?: string;
  reference:string;
  onCite:(name:string,text:string,comment?:string,location?:PreviewLocation)=>void | Promise<void>;
  onRegion:OnRegion;
  controller?:PreviewController;
  pins?: {index:number; location:PreviewLocation}[];
  nextBadgeNumber?:number;
  annotatingDisabled?:boolean;
  onLink?:(url: URL)=>void;
};

function position(e:PointerEvent) {
  const r=e.currentTarget.getBoundingClientRect();
  return {x:Math.max(0, Math.min(e.clientX-r.left,r.width)),y:Math.max(0,Math.min(e.clientY-r.top,r.height))};
}
function box(a:Point,b:Point) {
  return {x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),width:Math.abs(a.x-b.x),height:Math.abs(a.y-b.y)};
}
function validRect(r:Rect) {
  return r && [r.x,r.y,r.width,r.height].every(Number.isFinite) && r.width>=0 && r.height>=0;
}

let pinRequest=0;
function HtmlPins({frame,pins,added}:{
  frame:{current:HTMLIFrameElement|null};
  pins:NonNullable<PreviewProps["pins"]>;
  added?:{index:number;rect:Rect};
}) {
  const [boxes,setBoxes]=useState<Rect[]>([]);
  useLayoutEffect(()=>{
    const el=frame.current!;
    const id=++pinRequest;
    const locations=pins.map(({location:{anchor,rect}})=>({anchor:parseAnchor(anchor),rect}));
    const show=()=>el.contentWindow?.postMessage({type:"nim-pins",id,locations},"*");
    function receive(event:MessageEvent){
      if(event.source!==el.contentWindow || event.data?.type!=="nim-pin-boxes" || event.data.id!==id) return;
      const {boxes}=event.data;
      if(Array.isArray(boxes) && boxes.length===pins.length) setBoxes(boxes);
    }
    setBoxes([]);
    if(!pins.length) return;
    window.addEventListener("message",receive);
    el.addEventListener("load",show);
    show();
    return ()=>{
      window.removeEventListener("message",receive);
      el.removeEventListener("load",show);
      el.contentWindow?.postMessage({type:"nim-pins",locations:[]},"*");
    };
  },[frame,pins]);
  const width=frame.current?.clientWidth ?? 0, height=frame.current?.clientHeight ?? 0;
  const placed:Point[]=[];
  const targets=pins.map(({index},i)=>({index,rect:boxes[i]}));
  if(added) targets.push(added);
  return <>{targets.map(({index,rect:r})=>{
    if(!validRect(r) || r.x>=width || r.y>=height || r.x+r.width<=0 || r.y+r.height<=0) return null;
    const left=r.x>=28;
    let x=Math.max(2,Math.min(width-28,r.x-(left?26:6)));
    let y=Math.max(2,Math.min(height-26,r.y-(left?8:26)));
    const step=left ? -26 : 26;
    const edge=x;
    while(placed.some(p=>Math.abs(p.x-x)<26 && Math.abs(p.y-y)<24)){
      x+=step;
      if(x<2 || x+26>width) {x=edge; y+=r.y<height/2 ? 24 : -24;}
    }
    placed.push({x,y});
    return <span className="nim-html-pin" key={index} style={{left:x,top:y}}>{index}</span>;
  })}</>;
}
const noPins:NonNullable<PreviewProps["pins"]>=[];
export function FramePreview({src,title,frameName,reference,onCite,onRegion,open,toolbar,controller,pins=noPins,nextBadgeNumber,annotatingDisabled,onLink}:PreviewProps & {
  src:string; title:string; open?:{kind:string;blob:Blob};
  toolbar?:(page:Sheet, go:(index:number)=>void)=>ReactNode;
}) {
  const frame=useRef<HTMLIFrameElement>(null);
  const overlay=useRef<HTMLDivElement>(null);
  const start=useRef<Point|null>(null);
  const [page,setPage]=useState<Sheet>();
  const [word,setWord]=useState<{scale:number;fit:boolean}>();
  const visiblePages=useRef<VisiblePage[]>([]);
  const view=useRef<Snapshot | undefined>(undefined);
  const reading=useRef<PreviewAnchor | undefined>(undefined);
  const htmlTitle=useRef<string | undefined>(undefined);
  const editing=useRef(false);
  const hasInput=useRef(false);
  const region=useRef<{id:number;items:unknown}>({id:0,items:[]});
  const failure=useRef("");
  const request=useRef(0);
  const reply=useRef<{id:number; error?:string; resolved?:Rect} | undefined>(undefined);
  const [error,setError]=useState("");
  const [mode,setMode]=useState(false);
  const [capturing,setCapturing]=useState(false);
  const [hover,setHover]=useState<Rect>();
  const [drag,setDrag]=useState<Rect>();
  const [selection,setSelection]=useState<Target>();
  const [mark,setMark]=useState<Target>();
  const [note,setNote]=useState("");
  const citation = usePreviewCitation();
  const voice = useCommentVoice(note, setNote, mark, undefined, citation.busy);
  const pendingUntil=useRef(0);
  const label=page?.label ?? "HTML";
  function selectionLabel(rect:Rect) {
    return rangeLabel(visiblePages.current,rect.y,rect.height) || label;
  }
  const send=(message:object)=>frame.current?.contentWindow?.postMessage(message,"*");
  useLayoutEffect(()=>{
    request.current++;
    failure.current="";
    view.current=undefined;
    reading.current=undefined;
    htmlTitle.current=undefined;
    editing.current=false;
    hasInput.current=false;
    pendingUntil.current=0;
  },[src,open?.blob]);
  useImperativeHandle(controller,()=>{
    const el=frame.current!;
    return {
      element:el,
      htmlTitle:open ? undefined : ()=>htmlTitle.current || undefined,
      read:()=>reading.current ? {...view.current?.location,anchor:reading.current} : view.current?.location ?? {},
      hasInput:()=>hasInput.current,
      busy:()=>!!start.current || performance.now()<pendingUntil.current ||
        el.parentElement?.hasAttribute("data-capturing")===true ||
        (editing.current && document.activeElement===el) ||
        !!el.parentElement?.querySelector(".nim-note, .nim-selection-action"),
      async seek(target){
        const id=++request.current;
        function check(){
          if(id!==request.current) throw new Error("预览定位已被替换");
          if(failure.current) throw new Error(failure.current);
        }
        await waitPreview(el,()=>{check();return !!view.current && !!el.clientHeight});
        const current=view.current!.location;
        checkLocation(target,current.pages!);
        // An incoming workspace target may also contain its path and revision.
        // The embedded document only needs page coordinates.
        const {page,zoom,offset,rect}=target;
        const anchor=!open ? parseAnchor(target.anchor) : undefined;
        el.parentElement?.querySelector(".nim-preview-highlight")?.remove();
        send({type:"preview-seek",id,target:{page,zoom,offset,rect:anchor ? undefined : rect,anchor}});
        await waitPreview(el,()=>{check();return reply.current?.id===id});
        if(reply.current?.error) throw new Error(reply.current.error);
        const resolved=reply.current?.resolved;
        const chosen=resolved && locationFor(view.current!,resolved);
        if(anchor && anchor.inset===undefined && !chosen?.rect) throw new Error("无法确认原批注元素。");
        if(chosen || !anchor) highlight(el,view.current!,chosen ?? {...target,page:target.page??current.page});
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        check();
        if(!el.isConnected || el.closest("[hidden]")) throw new Error("预览已关闭或隐藏");
        return chosen && anchor ? {...chosen,anchor} : view.current!.location;
      },
    };
  },[controller,open?.kind]);
  function clear(){
    if(citation.busy) return;
    citation.reset();
    pendingUntil.current=0;
    start.current=null;
    setHover(undefined);setDrag(undefined);setMark(undefined);setNote("");setSelection(undefined);
  }
  useLayoutEffect(()=>{
    if(annotatingDisabled) { clear(); setMode(false); }
  },[annotatingDisabled]);
  function toggle(){
    if(citation.busy) return;
    clear();
    setMode(value=>!value);
  }
  function go(index:number){
    if(!page || index<0 || index>=page.count || citation.busy || citation.error) return;
    clear();
    send({type:"page",index});
  }
  // Accept shortcuts and frame messages as soon as the preview becomes visible.
  useLayoutEffect(()=>{
    const visible=()=>frame.current && !frame.current.closest("[hidden]");
    function receive(e:MessageEvent){
      if(e.source!==frame.current?.contentWindow) return;
      const {type,text,rect,message,current,count,label:pageLabel}=e.data??{};
      if(!open && type==="nim-title" && htmlTitle.current===undefined) htmlTitle.current=cleanTitle(e.data.title);
      if(!open && type==="nim-edited") hasInput.current=true;
      if(!open && type==="nim-link" && visible() && navigator.userActivation?.isActive && typeof e.data.href==="string"){
        const url=webAddress(e.data.href);
        if(url) onLink?.(url);
        return;
      }
      if(!open && type==="nim-interaction"){
        editing.current=e.data.active===true;
        return;
      }
      if(!open && type==="nim-region" && region.current.id===e.data.id){
        if(Array.isArray(e.data.items)) region.current.items=e.data.items.slice(0,64);
        return;
      }
      if(type==="preview-location"){
        const {id,error}=e.data;
        const next=parseSnapshot(e.data.view);
        if(next) {
          const old=view.current;
          if (old && visible() && (old.location.page!==next.location.page ||
              old.location.offset!==next.location.offset || old.location.zoom!==next.location.zoom ||
              old.sheets[0].x!==next.sheets[0].x || old.sheets[0].y!==next.sheets[0].y)) {
            frame.current?.parentElement?.querySelector(".nim-preview-highlight")?.remove();
          }
          view.current=next;
          if(!open) reading.current=parseAnchor(e.data.view.location.anchor);
        }
        if(id===request.current && (next || typeof error==="string")) {
          const resolved=e.data.resolved;
          reply.current={id,error:typeof error==="string"?error.slice(0,240):undefined,
            resolved:!open && validRect(resolved) ? resolved : undefined};
        }
        return;
      }
      if(open?.kind==="docx" && type==="word-scale" && Number.isFinite(e.data.scale)){
        setWord({scale:e.data.scale,fit:e.data.fit});
        setHover(undefined);
        setSelection(undefined);
        return;
      }
      if(open && type==="visible-pages" && Array.isArray(e.data.pages)){
        visiblePages.current=e.data.pages.filter((p:VisiblePage)=>Number.isFinite(p?.top) && typeof p.label==="string");
        return;
      }
      if(open && type==="error" && typeof message==="string") {
        failure.current=message;
        setError(message);
      }
      if(open && type==="page" && Number.isInteger(current) && Number.isInteger(count) && typeof pageLabel==="string")
        setPage({current,count,label:pageLabel});
      if(annotatingDisabled || !visible() || mark) return;
      if(type==="nim-clear"){setSelection(undefined);return;}
      if(type==="nim-toggle") {toggle();return;}
      if(!validRect(rect) || typeof text!=="string" || !text.trim() || (type!=="nim-selection" && text.length>2048)) return;
      const location=view.current && locationFor(view.current,rect);
      if(type==="nim-selection" && !mode) setSelection({rect,text:page ? selectionLabel(rect)+" · "+text : text,location});
      if(!mode || start.current) return;
      if(type==="nim-hover" && performance.now()>=pendingUntil.current && overlay.current?.matches(":hover")) setHover(rect);
      // The sandbox may describe the target only after a click on the host overlay.
      if(type==="nim-mark" && performance.now()<pendingUntil.current){
        pendingUntil.current=0;
        const anchor=!open && parseAnchor(e.data.anchor);
        setHover(undefined);
        const target = {text,rect,location:anchor && location ? {...location,anchor} : location};
        if (window.workBrowser && rect.width && rect.height) capture(rect, target);
        else setMark(target);
      }
    }
    function keys(e:KeyboardEvent){
      if(annotatingDisabled || !visible() || e.isComposing || document.querySelector('[role="dialog"]') ||
        (e.target instanceof Element && e.target.closest(".nim-address"))) return;
      if(e.repeat && e.code==="KeyM") return;
      if(e.ctrlKey && e.shiftKey && e.code==="KeyM"){
        e.preventDefault();toggle();
      } else if(e.key==="Escape" && (mark || mode || selection || start.current)){
        e.preventDefault();e.stopPropagation();
        if(!mark && !selection && !start.current) setMode(false);
        clear();
      } else if(page && !mark && !(e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement)
         && (e.key==="PageDown" || e.key==="PageUp")){
        e.preventDefault(); go(page.current+(e.key==="PageDown"?1:-1));
      }
    }
    window.addEventListener("message",receive);
    window.addEventListener("keydown",keys,true);
    return ()=>{window.removeEventListener("message",receive);window.removeEventListener("keydown",keys,true)};
  },[mode,mark,selection,page,open,label,citation.busy,citation.error,annotatingDisabled,onLink]);

  useLayoutEffect(()=>{
    const el=overlay.current;
    if(!el || open?.kind!=="docx") return;
    function wheel(e:WheelEvent) {
      if(!e.ctrlKey || !e.deltaY) return;
      e.preventDefault();
      if(!mark && !start.current) send({type:"word-zoom",action:e.deltaY<0?"in":"out",x:e.offsetX,y:e.offsetY});
    }
    el.addEventListener("wheel",wheel,{passive:false});
    return ()=>el.removeEventListener("wheel",wheel);
  },[mode,mark,open?.kind]);

  function release(e:PointerEvent<HTMLDivElement>){
    const a=start.current;
    if(!a) return;
    start.current=null;
    const b=position(e), r=box(a,b);
    setDrag(undefined);setHover(undefined);
    if(window.workBrowser && Math.max(r.width,r.height)>4) capture(r);
    else {
      pendingUntil.current=performance.now()+1200;
      send({type:"nim-pick",...b});
    }
  }
  function capture(r: Rect, point?: Target) {
    const el = frame.current;
    if (!el || !el.clientWidth || !el.clientHeight) return;
    const w = el.clientWidth, h = el.clientHeight;
    if (r.x >= w || r.y >= h || r.x + r.width <= 0 || r.y + r.height <= 0) return;
    const context = region.current = {id:region.current.id+1, items:[]};
    if (!open) send({type:"nim-capture", id:context.id, region:!point});
    setCapturing(true);
    // Remove badges and the rubber band before capturing the visible frame.
    requestAnimationFrame(()=>requestAnimationFrame(async()=>{
      try {
        if (!el.isConnected || el.closest("[hidden]") || context !== region.current) return;
        const area = {x:r.x/w, y:r.y/h, width:Math.max(1,r.width)/w, height:Math.max(1,r.height)/h};
        if (point) {
          await onRegion(el, point.text, area, () => point.location ?? {}, open ? "文档批注" : "原型批注内容");
        } else {
          const locate = view.current && regionLocator(view.current,el,visiblePages.current);
          await onRegion(el,selectionLabel(r),area,
            !open && locate ? ratio=>({...locate(ratio),label:contextLabel(context.items,ratio)}) : locate);
        }
      } finally {
        if (!open) el.contentWindow?.postMessage({type:"nim-capture-end",id:context.id},"*");
        if (context === region.current) setCapturing(false);
      }
    }));
  }
  function submit(){
    if (voice.active) return;
    if(!mark || frame.current?.closest("[hidden]")) return;
    void citation.submit(() => mark.location
      ? onCite(reference,mark.text,note.trim()||undefined, mark.location)
      : onCite(reference,mark.text,note.trim()||undefined), clear);
  }
  const outline=capturing ? undefined : drag ?? mark?.rect ?? hover;
  const anchor=mark?.rect ?? selection?.rect;
  const height=frame.current?.clientHeight ?? 0;
  const above=anchor && anchor.y+anchor.height+142>height && anchor.y>height/2;
  const placement=anchor && {
    left:"clamp(10px, "+anchor.x+"px, 100% - 326px)",
    ...(above ? {bottom:Math.max(8,Math.min(height-anchor.y+9,height-138))} : {top:Math.max(8,Math.min(anchor.y+anchor.height+9,height-138))}),
  };
  return <div className="nim-artifact">
    <div className="nim-mark-tools" role="group" aria-label="预览工具">
      {page && toolbar?.(page,go)}
      {word && <div className="nim-word-zoom" role="group" aria-label="Word 缩放">
        <button type="button" aria-label="缩小" title="缩小 (Ctrl + 滚轮)" disabled={word.scale<=0.25}
          onClick={()=>send({type:"word-zoom",action:"out"})}><IconMinus size={15}/></button>
        <button type="button" title="恢复到 100%" onClick={()=>send({type:"word-zoom",action:"reset"})}>
          {Math.round(word.scale*100)}%
        </button>
        <button type="button" aria-label="放大" title="放大 (Ctrl + 滚轮)" disabled={word.scale>=4}
          onClick={()=>send({type:"word-zoom",action:"in"})}><IconPlus size={15}/></button>
        <button type="button" title="适应宽度" aria-label="适宽" aria-pressed={word.fit} onClick={()=>send({type:"word-zoom",action:"fit"})}><IconArrowsHorizontal size={16}/></button>
      </div>}
      {open && !page && !error && "正在排版…"}
      <button type="button" className="nim-pick" aria-label="批注" title={mode ? "退出批注（Esc）" : "批注（Ctrl+Shift+M）"} disabled={annotatingDisabled || citation.busy || (!!open&&!page)}
        aria-keyshortcuts="Control+Shift+M" aria-pressed={mode} onClick={toggle}><IconMessagePlus size={16}/></button>
    </div>
    {error && <div role="alert">预览失败 · {error}</div>}
    <div className="nim-preview-stage" data-capturing={capturing || undefined}>
      <iframe name={frameName} ref={frame} className={"doc-frame"+(!open?" doc-html-frame":"")} sandbox={open ? "allow-scripts" : "allow-scripts allow-forms"}
        title={title} srcDoc={src} onLoad={()=>{if(open)send({type:"open",...open})}} />
      {mode && <div className="nim-target" tabIndex={-1} ref={overlay}
        onPointerDown={e=>{
          if(mark || capturing || e.button!==0 || !e.isPrimary) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          start.current=position(e);
          setHover(undefined);
        }}
        onPointerMove={e=>{
          if(mark || capturing) return;
          if(start.current) setDrag(box(start.current,position(e)));
          else send({type:"nim-probe",...position(e)});
        }}
        onPointerLeave={()=>setHover(undefined)}
        onLostPointerCapture={()=>{if(start.current)clear()}} onPointerCancel={clear} onPointerUp={release}
        onWheel={e=>{if(!mark && !capturing && !start.current && !(word && e.ctrlKey)){setHover(undefined);send({type:"nim-scroll",x:e.deltaX,y:e.deltaY})}}}
      />}
      {outline && <div className="nim-target-box" style={{left:outline.x,top:outline.y,width:outline.width,height:outline.height}}/>}
      {!open && mode && !capturing && !drag && <HtmlPins frame={frame} pins={pins}
        added={mark && nextBadgeNumber ? {index:nextBadgeNumber,rect:mark.rect} : undefined}/>}
      {selection && !mark && <button type="button" className="nim-selection-action" aria-label="引用并批注" title="引用并批注" style={placement}
        onClick={()=>setMark(selection)}><IconMessagePlus size={16}/></button>}
      {mark && <form className="nim-note" aria-busy={citation.busy} style={placement} onSubmit={e=>{e.preventDefault();submit()}}>
        <div><span title={mark.text}>{mark.text.replace(/ · 左上 [0-9-]+, [0-9-]+ · /," · ")}</span>
          <button type="button" aria-label="取消批注" title="取消批注（Esc）" disabled={citation.busy} onClick={clear}><IconX size={15}/></button></div>
        <textarea autoFocus={!document.activeElement?.matches("textarea,input,[contenteditable=true]")} readOnly={citation.busy} aria-label={open?"文档批注":"原型批注内容"} placeholder="添加批注…" title="Enter 引用，Shift + Enter 换行" rows={2}
          ref={voice.input} {...voice.field} onKeyDown={e=>{
            if(e.key==="Enter" && !e.shiftKey && !e.nativeEvent.isComposing){e.preventDefault();submit()}
          }}/>
        <div className="nim-note-actions">{citation.error
          ? <small role="alert" title={citation.error}>{citation.error}</small>
          : citation.busy && <small>正在添加…</small>}
          {voice.controls}
          <button type="submit" disabled={citation.busy || voice.active} aria-label="引用到对话" title="引用到对话 (Enter)"><IconArrowUp size={16}/></button>
        </div>
      </form>}
    </div>
  </div>;
}
