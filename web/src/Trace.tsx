import { useEffect, useRef, useState } from "react";
import { IconChevronLeft, IconChevronRight, IconRefresh, IconX } from "@tabler/icons-react";
import { request } from "./request";
import "./trace.css";

type Row = {
  seq:number; at:string; kind:string; fact:string|null; status:string|null;
  command:string|null; preview:string|null; tool:string|null; model:number|null; started:string|null;
};
type Page = {rows:Row[]; last:number; focus:number|null; session:string};
type Detail = {id:string; payload:Record<string,unknown>; archive:boolean; child:string|null; model:number|null};
type Manifest = {
  request:{model:string; messages:{role:string;content:unknown}[]; tools:unknown; tool_choice:unknown};
  response:unknown; usage:Record<string,number|null>;
};
type Location = {trail:string; anchor?:string; before?:number; focus?:number};

const labels:Record<string,string> = {
  "user.message.received":"用户输入", "step.committed":"模型决策", "bot.user_message_sent":"发送消息",
  "command.attempt.started":"调用工具", "command.outcome.received":"工具结果",
  "command.attempt.orphaned":"结果未知", "decision.cancelled":"决策取消",
  "step.continuation.cancelled":"接续取消", "assistant.model_response_rejected":"模型纠正",
  "assistant.catalog":"能力目录", "agent.memory":"工作记忆", "bot.proactive_records":"主动记录",
  "session.message":"会话来信", "clarification.question_sent":"向用户提问",
  "session.fork":"分身委派", "session.directory":"工作目录", "dream.review":"梦游",
  "compact.task":"上下文整理", "compact.handoff_created":"整理摘要", "compact.window_rolled_over":"窗口切换",
  "attention.note":"便签", "attention.bookmark":"书签",
};
const title = (r:Row)=>labels[r.fact || r.kind] || r.fact || r.kind;
const status:Record<string,string> = {succeeded:"成功", failed:"失败",not_applicable:"不适用"};
const time = (r:Row)=>new Date(r.at).toLocaleTimeString("zh-CN",{hour12:false});
const date = (r:Row)=>new Date(r.at).toLocaleDateString("sv-SE");
const color = (r:Row)=>r.status==="failed"?"failure":r.kind==="step.committed"?"model":
  r.kind.startsWith("command.")?"tool":r.kind==="user.message.received"?"user":"fact";

async function load<T>(path:string, signal:AbortSignal):Promise<T> {
  const response=await request("trace"+path,undefined,signal);
  return response.json();
}

function useRead<T>(path:string){
  const [state,set]=useState<{path:string;value?:T;error?:string}>();
  const [version,retry]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    const signal=controller.signal;
    load<T>(path,signal).then(value=>{if(!signal.aborted)set({path,value})},
      err=>{if(!signal.aborted)set({path,error:String(err)})});
    return ()=>controller.abort();
  },[path,version]);
  const current=state?.path===path?state:undefined;
  return {value:current?.value, fallback:current?.error?
    <p role="alert">{current.error} <button onClick={()=>retry(version+1)}>重试</button></p>:<p role="status">读取中…</p>};
}

function Json({value}:{value:unknown}){
  return <pre>{typeof value==="string"?value:JSON.stringify(value,null,2)}</pre>;
}

function Archive({query}:{query:string}){
  const {value,fallback}=useRead<Manifest>("/archive?"+query);
  const [tab,select]=useState("输入");
  if(!value)return fallback;
  const {request:req,response,usage}=value;
  const cached=usage.cache_read_input_tokens;
  return <>
    <h3>{req.model}</h3>
    <div className="trace-usage">{Object.entries({输入:usage.input_tokens,输出:usage.output_tokens,
      缓存读取:cached,缓存写入:usage.cache_write_input_tokens}).map(([name,n])=>
      <span key={name}>{name} <b>{n?.toLocaleString()??"未知"}</b></span>)}
      {cached!=null && !!usage.input_tokens && <span>命中率 <b>{(cached*100/usage.input_tokens).toFixed(1)}%</b></span>}
    </div>
    <div className="trace-tabs">{["输入","输出","工具声明","原始存档"].map(t=>
      <button key={t} aria-pressed={tab===t} onClick={()=>select(t)}>{t}</button>)}</div>
    {tab==="输入"?req.messages.map((m,i)=><Message key={i} index={i} message={m}/>):<Json value={tab==="输出"?response:tab==="工具声明"?{tools:req.tools,tool_choice:req.tool_choice}:value}/>}
  </>;
}

