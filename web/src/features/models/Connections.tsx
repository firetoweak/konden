import {ActionIcon, Button, Group, Stack, Switch, Text, TextInput} from "@mantine/core";
import {IconChevronDown, IconPlus, IconRefresh, IconTrash} from "@tabler/icons-react";
import {useEffect, useRef, useState} from "react";
import {hotwordLimit, normalizeHotwords, readHotwords, saveHotwords} from "../conversation/hotwords";
import {request} from "../../request";
import {catalogFailure, providerName} from "./modelUi";
import type {ChatGPTAuthorization} from "./useChatGPTAuthorization";

type State = {configured:boolean; chatgpt?:boolean; base_url?:string; has_key?:boolean};
type Directory = {readonly:boolean; providers:Record<string,State>};
const speech = "doubao-asr";

export function Connections({speechContextKey, target, chatGPT, refresh, back}: {
  speechContextKey:string; target?:string; chatGPT:ChatGPTAuthorization; refresh?:()=>void; back():void;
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
          : value===speech ? "流式听写 2.0" : "API Key";
        return <section key={value} aria-label={label}>
          <button className="connection-row" aria-expanded={selected}
            onClick={()=>expand(selected ? undefined : value)}>
            <b>{label}</b><span>{caption}</span>
            <span className="connection-status" data-ready={state.configured}>
              {state.configured ? (login ? "已授权" : "已配置") : (login ? "未授权" : "未配置")}
            </span>
            <IconChevronDown size={16}/>
          </button>
          {selected && <Editor speechContextKey={speechContextKey} key={version} name={value} state={state} readonly={data.readonly}
            auth={login ? chatGPT : undefined} saved={next=>{setData(next); refresh?.();}}/>}
        </section>;
      })}
    </div>}
  </div>;
}

function Hotwords({contextKey}: {contextKey:string}) {
  const [open, setOpen] = useState(false);
  const [fields, setFields] = useState(()=>readHotwords(contextKey));
  const [baseline, setBaseline] = useState(fields);
  const dirty = fields.length!==baseline.length || fields.some((value,i)=>value!==baseline[i]);
  const [saved, setSaved] = useState(false);
  const words = normalizeHotwords(fields);
  const count = Array.from(words.join("")).length;
  const over = count > hotwordLimit;
  function edit(next: string[]) {
    setFields(next);
    setSaved(false);
  }
  function save() {
    saveHotwords(contextKey, words);
    setFields(words);
    setBaseline(words);
    setSaved(true);
  }
  return <Stack gap={6} role="group" aria-label="固定热词">
    <button type="button" className="hotword-toggle" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <IconChevronDown size={16} aria-hidden="true"/>
      <b>固定热词</b>
      <span>{words.length} 个词</span>
      {dirty && <strong>未保存</strong>}
      <span style={{marginLeft:"auto", color:over ? "var(--mantine-color-error)" : undefined}}>{count}/{hotwordLimit} 字</span>
    </button>
    <div hidden={!open}>
      <Stack gap={6}>
        <Text size="xs" c="dimmed">每框填一个正确写法。保存在当前浏览器，每次听写都会发给豆包。</Text>
        {fields.length>0 && <div className="hotword-list">
          {fields.map((word, index)=><Group key={index} gap={4} wrap="nowrap">
            <TextInput flex={1} miw={0} aria-label={`固定热词 ${index+1}`} value={word}
              autoFocus={!word && index===fields.length-1}
              onChange={e=>edit(fields.map((value,i)=>i===index ? e.currentTarget.value : value))}/>
            <ActionIcon size="lg" variant="subtle" color="red" aria-label={`删除热词 ${index+1}`} title="删除热词"
              onClick={()=>edit(fields.filter((_,i)=>i!==index))}><IconTrash size={17}/></ActionIcon>
          </Group>)}
        </div>}
        {over && <span role="alert">共 {count} 字，超过 {hotwordLimit} 字，无法保存。</span>}
        <Group gap="xs">
          <Button size="xs" variant="default" leftSection={<IconPlus size={14}/>} onClick={()=>edit([...fields, ""])}>添加热词</Button>
          <Button size="xs" variant="light" disabled={over || !dirty} onClick={save}>保存热词</Button>
          {saved && <span role="status">{words.length ? "热词已保存" : "热词已清除"}</span>}
        </Group>
      </Stack>
    </div>
  </Stack>;
}

function Editor({speechContextKey, name, state, readonly, auth, saved}: {
  speechContextKey:string; name:string; state:State; readonly:boolean; auth?:ChatGPTAuthorization; saved(value:Directory):void;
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
    {name===speech && <>
      <p>音频发往豆包，按时长计费。测试连接不录音。</p>
      <Switch label="使用近期对话辅助识别" description="从当前话题最近 500 字中提取双方对话片段和热词，发给豆包。"
        defaultChecked={localStorage.getItem(speechContextKey)==="1"}
        onChange={e=>localStorage.setItem(speechContextKey,e.currentTarget.checked ? "1" : "0")}/>
      <Hotwords key={speechContextKey} contextKey={speechContextKey}/>
    </>}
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
