import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { Modal } from "@mantine/core";
import { IconRefresh, IconActivity, IconAdjustments, IconBookmark, IconClock, IconCpu, IconPlug, IconMoon, IconPuzzle, IconX } from "@tabler/icons-react";
import { MemoryPanel } from "./MemoryPanel";
import { Connections } from "./features/models/Connections";
import { useChatGPTAuthorization } from "./features/models/useChatGPTAuthorization";
import { ModelSettings } from "./features/models/ModelSettings";
import type { useModelSelector } from "./features/models/ModelSelector";
import { formatSchedule } from "./index";
import { request } from "./request";
import "./settings.css";

const Trace = lazy(()=>import("./features/trace/ExecutionTrace"));

const sections = {
  connections: ["供应商连接", IconPlug], models: ["模型配置", IconCpu], abilities: ["能力与扩展", IconPuzzle],
  context: ["上下文", IconAdjustments], memory: ["长期记忆", IconMoon],
  plans: ["节律与计划", IconClock], marks: ["书签", IconBookmark],
  trace: ["执行轨迹", IconActivity],
} as const;
export type Section = keyof typeof sections;

const sectionGroups: readonly { label: string; items: readonly Section[] }[] = [
  { label: "系统与边界", items: ["connections", "models", "abilities", "context"] },
  { label: "Konden 运行态", items: ["memory", "plans"] },
  { label: "留痕与回查", items: ["marks", "trace"] },
];

export function Settings({speechContextKey, page, anchor, select, close, models, managed, children}: {
  speechContextKey:string; page:Section; anchor?:string; select(page:Section):void; close():void;
  models:ReturnType<typeof useModelSelector>; managed:boolean; children:ReactNode;
}) {
  const [target, setTarget] = useState<string>();
  const chatGPT = useChatGPTAuthorization(models.refresh);
  function configure(provider:string) {
    setTarget(provider);
    select("connections");
  }
  const [visited, setVisited] = useState(page === "models" || page === "context");
  const modelPage = page === "models" || page === "context";
  const title = page === "models" && models.data && !models.data.config.model.default
    ? "选择第一个对话模型" : sections[page][0];
  return <Modal opened fullScreen withCloseButton={false} aria-label="设置" onClose={close}
    padding={0} classNames={{content:"settings-sheet",body:"settings-body"}}>
    <div className="settings-top"><b>konden</b>
      <button aria-label="关闭设置" title="返回对话" onClick={close}><IconX/></button></div>
    <div className="settings-grid">
      <nav aria-label="设置分类">{sectionGroups.map(group => (
        <div key={group.label} className="nav-group">
          <div className="nav-group-label">{group.label}</div>
          {group.items.map(id => {
            const [name, Icon] = sections[id];
            return <button key={id} aria-current={page===id?"page":undefined} onClick={()=>{
              if (id==="models" || id==="context") setVisited(true);
              setTarget(undefined);
              select(id);
            }}><Icon/>{name}</button>;
          })}
        </div>
      ))}</nav>
      <div className="settings-page">
        <h1>{title}</h1>
        {page==="context" && <ContextInfo/>}
        {modelPage && !managed && <p>启动时已指定模型，此处只读。</p>}
        {modelPage && managed && !models.data && <button onClick={models.refresh}>重新读取模型配置</button>}
        {visited && models.data && <div className="model-section" hidden={!modelPage}>
          <ModelSettings data={models.data} active={modelPage} context={page==="context"}
            configure={configure} update={models.update} close={close}/>
        </div>}
        {page==="connections" && <Connections speechContextKey={speechContextKey} target={target} chatGPT={chatGPT}
          refresh={managed ? models.refresh : undefined} back={()=>select("models")}/>}
        {page==="abilities" && <Capabilities/>}
        {page==="memory" && <MemoryPanel onOpenPlans={()=>select("plans")}/>}
        {page==="plans" && <Plans/>}
        {page==="trace" && <Suspense fallback={<p>读取执行轨迹…</p>}><Trace anchor={anchor}/></Suspense>}
        {page==="marks" && children}
      </div>
    </div>
  </Modal>;
}

