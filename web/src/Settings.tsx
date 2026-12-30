import { lazy, Suspense, useEffect, useState } from "react";
import { Modal, Tabs, useMantineColorScheme } from "@mantine/core";
import { IconRefresh, IconActivity, IconAdjustments, IconClock, IconCpu, IconPlug, IconMoon, IconSun, IconPuzzle, IconShieldCheck, IconX } from "@tabler/icons-react";
import { AuthorizationsPanel } from "./AuthorizationsPanel";
import { MemoryPanel } from "./MemoryPanel";
import { Connections } from "./features/models/Connections";
import { useChatGPTAuthorization } from "./features/models/useChatGPTAuthorization";
import { SpeechSettingsPanel } from "./features/models/SpeechSettingsPanel";
import { ModelSettings } from "./features/models/ModelSettings";
import type { useModelSettingsState } from "./features/models/ModelSettingsState";
import { formatSchedule } from "./index";
import { request } from "./request";
import "./settings.css";

const Trace = lazy(()=>import("./features/trace/ExecutionTrace"));

const sections = {
  connections: ["供应商连接", IconPlug], models: ["模型配置", IconCpu], abilities: ["能力与扩展", IconPuzzle],
  authorizations: ["长期授权", IconShieldCheck],
  context: ["上下文", IconAdjustments], memory: ["长期记忆", IconMoon],
  plans: ["节律与计划", IconClock],
  trace: ["主线执行轨迹", IconActivity], selfTrace: ["内我执行轨迹", IconActivity],
} as const;
export type Section = keyof typeof sections;

const sectionGroups: readonly { label: string; items: readonly Section[] }[] = [
  { label: "系统与边界", items: ["connections", "models", "abilities", "authorizations", "context"] },
  { label: "Konden 运行态", items: ["memory", "plans"] },
  { label: "留痕与回查", items: ["trace", "selfTrace"] },
];

export function Settings({speechContextKey, page, anchor, select, close, models, managed}: {
  speechContextKey:string; page:Section; anchor?:string; select(page:Section):void; close():void;
  models:ReturnType<typeof useModelSettingsState>; managed:boolean;
}) {
  const { colorScheme, toggleColorScheme } = useMantineColorScheme();
  const [target, setTarget] = useState(page === "connections" ? models.missingProvider : undefined);
  const chatGPT = useChatGPTAuthorization(models.refresh);
  function configure(provider:string) {
    setTarget(provider);
    select("connections");
  }
  const [visited, setVisited] = useState(page === "models" || page === "context");
  function navigate(id:Section) {
    if (id==="models" || id==="context") setVisited(true);
    setTarget(undefined);
    select(id);
  }
  const speech = <SpeechSettingsPanel contextKey={speechContextKey} configure={configure}/>;
  const modelPage = page === "models" || page === "context";
  const title = page === "models" && models.data && !models.data.config.model.default
    ? "选择第一个对话模型" : sections[page][0];
  return <Modal opened fullScreen withCloseButton={false} aria-label="设置" onClose={close}
    padding={0} classNames={{content:"settings-sheet",body:"settings-body"}}>
    <div className="settings-top"><b>konden</b>
      <button aria-label="切换主题" title={colorScheme === "dark" ? "切换到浅色" : "切换到深色"}
        onClick={() => toggleColorScheme()}>{colorScheme === "dark" ? <IconSun/> : <IconMoon/>}</button>
      <button aria-label="关闭设置" title="返回对话" onClick={close}><IconX/></button></div>
    <div className="settings-grid">
      <nav aria-label="设置分类">{sectionGroups.map(group => (
        <div key={group.label} className="nav-group">
          <div className="nav-group-label">{group.label}</div>
          {group.items.map(id => {
            const [name, Icon] = sections[id];
            return <button key={id} aria-current={page===id?"page":undefined} onClick={()=>navigate(id)}><Icon/>{name}</button>;
          })}
        </div>
      ))}</nav>
      <div className="settings-page">
        <h1>{title}</h1>
        {page==="context" && <ContextInfo/>}
        {modelPage && !managed && <p>启动时已指定模型，模型参数只读。</p>}
        {visited && !managed && <div className="model-section" hidden={page!=="models"}>
          <Tabs value="speech" className="model-settings-content">
            <Tabs.List aria-label="模型配置分页" className="model-settings-nav">
              <Tabs.Tab value="speech">语音识别</Tabs.Tab>
            </Tabs.List>
            <Tabs.Panel value="speech" className="model-settings-page">{speech}</Tabs.Panel>
          </Tabs>
        </div>}
        {modelPage && managed && !models.data && <button onClick={models.refresh}>重新读取模型配置</button>}
        {visited && managed && models.data && <div className="model-section" hidden={!modelPage}>
          <ModelSettings speech={speech} data={models.data} active={modelPage} context={page==="context"}
            configure={configure} update={models.update} close={close}/>
        </div>}
        {page==="connections" && <Connections target={target} chatGPT={chatGPT}
          refresh={managed ? models.refresh : undefined} back={()=>navigate("models")}/>}
        {page==="abilities" && <Capabilities/>}
        {page==="authorizations" && <AuthorizationsPanel/>}
        {page==="memory" && <MemoryPanel openTrace={()=>select("selfTrace")}/>}
        {page==="plans" && <Plans/>}
        {(page==="trace" || page==="selfTrace") && <Suspense fallback={<p>读取执行轨迹…</p>}>
          <Trace key={page} anchor={anchor} selfTrace={page==="selfTrace"}/>
        </Suspense>}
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
  return <div className="context-info">达到阈值时整理早期对话，保留近期内容。原消息会保留，可让助手回查。
    {status}{value && <small>主线已整理 {value.count} 次
      {value.phase && (value.phase==="failed"?" · 上次整理失败":" · 正在整理")}</small>}</div>;
}

