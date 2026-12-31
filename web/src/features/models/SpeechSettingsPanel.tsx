import {ActionIcon, Anchor, Button, Group, Stack, Switch, Text, TextInput} from "@mantine/core";
import {IconChevronDown, IconPlus, IconTrash} from "@tabler/icons-react";
import {useEffect, useState} from "react";
import {hotwordLimit, normalizeHotwords} from "../conversation/hotwords";
import {request} from "../../request";

type Preferences = {model:string; smart:boolean; recent:boolean; hotwords:string[]};
const endpoint = "dictation/settings";

export function SpeechSettingsPanel({configure}: {configure(provider:string):void}) {
  const [settings, setSettings] = useState<Preferences>();
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(()=>{
    const controller = new AbortController();
    const {signal} = controller;
    request(endpoint, undefined, signal).then(r=>r.json()).then(setSettings)
      .catch(e=>{if (!signal.aborted) setError(String(e))});
    return ()=>controller.abort();
  }, []);

  async function save(change: {model:string} | {smart:boolean} | {recent:boolean} | {hotwords:string[]}) {
    setSaving(true);
    setError("");
    try {
      const updated: Preferences = await (await request(endpoint, change)).json();
      setSettings(updated);
      return updated;
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  }
  return <div className="speech-settings-scroll">
    <Stack gap="md" maw={620}>
      <Group justify="space-between" gap="xs">
        <b>豆包语音识别</b>
        <Button size="xs" variant="light" onClick={()=>configure("doubao-asr")}>前往供应商连接</Button>
      </Group>
      <Text component="div" size="sm" c="dimmed">听写音频发往豆包，按时长计费。使用同一数据目录的桌面端和网页端共享以下设置。</Text>
      {error && <Text role="alert" c="red">{error}</Text>}
      {settings && <>
        <SpeechModel baseline={settings.model ?? ""} saving={saving} save={save}/>
        <Switch label="智能整理" checked={settings.smart ?? false} disabled={saving || !settings.model}
          description="按口述修正、删改或整理成列表。需先保存支持此功能的模型（如 Realtime 2.5），更换模型后自动关闭。"
          onChange={e=>void save({smart:e.currentTarget.checked})}/>
        <Switch label="使用近期对话辅助识别" description="从当前话题最近 500 字中提取双方对话片段和热词，发给豆包。"
          checked={settings.recent} disabled={saving}
          onChange={e=>void save({recent:e.currentTarget.checked})}/>
        <Hotwords words={settings.hotwords} saving={saving} save={save}/>
      </>}
    </Stack>
  </div>;
}

function SpeechModel({baseline, saving, save}: {
  baseline:string; saving:boolean; save(change:{model:string}):Promise<Preferences|undefined>;
}) {
  const [draft, setDraft] = useState<string>();
  const [saved, setSaved] = useState(false);
  const value = draft ?? baseline;
  const model = value.trim();
  const dirty = model !== baseline;
  const error = /[\s\p{Cc}]/u.test(model) ? "模型 ID 不能包含空白或控制字符。"
    : Array.from(model).length > 256 ? "模型 ID 不能超过 256 个字符。" : undefined;
  async function submit() {
    if (await save({model})) {
      setDraft(undefined);
      setSaved(true);
    }
  }
  return <Stack gap={6}>
    <TextInput label="语音识别模型 ID" placeholder="例如 seed-asr-realtime-2.5-261225"
      description={<>填写豆包 Realtime 模型 ID，留空使用默认识别服务。<Anchor size="xs"
        href="https://docs.volcengine.com/docs/doubao-voice/real-time-speech-recognition?lang=zh" target="_blank" rel="noreferrer">查看官方接口文档</Anchor>（展开 session → audio → input → transcription → model）</>}
      value={value} disabled={saving} error={error} autoComplete="off" spellCheck={false}
      onChange={e=>{setDraft(e.currentTarget.value); setSaved(false);}}/>
    <Group gap="xs">
      <Button size="xs" variant="light" disabled={saving || !!error || !dirty} onClick={submit}>保存模型</Button>
      {dirty && <Text size="xs" c="dimmed">模型未保存</Text>}
      {saved && <span role="status">{baseline ? "模型已保存，下次听写生效" : "已恢复默认识别服务"}</span>}
    </Group>
  </Stack>;
}

function Hotwords({words:baseline, saving, save}: {
  words:string[]; saving:boolean; save(change:{hotwords:string[]}):Promise<Preferences|undefined>;
}) {
  const [open, setOpen] = useState(false);
  const [draft, setFields] = useState<string[]>();
  const fields = draft ?? baseline;
  const dirty = fields.length!==baseline.length || fields.some((value,i)=>value!==baseline[i]);
  const [saved, setSaved] = useState(false);
  const words = normalizeHotwords(fields);
  const count = Array.from(words.join("")).length;
  const over = count > hotwordLimit;
  function edit(next: string[]) {
    setFields(next);
    setSaved(false);
  }
  async function submit() {
    if (await save({hotwords:words})) {
      setFields(undefined);
      setSaved(true);
    }
  }
  return <Stack gap={6} role="group" aria-label="固定热词">
    <button type="button" className="hotword-toggle" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <IconChevronDown size={16} aria-hidden="true"/>
      <b>固定热词</b>
      <span>{words.length} 个词</span>
      {dirty && <strong>未保存</strong>}
      <span style={{marginLeft:"auto", color:over ? "var(--mantine-color-error)" : undefined}}>{count}/{hotwordLimit} 字</span>
    </button>
    <fieldset hidden={!open} disabled={saving} style={{border:0,padding:0,margin:0,minWidth:0}}>
      <Stack gap={6}>
        <Text component="div" size="xs" c="dimmed">每框填一个正确写法。每次听写都会把已保存的热词发给豆包。</Text>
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
          <Button size="xs" variant="light" disabled={over || !dirty} onClick={submit}>保存热词</Button>
          {saved && <span role="status">{words.length ? "热词已保存" : "热词已清除"}</span>}
        </Group>
      </Stack>
    </fieldset>
  </Stack>;
}