function useView<T>(path:string) {
  const [value, set] = useState<T>();
  const [error, fail] = useState("");
  const [version, refresh] = useState(0);
  useEffect(()=>{
    let live=true;
    request(path).then(r=>r.json()).then(data=>{if(live){set(data);fail("")}},
      e=>{if(live)fail(String(e))});
    return ()=>{live=false};
  },[path,version]);
  return {value,set,refresh:()=>refresh(v=>v+1),status:error
    ? <p role="alert">{error} <button onClick={()=>refresh(v=>v+1)}>重试</button></p>
    : value===undefined ? <p>正在读取…</p> : null};
}

function ContextInfo(){
  const {value,status}=useView<{count:number;phase:string|null}>("context");
  return <div className="context-info">达到阈值时整理早期对话，保留近期内容。原消息仍可从历史回查。
    {status}{value && <small>主线已整理 {value.count} 次
      {value.phase && (value.phase==="failed"?" · 上次整理失败":" · 正在整理")}</small>}</div>;
}

type Entry={id:string;description:string;version?:string};
type Catalog={toolsets:Entry[];skills:Entry[];clis:Entry[]};
const builtins:Record<string,string>={
  "builtin:commands":"命令执行", "builtin:edit":"文件编辑", "builtin:events":"事件订阅",
  "builtin:memory":"长期记忆", "builtin:reminders":"一次性提醒", "builtin:routines":"例行任务",
  "builtin:search":"文件搜索",
};

function Capabilities(){
  const {value,status,refresh}=useView<Catalog|null>("capabilities");
  const [index,tab]=useState(0);
  const [query,search]=useState("");
  const groups=[value?.toolsets.filter(i=>!i.id.startsWith("mcp:")),value?.toolsets.filter(i=>i.id.startsWith("mcp:")),value?.skills,value?.clis];
  const rows=groups[index]?.filter(i=>([builtins[i.id],i.id,i.description].join(" ")).toLowerCase().includes(query.trim().toLowerCase()));
  return <div className="settings-scroll">
    <div className="subnav">{["内置","MCP","Skill","CLI"].map((name,i)=>
      <button key={name} aria-pressed={index===i} onClick={()=>{tab(i);search("")}}>{name} {groups[i]?.length}</button>)}</div>
    <div className="filterbar"><input type="search" aria-label="查找能力" placeholder="搜索能力" value={query} onChange={e=>search(e.target.value)}/>
      <button title="刷新" aria-label="刷新" onClick={refresh}><IconRefresh/></button></div>
    {status}{value===null && <p>对话后可查看能力目录。</p>}
    {rows?.length===0 && <p>{query?"没有匹配的能力。":"暂无此类能力"}</p>}
    {rows?.map(i=><div key={i.id} className="cap-entry"><b>{builtins[i.id]??i.id}{builtins[i.id] && <small>{i.id}</small>}{i.version && <small>{i.version}</small>}</b><div>{i.description}</div></div>)}
  </div>;
}

