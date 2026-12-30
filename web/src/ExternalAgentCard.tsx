import {useEffect, useState} from "react";
import {IconChevronDown, IconTerminal2, IconTriangle} from "@tabler/icons-react";
import {request} from "./request";
import "./externalAgent.css";

const labels = {model:"默认模型", thought_level:"推理强度", mode:"权限模式", speed:"快速模式"};
type Category = keyof typeof labels;
const categories = Object.keys(labels) as Category[];
type Preferences = Partial<Record<Category, string>>;
type Fields = Partial<Record<Category, {current:string; values:{value:string;name:string}[]}>>;
export type ExternalAgentItem = {
  id:string; name:string; command:string[]; mode:string|null; options:Preferences;
  enabled:boolean; installed:boolean; is_default:boolean; missing_reason:string|null;
};

export function ExternalAgentCard({agent, pending, change, saved}:{
  agent:ExternalAgentItem; pending:boolean;
  change:(identity:string|null, action:"enable"|"disable"|"default"|"clear_default")=>void;
  saved:()=>void;
}) {
  const path = "external/agents/" + encodeURIComponent(agent.id);
  const initial = {...agent.options, mode:agent.mode ?? undefined};
  const [changes, setDraft] = useState<Preferences>();
  const draft = changes ?? initial;
  const [fields, setFields] = useState<Fields>({});
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const active = agent.enabled && agent.installed;
  const dirty = categories.some(key => draft[key] !== initial[key]);

  useEffect(()=>{
    if (!active) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    const {signal} = controller;
    setLoading(true);
    setError("");
    const query = draft.model ? "?model=" + encodeURIComponent(draft.model) : "";
    request(path + "/options" + query, {}, signal).then(r=>r.json()).then(result=>{
      if (signal.aborted) return;
      if (!result.ok) throw new Error(result.message);
      setFields(result.fields);
    }).catch(e=>{
      if (!signal.aborted) {
        setFields({});
        setError(String(e));
      }
    })
      .finally(()=>{if (!signal.aborted) setLoading(false)});
    return ()=>controller.abort();
  },[active, path, draft.model]);

  async function submit(action:"check"|"configure"){
    setBusy(action);
    setError("");
    setMessage("");
    try {
      const result = await (await request(path+"/"+action, action==="configure" ? draft : {})).json();
      if (!result.ok) throw new Error(result.message);
      if (action==="configure") {
        setMessage("已保存");
        saved();
      } else setMessage(result.message);
    } catch(e) { setError(String(e)); }
    finally { setBusy(""); }
  }

  function edit(next:Preferences) {
    setDraft(next);
    setMessage("");
    setError("");
  }

  function field(key:Category) {
    const spec = fields[key];
    const value = draft[key];
    if (!spec && !value) return null;
    const current = spec?.values.find(v=>v.value===spec.current)?.name;
    return <label key={key}>{labels[key]}
      <span><select aria-label={labels[key]} disabled={!!busy || loading} value={value ?? ""}
        onChange={e=>{
          const next = {...draft, [key]:e.target.value || undefined};
          if (key==="model") {
            delete next.thought_level;
            delete next.speed;
          }
          edit(next);
        }}>
        <option value="">{!value && current && !loading ? current+"（助手默认）" : "沿用助手默认值"}</option>
        {value && !spec?.values.some(v=>v.value===value) && <option value={value} disabled>{value}（不可用）</option>}
        {spec?.values.map(v=><option key={v.value} value={v.value}>{v.name}</option>)}
      </select><IconChevronDown/></span>
    </label>;
  }

  const Icon = agent.id==="antigravity" ? IconTriangle : IconTerminal2;
  const hasFields = Object.keys(fields).length>0;
  const configurable = active && (hasFields || (!loading && (dirty || categories.some(k=>initial[k]))));
  return <section className="external-agent" aria-label={agent.name}>
    <div className="agent-head">
      <div className="agent-name"><Icon/><strong>{agent.name}</strong>
        {agent.is_default && <small>默认助手</small>}
        {!agent.enabled && <small>已停用</small>}
        {!agent.installed && <small>未安装</small>}
      </div>
      <div className="agent-actions">
        {active && <button disabled={pending || !!busy} onClick={()=>agent.is_default
          ? change(null,"clear_default") : change(agent.id,"default")}>{agent.is_default?"取消默认":"设为默认"}</button>}
        <button disabled={pending || !agent.installed || !!busy || dirty} onClick={()=>void submit("check")}>
          {busy==="check"?"检测中…":"测试连接"}</button>
        <button role="switch" data-variant="switch" aria-label={"启用 "+agent.name} aria-checked={agent.enabled}
          disabled={pending || !!busy} onClick={()=>change(agent.id,agent.enabled?"disable":"enable")}/>
      </div>
    </div>
    {agent.missing_reason && <p role="alert">{agent.missing_reason}</p>}
    {loading && !hasFields && <p role="status">正在读取助手选项…</p>}
    {error && <p role="alert">{error}</p>}
    {configurable && <>
      <div className="agent-fields">{field("model")}{field("thought_level")}{field("mode")}</div>
      <div className="agent-foot">
        {field("speed")}
        <div className="agent-buttons">
          {loading && <span role="status">正在读取助手选项…</span>}
          {dirty ? <button disabled={!!busy} onClick={()=>edit(initial)}>取消</button>
            : <button disabled={!!busy || !categories.some(k=>initial[k])} onClick={()=>edit({})}>沿用助手默认值</button>}
          <button className="agent-save" disabled={!dirty || !!busy || loading || pending} onClick={()=>void submit("configure")}>
            {busy==="configure"?"保存中…":"保存"}</button>
        </div>
      </div>
    </>}
    {message && <p role="status">{message}</p>}
  </section>;
}
