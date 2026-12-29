import {act, cleanup, fireEvent, render, renderHook, screen, waitFor} from "@testing-library/react";
import {afterEach, expect, test, vi} from "vitest";
import {VirtuosoMockContext} from "react-virtuoso";
import {App} from "../src/App";
import {applyDelta, insertPage, type Page} from "../src/features/conversation/pages";
import {useConversation} from "../src/features/conversation/useConversation";
import {mockViewport} from "./mockViewport";

function message(sequence:number) {
  return {sequence,id:"m"+sequence,topic:"m1",parent:sequence>1?"m"+(sequence-1):null,
    at:"2026-12-18T10:10:00Z",text:"消息 "+sequence,user:true,keepTail:false,
    branch:false};
}
function page(start:number,end:number):Page {
  const messages = Array.from({length:end-start},(_,i)=>message(start+i+1));
  return {space:"paging",revision:60,window:{start,topic:"m1",newer:end<60,info:null},
    messages:Object.fromEntries(messages.map(m=>[m.id,m]))};
}

afterEach(()=>{
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(HTMLElement.prototype,"scrollTo");
});

test("连续上翻，前插后同一行在视口内的偏移不变，到起点不再请求",async()=>{
  mockViewport(6000);
  vi.stubGlobal("matchMedia",(media:string)=>Object.assign(new EventTarget(),{media,matches:false}));
  const tail=message(60);
  const requests:string[]=[];
  vi.stubGlobal("fetch",async (url:string)=>{
    const params=new URL(url,location.href).searchParams;
    if (params.has("after")) return Response.json({space:"paging",revision:60});
    if (params.has("before")) {
      requests.push(params.get("before")!);
      const end=Number(params.get("before"))-1;
      return Response.json(page(end-20,end));
    }
    return Response.json({...page(40,60),sequence:60,head:tail.id,active:"m1",
      topics:[{id:"m1",user:true,tail:tail.id,prompt:tail,reply:null,latest:tail}]});
  });
  const {container}=render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}>
    <App/>
  </VirtuosoMockContext.Provider>);
  await screen.findByLabelText("消息");
  const viewport=container.querySelector<HTMLElement>(".viewport")!;
  Object.defineProperty(viewport,"scrollBy",{value:({top}:ScrollToOptions)=>{
    viewport.scrollTop+=top!;
    requestAnimationFrame(()=>fireEvent.scroll(viewport));
  }});
  for (const first of [41,21]) {
    viewport.scrollTop=125;
    fireEvent.scroll(viewport);
    fireEvent.scroll(viewport);
    await waitFor(()=>expect(viewport.scrollTop).toBe(2125));
    await waitFor(()=>expect(requests.at(-1)).toBe(String(first)));
    await new Promise(resolve=>requestAnimationFrame(resolve));
  }
  viewport.scrollTop=0;
  fireEvent.scroll(viewport);
  await waitFor(()=>expect(document.getElementById("msg-m1")).toBeInTheDocument());
  expect(requests).toEqual(["41","21"]);
});

test("轮询推进后重读迟到的历史页，避免显示旧内容",async()=>{
  let release!: (response:Response)=>void;
  const delayed = new Promise<Response>(resolve=>{release=resolve});
  let loading = false;
  vi.stubGlobal("fetch",async (url:string)=>{
    const params=new URL(url,location.href).searchParams;
    if (params.has("before")) {
      if (!loading) { loading=true; return delayed; }
      return Response.json({...page(0,20),revision:61});
    }
    if (!params.has("after")) return Response.json({...page(20,60),topics:[]});
    if (loading && params.get("after")==="60")
      return Response.json({space:"paging",revision:61,delta:true,since:60,topics:[],messages:{}});
    return Response.json({space:"paging",revision:Number(params.get("after"))});
  });
  const {result}=renderHook(useConversation);
  await waitFor(()=>expect(result.current.data?.revision).toBe(60));
  const pending=result.current.load({before:"21"},new AbortController().signal,"before");
  await waitFor(()=>expect(result.current.data?.revision).toBe(61));
  await act(async()=>{
    const stale=page(0,20);
    stale.messages.m20.text="旧内容";
    release(Response.json(stale));
    await pending;
  });
  expect(result.current.data?.windows["topic.m1"].messages.m20.text).toBe("消息 20");
});

test("迟到回复跨页，轮询与翻页重叠时只显示一次，旧卡片补答原位更新",()=>{
  const late={...message(61),parent:"m1",keepTail:true,user:false,text:"迟到"};
  const change={delta:true as const,since:60,messages:{m61:late}};
  const history=page(0,48);
  const path=page(0,2);
  path.window={...path.window,topic:"m2",newer:false};
  const browsing=applyDelta(insertPage(insertPage({},history),path),change);
  expect(browsing["topic.m1"].messages).toEqual(history.messages);
  expect(browsing["topic.m2"].messages).toEqual(path.messages);
  const edit={...message(2),text:"编辑"};
  const updated=applyDelta(browsing,{delta:true,since:61,messages:{m2:edit}});
  expect(updated["topic.m2"].messages.m2.text).toBe("编辑");
  expect(updated["topic.m1"].messages.m2.text).toBe("编辑");
  let windows=applyDelta(insertPage({},page(20,60)),change);
  const rows=()=>Object.values(windows["topic.m1"].messages).sort((a,b)=>a.sequence-b.sequence);
  expect(rows()[0].sequence).toBe(21);
  windows=insertPage(windows,page(0,20),"before");
  windows=applyDelta(windows,change);
  const question={owner:"main",id:"q",answer:"同意"};
  windows=applyDelta(windows,{...change,since:61,messages:{m61:{...late,question}}});
  expect(rows().map(r=>r.sequence)).toEqual(Array.from({length:61},(_,i)=>i+1));
  expect(rows().at(-1)?.question).toEqual(question);
  expect(rows()[0].text).toBe("消息 1");
});