type Entry={id:string;description:string;version?:string};
type Catalog={toolsets:Entry[];skills:Entry[];clis:Entry[]};
const builtins:Record<string,string>={
  "builtin:authorizations":"长期授权",
  "builtin:commands":"命令执行", "builtin:edit":"文件编辑", "builtin:events":"事件订阅",
  "builtin:memory":"长期记忆", "builtin:reminders":"一次性提醒", "builtin:routines":"例行任务",
  "builtin:search":"文件搜索",
};

type ExternalAgentItem = {
  id: string; name: string; command: string[]; mode: string | null;
  enabled: boolean; installed: boolean; is_default: boolean; missing_reason: string | null;
};
type DiscoveredExternalAgent = { id: string; name: string; mode: string | null; command: string[] };
type ExternalAgentsView = {
  config_path: string; managed_by_file: boolean; default: string | null;
  agents: ExternalAgentItem[]; discovered: DiscoveredExternalAgent[]; config_error?: string | null;
};

function Capabilities(){
  const {value,status,refresh}=useView<Catalog|null>("capabilities");
  const external=useView<ExternalAgentsView>("external/agents");
  const [index,tab]=useState(0);
  const [query,search]=useState("");
  const [pending,wait]=useState(false);
  const [extError,failExt]=useState("");
  const [checks,setChecks]=useState<Record<string,{pending?:boolean;ok?:boolean;message?:string}>>({});
  const groups=[value?.toolsets.filter(i=>!i.id.startsWith("mcp:")),value?.toolsets.filter(i=>i.id.startsWith("mcp:")),value?.skills,value?.clis];
  const readyExternalCount=external.value?.agents.filter(a=>a.enabled && a.installed).length;
  const rows=index<4 ? groups[index]?.filter(i=>([builtins[i.id],i.id,i.description].join(" ")).toLowerCase().includes(query.trim().toLowerCase())) : undefined;

  async function changeExternal(identity:string|null,action:"enable"|"disable"|"default"|"clear_default"|"add"){
    wait(true);failExt("");
    try{external.set(await (await request("external/agents",{identity,action})).json())}
    catch(e){failExt(String(e));external.refresh()}
    finally{wait(false)}
  }
  async function checkExternal(identity:string){
    setChecks(prev=>({...prev,[identity]:{pending:true}}));
    try{
      const result=await (await request(`external/agents/${encodeURIComponent(identity)}/check`,{})).json() as {ok:boolean;message:string};
      setChecks(prev=>({...prev,[identity]:{ok:result.ok,message:result.message}}));
    }catch(e){
      setChecks(prev=>({...prev,[identity]:{ok:false,message:String(e)}}));
    }
  }

  return <div className="settings-scroll">
    <div className="subnav">{["内置","MCP","Skill","CLI","外部助手"].map((name,i)=>
      <button key={name} aria-pressed={index===i} onClick={()=>{tab(i);search("")}}>
        {name} {i<4 ? groups[i]?.length : readyExternalCount}
      </button>)}</div>
    {index<4 ? <>
      <div className="filterbar"><input type="search" aria-label="查找能力" placeholder="搜索能力" value={query} onChange={e=>search(e.target.value)}/>
        <button title="刷新" aria-label="刷新" onClick={refresh}><IconRefresh/></button></div>
      {status}{value===null && <p>对话后可查看能力目录。</p>}
      {rows?.length===0 && <p>{query?"没有匹配的能力。":"暂无此类能力"}</p>}
      {rows?.map(i=><div key={i.id} className="cap-entry"><b>{builtins[i.id]??i.id}{builtins[i.id] && <small>{i.id}</small>}{i.version && <small>{i.version}</small>}</b><div>{i.description}</div></div>)}
    </> : <>
      <div className="filterbar">
        <p style={{margin:0,flex:1}}>外部助手把完整任务交给本机已安装的 ACP Agent（如 Codex、Antigravity）。切换默认或停用后下一轮对话生效，不会自动替你安装或登录。</p>
        <button title="刷新" aria-label="刷新外部助手" disabled={pending} onClick={external.refresh}><IconRefresh/></button>
      </div>
      {external.status}{extError && <p role="alert">{extError}</p>}
      {external.value?.config_error && <p role="alert">{external.value.config_error}</p>}
      {external.value && !external.value.config_error && external.value.agents.length===0 && external.value.discovered.length===0 &&
        <p>本机未检测到已安装的外部助手（如 Codex 或 Antigravity CLI）。安装后点击刷新，或在下方配置文件中登记任意 ACP 外部助手。</p>}
      {external.value?.agents.map(agent=>{
        const check=checks[agent.id];
        return <div className="setting-row" key={agent.id}>
          <div>
            <b>{agent.name}
              {agent.is_default && <small> · 默认</small>}
              {!agent.enabled && <small> · 已停用</small>}
              {!agent.installed && <small> · 未安装</small>}
            </b>
            <small>{agent.id} · 权限预设：{agent.mode ?? "本机默认"}</small>
            <small>{agent.command.join(" ")}</small>
            {agent.missing_reason && <small role="alert">{agent.missing_reason}</small>}
            {check?.message && <small role={check.ok ? "status" : "alert"}>{check.message}</small>}
          </div>
          <div className="plan-actions">
            {agent.enabled && agent.installed && !agent.is_default &&
              <button disabled={pending} onClick={()=>void changeExternal(agent.id,"default")}>设为默认</button>}
            {agent.is_default &&
              <button disabled={pending} onClick={()=>void changeExternal(null,"clear_default")}>取消默认</button>}
            <button disabled={pending} onClick={()=>void changeExternal(agent.id,agent.enabled?"disable":"enable")}>{agent.enabled?"停用":"启用"}</button>
            <button disabled={pending || !agent.installed || check?.pending} onClick={()=>void checkExternal(agent.id)}>{check?.pending?"检测中…":"测试连接"}</button>
          </div>
        </div>;
      })}
      {external.value?.discovered.map(item=><div className="setting-row" key={`discovered-${item.id}`}>
        <div>
          <b>{item.name}<small> · 本机新发现</small></b>
          <small>{item.id} · 权限预设：{item.mode ?? "本机默认"}</small>
          <small>{item.command.join(" ")}</small>
        </div>
        <div className="plan-actions">
          <button disabled={pending} onClick={()=>void changeExternal(item.id,"add")}>加入</button>
        </div>
      </div>)}
      {external.value && <p><small>配置文件：{external.value.config_path}（可直接编辑登记其他 ACP 助手，修改后下一轮对话生效）</small></p>}
    </>}
  </div>;
}