function Message({message,index}:{index:number;message:Manifest["request"]["messages"][number]}){
  const [open,set]=useState(false);
  return <details onToggle={e=>set(e.currentTarget.open)}><summary>{index+1} · {message.role}　{typeof message.content==="string"?message.content.slice(0,46):"结构化消息"}</summary>{open&&<Json value={message}/>}</details>;
}

function ArgumentsView({row,trail}:{row:Row;trail:string}){
  type Step = {step:{commands:{command_id:string;effect:{arguments:[string,unknown][]}}[]}};
  const {value,fallback}=useRead<{payload:Step}>(`/detail?seq=${row.model}&trail=${trail}`);
  if(!value)return fallback;
  const issued=value.payload.step.commands.find(command=>command.command_id===row.command);
  return issued?<Json value={Object.fromEntries(issued.effect.arguments)}/>:<p>没有对应的参数记录</p>;
}

function Inspector({row,trail,jump,child}:{row:Row;trail:string;jump:(n:number)=>void;child:()=>void}){
  const query=new URLSearchParams({seq:String(row.seq),trail}).toString();
  const {value,fallback}=useRead<Detail>("/detail?"+query);
  const [archive,show]=useState(false);
  const [tab,select]=useState(row.status?"结果":"参数");
  if(!value)return fallback;
  const model=row.model??value.model;
  return <>
    <small>{date(row)} {time(row)} · #{row.seq}</small>
    <h2>{title(row)} {row.tool}</h2>
    {row.status && <p>{status[row.status]}{row.started && " · 派发至记录结果 "+(Date.parse(row.at)-Date.parse(row.started))+" ms"}</p>}
    {model && <button className="trace-link" onClick={()=>jump(model)}>查看模型决策 #{model} →</button>}
    {value.child && <button className="trace-link" onClick={child}>进入子轨迹 · {value.child} →</button>}
    {value.archive && <button className="trace-link" onClick={()=>show(!archive)}>{archive?"返回执行记录":"查看模型输入与输出"}</button>}
    {archive?<Archive query={query}/>:<>
      {row.kind==="step.committed"&&!value.archive&&<p>未保留原始请求，以下为已提交的决策。</p>}
      {row.tool && row.model ? <>
        <div className="trace-tabs">{["参数",...(row.status?["结果"]:[]),"原始记录"].map(t=>
          <button key={t} aria-pressed={tab===t} onClick={()=>select(t)}>{t}</button>)}</div>
        {tab==="参数"?<ArgumentsView row={row} trail={trail}/>:<Json value={tab==="结果"?value.payload.outcome:value.payload}/>}
      </>:<Json value={value.payload}/>}
    </>}
  </>;
}

export default function Trace({anchor}:{anchor?:string}){
  const [stack,setStack]=useState<Location[]>([{trail:"",anchor}]);
  const location=stack[stack.length-1];
  const [version,refresh]=useState(0);
  const {trail,before}=location;
  function move(next:Location){setStack([...stack.slice(0,-1),next]);refresh(version+1)}
  const query=new URLSearchParams({trail});
  if(before)query.set("before",String(before));
  if(location.anchor)query.set("anchor",location.anchor);
  return <div className="trace">
    <div className="trace-top">
      {stack.length>1&&<button onClick={()=>setStack(stack.slice(0,-1))}><IconChevronLeft/>上级轨迹</button>}
      <strong>{trail?"子轨迹":"主线"}</strong>
      <button onClick={()=>move({trail})}><IconRefresh/>刷新至最新</button>
    </div>
    <Records key={version+":"+trail} path={"?"+query} location={location} move={move}
      child={seq=>setStack([...stack.slice(0,-1),{...location,focus:seq},{trail:trail?trail+"."+seq:String(seq)}])}/>
  </div>;
}

function Records({path,location,move,child}:{path:string;location:Location;move:(to:Location)=>void;child:(seq:number)=>void}){
  const {value,fallback}=useRead<Page>(path);
  const [picked,pick]=useState<number|null|undefined>(location.focus);
  const [filter,setFilter]=useState("");
  const [day,setDay]=useState("");
  const [range,setRange]=useState<number[]>([]);
  const drag=useRef<number|null>(null);
  const active=useRef<HTMLButtonElement>(null);
  const {trail}=location;
  const selection=picked===undefined?value?.focus:picked;
  useEffect(()=>{active.current?.scrollIntoView({block:"nearest"})},[selection,value]);
  if(!value)return fallback;
  const {rows,last}=value;
  if(!rows.length)return <p>暂无执行记录</p>;
  const first=rows[0].seq,end=rows[rows.length-1].seq;
  const tools=[...new Set(rows.flatMap(r=>r.tool?[r.tool]:[]))];
  const days=[...new Set(rows.map(date))];
  const visible=rows.filter(r=>(!filter||(filter==="failed"?r.status==="failed":r.tool===filter)) &&
    (!day||date(r)===day) && (!range.length||(r.seq>=Math.min(...range)&&r.seq<=Math.max(...range))));
  const selected=visible.find(r=>r.seq===selection);
  function jump(seq:number){
    if(seq<first||seq>end)move({trail,before:seq+24,focus:seq});
    else {setRange([]);setFilter("");setDay("");pick(seq)}
  }
  return <>
    <div className="trace-controls">
      <button disabled={first<=1} onClick={()=>move({trail,before:first})}><IconChevronLeft/>更早</button>
      <span>#{first} – {end} / {last}</span>
      <button disabled={end>=last} onClick={()=>move({trail,before:Math.min(last,end+48)+1})}>较新<IconChevronRight/></button>
      <select aria-label="本页日期" value={day} onChange={e=>setDay(e.target.value)}>
        <option value="">本页日期</option>{days.map(d=><option key={d}>{d}</option>)}
      </select>
      <select aria-label="本页筛选" value={filter} onChange={e=>setFilter(e.target.value)}>
        <option value="">全部记录</option><option value="failed">仅失败</option>
        {tools.map(t=><option key={t}>{t}</option>)}
      </select>
      {!!range.length&&<button onClick={()=>setRange([])}>清除选区</button>}
    </div>
    <div className="trace-axis" aria-label="执行顺序" onPointerLeave={()=>{drag.current=null}}>
      {rows.map(r=><button key={r.seq} title={"#"+r.seq+" "+time(r)+" "+title(r)} data-kind={color(r)}
        aria-pressed={r.seq===selected?.seq} data-dim={!visible.includes(r)}
        onPointerDown={()=>{drag.current=r.seq;setRange([])}}
        onPointerEnter={e=>{if(e.buttons===1&&drag.current!==null)setRange([drag.current,r.seq])}}
        onPointerUp={()=>{drag.current=null}} onClick={()=>{if(!range.length)jump(r.seq)}}/>)}
    </div>
    <div className="trace-scale"><span>{date(rows[0])} {time(rows[0])}</span><span>拖动选择范围</span><span>{time(rows[rows.length-1])}</span></div>
    <div className="trace-panels" data-open={!!selected}>
      <div className="trace-list">
        {!visible.length&&<p>本页没有匹配记录</p>}
        {visible.map(r=><button key={r.seq} ref={selected===r?active:null} aria-pressed={selected===r} onClick={()=>pick(r.seq)}>
          <time>{time(r)}</time><span data-kind={color(r)}>{title(r)}</span>
          <small>{r.tool||r.preview||"#"+r.seq}</small>
        </button>)}
      </div>
      <div className="trace-detail" key={selected?.seq}>
        {selected?<><button aria-label="关闭详情" className="trace-close" onClick={()=>pick(null)}><IconX/></button>
          <Inspector row={selected} trail={trail} jump={jump} child={()=>child(selected.seq)}/></>:
          <div className="trace-empty"><h2>选择一条执行记录</h2><p>点击时间轴或左侧记录查看详情。<br/>模型输入与输出按需读取。</p></div>}
      </div>
    </div>
  </>;
}
