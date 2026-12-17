import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { Modal } from "@mantine/core";
import { IconActivity, IconAdjustments, IconBookmark, IconClock, IconCpu, IconMicrophone, IconMoon, IconPuzzle, IconX } from "@tabler/icons-react";
import { MemoryPanel } from "./MemoryPanel";
import { ModelSettings } from "./features/models/ModelSettings";
import type { useModelSelector } from "./features/models/ModelSelector";
import { formatSchedule } from "./index";
import { request } from "./request";
import "./settings.css";

const Trace = lazy(()=>import("./features/trace/ExecutionTrace"));

const sections = {
  models: ["模型配置", IconCpu], speech: ["语音识别", IconMicrophone], abilities: ["能力与扩展", IconPuzzle],
  context: ["上下文", IconAdjustments], memory: ["记忆与梦游", IconMoon],
  plans: ["任务计划", IconClock], marks: ["书签", IconBookmark],
  trace: ["执行轨迹", IconActivity],
} as const;
export type Section = keyof typeof sections;

export function Settings({page, anchor, select, close, models, managed, children}: {
  page:Section; anchor?:string; select(page:Section):void; close():void;
  models:ReturnType<typeof useModelSelector>; managed:boolean; children:ReactNode;
}) {
  const [visited, setVisited] = useState(page === "models" || page === "context");
  const modelPage = page === "models" || page === "context";
  const title = page === "models" && models.data && !models.data.config.model.default
    ? "选择第一个对话模型" : sections[page][0];
  return <Modal opened fullScreen withCloseButton={false} aria-label="设置" onClose={close}
    padding={0} classNames={{content:"settings-sheet",body:"settings-body"}}>
    <div className="settings-top"><b>konden</b> / 设置与管理
      <button aria-label="关闭设置" onClick={close}><IconX/>返回对话</button></div>
    <div className="settings-grid">
      <nav aria-label="设置分类">{(Object.keys(sections) as Section[]).map(id => {
        const [name, Icon] = sections[id];
        return <button key={id} aria-current={page===id?"page":undefined} onClick={()=>{
          if (id==="models" || id==="context") setVisited(true);
          select(id);
        }}><Icon/>{name}</button>;
      })}</nav>
      <div className="settings-page">
        <h1>{title}</h1>
        {page==="context" && <ContextInfo/>}
        {modelPage && !managed && <p>此实例使用启动时指定的模型，无法从页面修改模型配置。</p>}
        {modelPage && managed && !models.data && <button onClick={models.refresh}>重新读取模型配置</button>}
        {visited && models.data && <div className="model-section" hidden={!modelPage}>
          <ModelSettings data={models.data} active={modelPage} context={page==="context"}
            refresh={models.refresh} update={models.update} close={close}/>
        </div>}
        {page==="speech" && <SpeechSettings/>}
        {page==="abilities" && <Capabilities/>}
        {page==="memory" && <MemoryPanel/>}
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

function SpeechSettings() {
  const {value, set, status} = useView<{configured:boolean; readonly:boolean}>("dictation/settings");
  const [key, edit] = useState("");
  const [busy, start] = useState("");
  const [notice, report] = useState("");
  const [error, fail] = useState("");
  const [removing, confirmRemoval] = useState(false);
  async function run(action:"save"|"test"|"remove") {
    start(action);
    report("");
    fail("");
    try {
      if (action==="test") {
        await request("dictation/test", {});
        report("豆包连接成功。实际识别效果请在对话中试用麦克风。");
      } else {
        const response = await request("dictation/settings", action==="remove" ? {remove:true} : {api_key:key.trim()});
        set(await response.json());
        edit("");
        confirmRemoval(false);
        report(action==="remove" ? "已移除密钥。" : "已保存，下次听写生效。");
      }
    } catch (e) {
      fail(String(e));
    } finally {
      start("");
    }
  }
  return <div className="speech-settings">
    <div className="setting-row"><h2>豆包流式语音识别 2.0</h2>
      {value && <strong>{value.configured ? "已配置" : "未配置"}</strong>}</div>
    <p>请使用已开通按时长计费服务的 API Key。听写时音频和手填背景会发送到豆包，可能产生费用。</p>
    {status}
    {value && <>
      {value.readonly ? <p>启动时指定了外部连接文件，请在该文件中修改 doubao-asr.api_key。</p> :
        <label>API Key
          <input type="password" autoComplete="new-password" spellCheck={false} value={key}
            placeholder={value.configured ? "已保存，输入新密钥可替换" : "粘贴豆包 API Key"}
            disabled={!!busy || removing} onChange={e=>{edit(e.target.value);report("");fail("")}}/>
        </label>}
      <p>密钥保存在本机连接文件中。测试连接使用已保存的密钥，不录音、不上传音频。</p>
      <div className="speech-actions">
        {removing ? <>
          <span>移除后将无法使用听写。</span>
          <button disabled={!!busy} onClick={()=>run("remove")}>确认移除</button>
          <button disabled={!!busy} onClick={()=>confirmRemoval(false)}>取消</button>
        </> : <>
          {!value.readonly && <button className="save-key" disabled={!!busy || !key.trim()} onClick={()=>run("save")}>
            {busy==="save" ? "保存中…" : "保存密钥"}</button>}
          <button disabled={!!busy || !value.configured || !!key} onClick={()=>run("test")}>
            {busy==="test" ? "连接中…" : "测试连接"}</button>
          {value.configured && !value.readonly && <button disabled={!!busy || !!key}
            onClick={()=>{confirmRemoval(true);report("");fail("")}}>移除密钥</button>}
        </>}
      </div>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </>}
  </div>;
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
    <p>主线上次读取的工具组和扩展。按需加载，连接状态以实际调用为准。</p>
    <div className="subnav">{["内置","MCP","Skill","CLI"].map((name,i)=>
      <button key={name} aria-pressed={index===i} onClick={()=>{tab(i);search("")}}>{name} {groups[i]?.length}</button>)}</div>
    <div className="filterbar"><input type="search" aria-label="查找能力" placeholder="搜索名称或用途" value={query} onChange={e=>search(e.target.value)}/>
      <button onClick={refresh}>刷新</button></div>
    {status}{value===null && <p>主线还没有读取能力目录，开始对话后可在此查看。</p>}
    {rows?.length===0 && <p>{query?"没有匹配的能力。":"目录里暂无此类能力。"}</p>}
    {rows?.map(i=><div key={i.id} className="cap-entry"><b>{builtins[i.id]??i.id}{builtins[i.id] && <small>{i.id}</small>}{i.version && <small>{i.version}</small>}</b><div>{i.description}</div></div>)}
  </div>;
}

type PlansView={
  reminders:{id:string;purpose:string;due:string}[];
  routines:{routine_id:string;name:string;intent:string;state:string;schedule:string;next_run:string|null;last_run:string|null}[];
  subscriptions:{subscription_id:string;source:string;filters:Record<string,unknown>;note:string;status:string}[];
};
type Kind="subscription"|"reminder"|"routine";
const date=(s:string)=>new Date(s).toLocaleString("zh-CN");
function Plans(){
  const {value,status,set,refresh}=useView<PlansView>("plans");
  const [pending,wait]=useState(false);
  const [error,fail]=useState("");
  const [filter,choose]=useState(0);
  async function change(kind:Kind,identity:string,action:string){
    if(action==="cancel" && !confirm("确认取消这项安排？"))return;
    wait(true);fail("");
    try{set(await (await request("plans",{kind,identity,action})).json())}
    catch(e){fail(String(e));refresh()}
    finally{wait(false)}
  }
  function controls(kind:Kind,id:string,active:boolean){
    return <div>
      {kind!=="reminder" && <button disabled={pending} onClick={()=>change(kind,id,active?"pause":"resume")}>{active?"暂停":"恢复"}</button>}
      {kind!=="routine" && <button disabled={pending} onClick={()=>change(kind,id,"cancel")}>取消{kind==="reminder"?"提醒":"订阅"}</button>}
    </div>
  }
  const groups=value && [value.reminders.map(r=><div className="setting-row" key={r.id}>
    <div><b>{r.purpose}</b><small>一次性提醒 · {date(r.due)}</small></div>{controls("reminder",r.id,true)}</div>),
    value.routines.map(r=><div className="setting-row" key={r.routine_id}>
      <div><b>{r.name}</b><small>{r.intent}</small><small>{formatSchedule(r.schedule)} · {r.next_run?"下次 "+date(r.next_run):"已暂停"}
      {r.last_run && " · 上次触发 "+date(r.last_run)}</small></div>{controls("routine",r.routine_id,r.state==="active")}</div>),
    value.subscriptions.map(s=><div className="setting-row" key={s.subscription_id}>
      <div><b>{s.note||s.source}</b><small>{s.source} · {s.status==="active"?"订阅中":"已暂停"}</small>
      <small>{Object.entries(s.filters).map(([k,v])=>k+" · "+String(v)).join(" / ")}</small></div>
      {controls("subscription",s.subscription_id,s.status==="active")}</div>)];
  const rows=filter ? groups?.[filter-1] : groups?.flat();
  return <div className="settings-scroll">
    <div className="subnav">{["全部","一次性提醒","例行任务","事件订阅"].map((n,i)=>
      <button key={n} aria-pressed={filter===i} onClick={()=>choose(i)}>{n}</button>)}</div>
    <div className="filterbar"><small>这里显示主线已登记的安排。每日梦游在「记忆与梦游」中管理。</small>
      <button disabled={pending} onClick={refresh}>刷新</button></div>
    {status}{error && <p role="alert">{error}</p>}{rows?.length===0 && <p>暂无安排。可以在对话里告诉 Konden 需要跟进什么、何时提醒。</p>}{rows}
  </div>
}
