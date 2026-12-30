import {ActionIcon, Button, Group, Stack, Switch, Text, TextInput} from "@mantine/core";
import {IconChevronDown, IconPlus, IconTrash} from "@tabler/icons-react";
import {useState} from "react";
import {hotwordLimit, normalizeHotwords, readHotwords, saveHotwords} from "../conversation/hotwords";

export function SpeechSettingsPanel({contextKey, configure}: {contextKey:string; configure(provider:string):void}) {
  return <div className="speech-settings-scroll">
    <Stack key={contextKey} gap="md" maw={620}>
      <Group justify="space-between" gap="xs">
        <b>豆包语音识别</b>
        <Button size="xs" variant="light" onClick={()=>configure("doubao-asr")}>前往供应商连接</Button>
      </Group>
      <Text component="div" size="sm" c="dimmed">听写音频发往豆包，按时长计费。以下偏好仅保存在当前浏览器。</Text>
      <Switch label="使用近期对话辅助识别" description="从当前话题最近 500 字中提取双方对话片段和热词，发给豆包。"
        defaultChecked={localStorage.getItem(contextKey)==="1"}
        onChange={e=>localStorage.setItem(contextKey,e.currentTarget.checked ? "1" : "0")}/>
      <Hotwords contextKey={contextKey}/>
    </Stack>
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
          <Button size="xs" variant="light" disabled={over || !dirty} onClick={save}>保存热词</Button>
          {saved && <span role="status">{words.length ? "热词已保存" : "热词已清除"}</span>}
        </Group>
      </Stack>
    </div>
  </Stack>;
}