type PlansView={
  reminders:{id:string;purpose:string;due:string}[];
  routines:{routine_id:string;name:string;intent:string;state:string;schedule:string;next_run:string|null;last_run:string|null}[];
  subscriptions:{
    subscription_id:string;source:string;filters:Record<string,unknown>;note:string;status:string;delivery:"normal"|"urgent"|"user";
    owner_session_id:string;last_error?:string|null;error_kind?:string|null;
  }[];
  sources?:{source:string;label?:string;ready:boolean;status?:string;message?:string|null}[];
};
type Kind="subscription"|"reminder"|"routine";
const date=(s:string)=>new Date(s).toLocaleString("zh-CN");
function Plans(){
  const {value,status,set,refresh}=useView<PlansView>("plans");
  const [pending,wait]=useState(false);
  const [error,fail]=useState("");
  const [filter,choose]=useState(0);
  const [editing,setEditing]=useState<{routine_id:string;name:string;schedule:string;intent:string}|null>(null);
  async function recheckSources(){
    wait(true);fail("");
    try{set(await (await request("plans?refresh=1")).json())}
    catch(e){fail(String(e))}
    finally{wait(false)}
  }
  async function change(kind:Kind,identity:string,action:string){
    if(action==="cancel" && !confirm(kind==="routine"?"确认删除这项例行任务？":"确认取消这项安排？"))return;
    wait(true);fail("");
    try{
      set(await (await request("plans",{kind,identity,action})).json());
      if(kind==="routine" && editing?.routine_id===identity && action==="cancel") setEditing(null);
    }
    catch(e){fail(String(e));refresh()}
    finally{wait(false)}
  }
  async function saveRoutine(){
    if(!editing)return;
    wait(true);fail("");
    try{
      const next = await (await request("plans/routine", editing)).json();
      set(next);
      setEditing(null);
    }
    catch(e){fail(String(e))}
    finally{wait(false)}
  }
  function controls(kind:Kind,id:string,active:boolean,routine?:PlansView["routines"][number]){
    return <div className="plan-actions">
      {routine && editing?.routine_id!==id && <button disabled={pending} onClick={()=>{fail("");setEditing({
        routine_id:routine.routine_id,name:routine.name,schedule:routine.schedule,intent:routine.intent,
      })}}>编辑</button>}
      {kind!=="reminder" && <button disabled={pending} onClick={()=>change(kind,id,active?"pause":"resume")}>{active?"暂停":"恢复"}</button>}
      <button disabled={pending} onClick={()=>change(kind,id,"cancel")}>{kind==="reminder"?"取消提醒":kind==="routine"?"删除":"取消订阅"}</button>
    </div>
  }
  const sourceAlerts = (value?.sources ?? []).filter(s => !s.ready && s.message);
  const groups=value && [value.reminders.map(r=><div className="setting-row" key={r.id}>
    <div><b>{r.purpose}</b><small>一次性提醒 · {date(r.due)}</small></div>{controls("reminder",r.id,true)}</div>),
    value.routines.map(r=><div className="setting-row" key={r.routine_id}>
      {editing?.routine_id===r.routine_id ? <div className="routine-editor">
        <label>名称<input value={editing.name} disabled={pending} onChange={e=>setEditing({...editing,name:e.target.value})}/></label>
        <label>时间表（cron 或 @every 1d）<input value={editing.schedule} disabled={pending} onChange={e=>setEditing({...editing,schedule:e.target.value})}/></label>
        <label>说明<textarea rows={3} value={editing.intent} disabled={pending} onChange={e=>setEditing({...editing,intent:e.target.value})}/></label>
        <div className="editor-actions">
          <button disabled={pending} onClick={()=>void saveRoutine()}>保存</button>
          <button disabled={pending} onClick={()=>{fail("");setEditing(null)}}>取消</button>
        </div>
      </div> : <>
        <div><b>{r.name}</b><small>{r.intent}</small><small>{formatSchedule(r.schedule)} · {r.next_run?"下次 "+date(r.next_run):"已暂停"}
        {r.last_run && " · 上次触发 "+date(r.last_run)}</small></div>
        {controls("routine",r.routine_id,r.state==="active",r)}
      </>}
    </div>),
    value.subscriptions.map(s=><div className="setting-row" key={s.subscription_id}>
      <div><b>{s.note||s.source}</b>
      <small>{s.source} · {s.owner_session_id==="main"?"主线":s.owner_session_id} · {s.status==="active"?"订阅中":"已暂停"} · {{normal:"聊完再送",urgent:"立即送达",user:"视为你本人发言"}[s.delivery]}</small>
      <small>{Object.entries(s.filters).map(([k,v])=>k+" · "+String(v)).join(" / ")}</small>
      {s.last_error && <small role="alert">{s.last_error}</small>}</div>
      {controls("subscription",s.subscription_id,s.status==="active")}</div>)];
  const rows=filter ? groups?.[filter-1] : groups?.flat();
  return <div className="settings-scroll">
    <p>这里展示 Konden 安排的提醒、例行任务（含定期记忆回顾）与事件订阅。你可以直接编辑、暂停或删除，也可以在对话里让 Konden 调整。</p>
    <div className="subnav">{["全部","一次性提醒","例行任务","事件订阅"].map((n,i)=>
      <button key={n} aria-pressed={filter===i} onClick={()=>choose(i)}>{n}</button>)}
      <button className="refresh" title="重新检查来源并刷新" aria-label="刷新" disabled={pending} onClick={() => void recheckSources()}><IconRefresh/></button>
    </div>
    {status}{error && <p role="alert">{error}</p>}
    {(filter===0 || filter===3) && sourceAlerts.map(s=><p key={s.source+(s.message??"")} role="alert">
      {s.label || s.source}：{s.message}
    </p>)}
    {rows?.length===0 && <p>暂无安排</p>}{rows}
  </div>
}