type PlansView={
  reminders:{id:string;purpose:string;due:string}[];
  routines:{routine_id:string;name:string;intent:string;state:string;schedule:string;next_run:string|null;last_run:string|null}[];
  subscriptions:{
    subscription_id:string;source:string;filters:Record<string,unknown>;note:string;status:string;delivery:"normal"|"user";
    owner_session_id:string;source_updated_at:string|null;last_error?:string|null;error_kind?:string|null;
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
      <small>{s.source} · {s.owner_session_id==="main"?"主线":s.owner_session_id} · {s.status==="active"?"订阅中":"已暂停"} · {{normal:"外部事件",user:"视为你本人发言"}[s.delivery]}
        {s.source_updated_at && ` · 来源更新 ${date(s.source_updated_at)}`}</small>
      <small>{Object.entries(s.filters).map(([k,v])=>k+" · "+String(v)).join(" / ")}</small>
      {s.last_error && <small role="alert">{s.last_error}</small>}</div>
      {controls("subscription",s.subscription_id,s.status==="active")}</div>)];
  const rows=filter ? groups?.[filter-1] : groups?.flat();
  return <div className="settings-scroll">
    <p>这里展示主线的一次性提醒和例行任务，以及主线与分身的事件订阅。内我的回顾安排可在「长期记忆」查看。</p>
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
