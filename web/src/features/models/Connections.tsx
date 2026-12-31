import {Button, Group, TextInput} from "@mantine/core";
import {IconChevronDown, IconRefresh} from "@tabler/icons-react";
import {useEffect, useRef, useState} from "react";
import {request} from "../../request";
import {catalogFailure, providerName} from "./modelUi";
import type {ChatGPTAuthorization} from "./useChatGPTAuthorization";

type State = {configured:boolean; chatgpt?:boolean; base_url?:string; has_key?:boolean};
type Directory = {readonly:boolean; providers:Record<string,State>};
const speech = "doubao-asr";

export function Connections({target, chatGPT, refresh, back}: {
  target?:string; chatGPT:ChatGPTAuthorization; refresh?:()=>void; back():void;
}) {
  const [data, setData] = useState<Directory>();
  const [error, fail] = useState("");
  const [version, reload] = useState(0);
  const [open, expand] = useState(target);
  useEffect(()=>{
    let live = true;
    request("connections").then(r=>r.json()).then(value=>{
      if (live) { setData(value); fail(""); }
    }, e=>{if (live) fail(String(e));});
    return ()=>{live=false};
  },[version, chatGPT.completed]);
  return <div className="settings-scroll connections">
    <Group justify="space-between" gap="xs" mb="sm">
      <span>密钥保存在本机，保存后不再显示。</span>
      <Group gap="xs">
        {target && <Button variant="light" size="xs" onClick={back}>返回模型配置</Button>}
        <Button size="xs" variant="subtle" leftSection={<IconRefresh size={14}/>}
          onClick={()=>{reload(v=>v+1); refresh?.();}}>重新读取</Button>
      </Group>
    </Group>
    {error && <p role="alert">{error}</p>}
    {!data && !error && <p>正在读取…</p>}
    {data?.readonly && <p>启动时指定的连接文件只读。请在外部文件中更新密钥和地址。</p>}
    {data && <div className="connection-list">
      {Object.entries(data.providers).map(([value,state])=>{
        const label = providerName(value);
        const selected = open===value;
        const login = state.chatgpt;
        const caption = login ? "ChatGPT 登录" : state.base_url!==undefined ? "本地服务"
          : value===speech ? "流式听写" : "API Key";
        return <section key={value} aria-label={label}>
          <button className="connection-row" aria-expanded={selected}
            onClick={()=>expand(selected ? undefined : value)}>
            <b>{label}</b><span>{caption}</span>
            <span className="connection-status" data-ready={state.configured}>
              {state.configured ? (login ? "已授权" : "已配置") : (login ? "未授权" : "未配置")}
            </span>
            <IconChevronDown size={16}/>
          </button>
          {selected && <Editor key={version} name={value} state={state} readonly={data.readonly}
            auth={login ? chatGPT : undefined} saved={next=>{setData(next); refresh?.();}}/>}
        </section>;
      })}
    </div>}
  </div>;
}

function Editor({name, state, readonly, auth, saved}: {
  name:string; state:State; readonly:boolean; auth?:ChatGPTAuthorization; saved(value:Directory):void;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const local = state.base_url!==undefined;
  const [address, setAddress] = useState(state.base_url ?? "");
  const [key, setKey] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState("");
  const [notice, report] = useState("");
  const [error, fail] = useState("");
  useEffect(()=>{panel.current?.scrollIntoView({block:"nearest"});},[error,notice,confirm]);
  const dirty = !!key || (local && address!==state.base_url);
  const editable = !readonly && !auth;
  function clear() {report(""); fail("");}
  async function run(action:"save"|"remove"|"test") {
    clear();
    setBusy(action);
    try {
      if (action==="test") {
        if (name===speech) await request("dictation/test", {});
        else await request("model-settings/catalog/"+name);
        report(name===speech ? "豆包连接成功。" : "连接成功，已读取模型目录。");
      } else {
        const body = action==="remove" ? {remove:true} : {api_key:key.trim(), ...(local && {base_url:address.trim()})};
        const next:Directory = await (await request("connections/"+name, body)).json();
        setKey("");
        setAddress(next.providers[name].base_url ?? "");
        setConfirm(false);
        saved(next);
        report(action==="remove" ? "已移除连接配置。" : "已保存，下次请求生效。");
      }
    } catch (e) {fail(catalogFailure(e));}
    finally {setBusy("");}
  }
  return <div className="connection-editor" ref={panel}>
    {name===speech && <p>听写音频发往豆包，按时长计费。测试连接使用已保存的模型和密钥，不录音、不发送音频。请在「模型配置 → 语音识别」中设置模型和听写偏好。</p>}
    {local && <TextInput label="服务地址" placeholder="http://127.0.0.1:8000/v1" value={address}
      disabled={!!busy || confirm} readOnly={readonly} onChange={e=>{setAddress(e.currentTarget.value); clear();}}/>}
    {editable && <TextInput label={local ? "API Key（可选）" : "API Key"} type="password" autoComplete="new-password"
      placeholder={state.has_key || (!local && state.configured) ? "输入新密钥以替换" : "粘贴 API Key"}
      disabled={!!busy || confirm} value={key} onChange={e=>{setKey(e.currentTarget.value); clear();}}/>}
    {local && state.has_key && editable && <p>此服务已配置密钥。更换地址时请重新填写，留空保存会清除旧密钥。</p>}
    <Group gap="xs">
      {confirm ? <>
        <span>移除后，使用此连接的功能将不可用。</span>
        <Button size="xs" color="red" loading={busy==="remove"} onClick={()=>run("remove")}>确认移除</Button>
        <Button size="xs" variant="default" disabled={!!busy} onClick={()=>setConfirm(false)}>取消</Button>
      </> : <>
        {auth && <Button size="xs" data-oai-siwc-button loading={auth.opening} disabled={!!busy || !auth.local}
          onClick={()=>{clear();auth.start();}}>{auth.waiting ? "重新打开授权页" : state.configured ? "重新授权" : "Continue with ChatGPT"}</Button>}
        {auth?.waiting && <span role="status">等待授权…</span>}
        {editable && <Button size="xs" loading={busy==="save"} disabled={!!busy || !dirty || !(local ? address : key).trim()}
          onClick={()=>run("save")}>{local ? "保存连接" : "保存密钥"}</Button>}
        <Button size="xs" variant="default" loading={busy==="test"} disabled={!!busy || dirty || !state.configured || auth?.waiting}
          onClick={()=>run("test")}>测试连接</Button>
        {editable && (state.configured || state.has_key) && <Button variant="subtle" size="xs" color="red"
          disabled={!!busy || dirty} onClick={()=>{setConfirm(true);clear();}}>移除连接</Button>}
      </>}
    </Group>
    {notice && <span role="status">{notice}</span>}
    {(error || auth?.message) && <span role="alert">{error || auth?.message}</span>}
  </div>;
}
