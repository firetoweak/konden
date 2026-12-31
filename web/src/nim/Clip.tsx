import { useRef, useState } from "react";
import { Region } from "./Region";
import type { PreviewLocation, PreviewRect } from "./location";

type Locate = (rect:PreviewRect)=>PreviewLocation & {label?:string};
export type OnRegion = (element:HTMLElement,label:string,initialRect?:PreviewRect,locate?:Locate,elementField?:string)=>void | Promise<void>;
export type OnClip = (name:string,text:string,comment:string,file:File,location?:PreviewLocation)=>Promise<void>;

export function useClip(key:string, name:string, badge:number, onClip?:OnClip) {
  const [clip,setClip]=useState<{key:string;src:string;label:string;initialRect?:PreviewRect;bounds:DOMRect;locate?:Locate;elementField?:string}>();
  const [notice,setNotice]=useState("");
  const [capturing,setCapturing]=useState(false);
  const active = clip?.key===key && !!onClip;
  const busyRef = useRef(false);
  const activeRef = useRef(false);
  activeRef.current = active;
  const generation = useRef(0);

  const capture:OnRegion=async(element,label,initialRect,locate,elementField)=>{
    if(!window.workBrowser || !onClip || busyRef.current || activeRef.current) return;
    busyRef.current = true;
    const ticket = ++generation.current;
    setCapturing(true);
    setNotice("");
    const bounds=element.getBoundingClientRect();
    const {x,y,width,height}=bounds;
    try {
      const src=await window.workBrowser.capture({x,y,width,height});
      if (generation.current === ticket && element.isConnected && !element.closest("[hidden]")) {
        activeRef.current = true;
        setClip({key,src,label,bounds,initialRect,locate,elementField});
      }
    } catch(error){
      if (generation.current === ticket) {
        setNotice(error instanceof Error ? error.message : "无法截取预览");
      }
    } finally {
      if (generation.current === ticket) {
        busyRef.current = false;
        setCapturing(false);
      }
    }
  };
  const reset=()=>{
    generation.current++;
    busyRef.current = false;
    activeRef.current = false;
    setCapturing(false);
    setClip(undefined);
    setNotice("");
  };
  const layer=active ? (
    <div style={{position:"fixed",left:clip!.bounds.left,top:clip!.bounds.top,width:clip!.bounds.width,height:clip!.bounds.height,zIndex:35}}>
      <Region initialRect={clip!.initialRect} src={clip!.src} onCancel={reset} badge={badge}
        submitLabel={clip!.elementField ? "引用到对话" : undefined} elementField={clip!.elementField}
        onConfirm={async(file,comment,ratio)=>{
          const {label=clip!.label,...location}=clip!.locate?.(ratio) ?? {};
          await onClip!(name, label + " · 批注时的可见页面，蓝框标出选区", comment, file, clip!.locate ? location : undefined);
          reset();
        }}/>
    </div>
  ) : notice && <button type="button" role="alert" onClick={reset}>{notice}</button>;
  return {capture,layer,reset,active,capturing};
}