test("跨页补收保留历史窗口，从已读窗口末尾连续向后加载",async()=>{
  mockViewport(4800);
  vi.stubGlobal("matchMedia",(media:string)=>Object.assign(new EventTarget(),{media,matches:false}));
  const snapshot=(end:number)=>{
    const latest=message(end);
    const tail=page(end-48,end);
    for (const row of Object.values(tail.messages)) row.user=false;
    return {...tail,revision:end,sequence:end,head:latest.id,active:"m1",topics:[{id:"m1",user:true,tail:latest.id,prompt:latest,reply:null,latest}]};
  };
  let revision=60, caughtUp=false;
  const newer:string[]=[];
  vi.stubGlobal("fetch",async (url:string)=>{
    const params=new URL(url,location.href).searchParams;
    if (params.get("index")==="history") {
      const rows=Object.values(snapshot(revision).messages);
      return Response.json({space:"paging",entries:rows,more:false});
    }
    if (params.has("newer")) {
      newer.push(params.get("newer")!);
      const next=page(60,108);
      return Response.json({...next,revision:157,window:{...next.window,newer:true}});
    }
    if (Number(params.get("after"))!==revision) return Response.json(snapshot(revision));
    caughtUp=params.get("after")==="157";
    return Response.json({space:"paging",revision});
  });
  const {container}=render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}>
    <App/>
  </VirtuosoMockContext.Provider>);
  await screen.findByLabelText("消息");
  const viewport=container.querySelector<HTMLElement>(".viewport")!;
  await waitFor(()=>expect(viewport.scrollTop).toBe(4200));
  viewport.scrollTop=1017;
  fireEvent.scroll(viewport);
  await waitFor(()=>expect(document.getElementById("msg-m23")).toBeInTheDocument());
  revision=157;
  await waitFor(()=>expect(caughtUp).toBe(true));
  expect(document.getElementById("msg-m23")).toBeInTheDocument();
  expect(viewport.scrollTop).toBe(1017);
  expect(newer).toEqual([]);
  viewport.scrollTop=4600;
  fireEvent.scroll(viewport);
  await waitFor(()=>expect(newer).toEqual(["60"]));
  const bottom = screen.getByRole("button",{name:"回到底部"});
  expect(bottom.closest("form")).toBeNull();
  expect(bottom).toHaveTextContent(/^$/);
  fireEvent.click(bottom);
  await waitFor(()=>expect(document.getElementById("msg-m157")).toBeInTheDocument());
  await waitFor(()=>expect(screen.queryByLabelText("回到底部")).toBeNull());
  revision=222;
  await waitFor(()=>expect(document.getElementById("msg-m222")).toBeInTheDocument());
});

test("底部行延迟增高时跟随，向上阅读后再增高不抢位置，手动到底恢复跟随",async()=>{
  mockViewport(1000);
  vi.stubGlobal("matchMedia",(media:string)=>Object.assign(new EventTarget(),{media,matches:false}));
  const latest=message(10);
  const snapshot={...page(0,10),window:{start:0,topic:"m1",newer:false,info:null},
    sequence:10,head:latest.id,active:"m1",
    topics:[{id:"m1",user:true,tail:latest.id,prompt:latest,reply:null,latest}]};
  vi.stubGlobal("fetch",async ()=>Response.json(snapshot));
  const observers=new Map<Element,ResizeObserverCallback>();
  vi.stubGlobal("ResizeObserver",class {
    constructor(private callback:ResizeObserverCallback) {}
    observe(el:Element){observers.set(el,this.callback)}
    unobserve(el:Element){observers.delete(el)}
    disconnect(){}
  });
  const {container}=render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}>
    <App/>
  </VirtuosoMockContext.Provider>);
  await screen.findByLabelText("消息");
  const viewport=container.querySelector<HTMLElement>(".viewport")!;
  const footer=viewport.querySelector(".thread-end")!.parentElement!;
  let height=1000, top=400;
  Object.defineProperty(footer,"offsetParent",{value:viewport});
  vi.spyOn(footer,"getBoundingClientRect").mockImplementation(()=>new DOMRect(0,0,800,height-1000));
  Object.defineProperties(viewport,{
    clientHeight:{value:600},scrollHeight:{get:()=>height},
    scrollTop:{get:()=>top,set:(value:number)=>{top=Math.min(value,height-600)}},
  });
  fireEvent.scroll(viewport);
  const grow=async()=>act(async()=>{
    height+=200;
    observers.get(footer)!([{target:footer} as ResizeObserverEntry],{} as ResizeObserver);
    await new Promise(resolve=>requestAnimationFrame(resolve));
  });
  viewport.scrollTop=399; // 布局取整产生的微小回退仍在底部范围内。
  await grow();
  await waitFor(()=>expect(viewport.scrollTop).toBe(600));
  fireEvent.scroll(viewport);
  viewport.scrollTop=450;
  fireEvent.scroll(viewport);
  await grow();
  expect(viewport.scrollTop).toBe(450);
  await screen.findByLabelText("回到底部");
  viewport.scrollTop=800;
  fireEvent.scroll(viewport);
  await waitFor(()=>expect(screen.queryByLabelText("回到底部")).toBeNull());
  await grow();
  await waitFor(()=>expect(viewport.scrollTop).toBe(1000));
});
