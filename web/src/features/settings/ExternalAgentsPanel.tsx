import { Alert, Button, Divider, Group, Loader, Select, Stack, Switch, Text, Textarea, TextInput } from "@mantine/core";
import { useState } from "react";
import { externalAgentSchema, type ExternalAgent, type ExternalSettings } from "../../api/externalContracts";
import { useCheckExternalAgentMutation, useGetExternalAgentsQuery, useSaveExternalAgentsMutation } from "../../api/kondenApi";
import { useAppSelector } from "../../app/hooks";

export function ExternalAgentsPanel() {
  const query = useGetExternalAgentsQuery();
  if (query.isLoading) return <Loader aria-label="加载外部 Agent" />;
  if (query.data === undefined) return <Alert color="red">外部 Agent 配置加载失败。<Button variant="subtle" onClick={() => { void query.refetch(); }}>重试</Button></Alert>;
  return <Editor key={JSON.stringify(query.data)} initial={query.data} />;
}

function Editor({ initial }: { initial: ExternalSettings }) {
  const [agents, setAgents] = useState(initial.agents);
  const connectionId = useAppSelector((state) => state.runtime.connectionId);
  const [save, saving] = useSaveExternalAgentsMutation();
  const [notice, setNotice] = useState<string | null>(null);
  const dirty = JSON.stringify(agents) !== JSON.stringify(initial.agents);
  function change(index: number, agent: ExternalAgent) { setAgents((current) => current.map((value, i) => i === index ? agent : value)); }
  return <Stack gap="lg" aria-label="外部 Agent 配置">
    <div><Text fw={600}>把执行交给专业 Agent</Text><Text size="sm" c="dimmed" mt={4}>
      Bot 在指定工作目录派单、检查成果，无需先关联项目。你可以查看进度、补充指令或停止工作。</Text></div>
    <Alert color="blue" variant="light">权限预设决定外部 Agent 能做什么。默认可直接修改工作目录中的文件、删除和运行普通命令，这些操作通常不会逐项请求批准。需要逐项判断写入时选择只读。收到的操作请求先由 Bot 判断。</Alert>
    {agents.map((agent, index) => <AgentEditor key={index} agent={agent} onChange={(value) => change(index, value)}
      onRemove={() => setAgents((current) => current.filter((_, i) => i !== index))} />)}
    <Group justify="space-between">
      <Button variant="subtle" onClick={() => setAgents((current) => [...current, { id: "", name: "", command: [""], mode: "", enabled: false }])}>添加外部 Agent</Button>
      <Button loading={saving.isLoading} disabled={connectionId === null || !dirty} onClick={async () => {
        if (connectionId === null) return;
        setNotice(null);
        const parsed = externalAgentSchema.array().safeParse(agents);
        if (!parsed.success || new Set(agents.map((a) => a.id)).size !== agents.length) { setNotice("请补全名称、唯一标识、启动命令和权限预设。"); return; }
        try { await save({ connectionId, settings: { agents: parsed.data } }).unwrap(); }
        catch { setNotice("保存失败，请检查连接后重试。"); }
      }}>保存配置</Button>
    </Group>
    {notice === null ? null : <Alert color="red" role="alert">{notice}</Alert>}
    {!dirty && saving.isSuccess ? <Text size="sm" role="status">配置已保存。</Text> : null}
  </Stack>;
}

function AgentEditor({ agent, onChange, onRemove }: { agent: ExternalAgent; onChange: (value: ExternalAgent) => void; onRemove: () => void }) {
  const connectionId = useAppSelector((state) => state.runtime.connectionId);
  const [check, checking] = useCheckExternalAgentMutation();
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);
  const presets = [{ value: "workspace-write", label: "可写项目目录（默认）" }, { value: "read-only", label: "只读" }, { value: "agent-full-access", label: "完全访问" }];
  return <Stack gap="sm">
    <Group justify="space-between"><Switch label="启用" checked={agent.enabled} onChange={(event) => onChange({ ...agent, enabled: event.currentTarget.checked })} />
      <Button variant="subtle" color="gray" size="compact-sm" onClick={onRemove}>移除登记</Button></Group>
    <Group grow align="start"><TextInput label="显示名称" value={agent.name} onChange={(event) => onChange({ ...agent, name: event.currentTarget.value })} />
      <TextInput label="唯一标识" description="小写字母、数字、连字符或下划线" value={agent.id} onChange={(event) => onChange({ ...agent, id: event.currentTarget.value })} /></Group>
    <Textarea label="启动命令" description="第一行是程序路径，其后每行一个参数。" autosize minRows={3} value={agent.command.join("\n")}
      onChange={(event) => onChange({ ...agent, command: event.currentTarget.value.split("\n") })} />
    {presets.some((preset) => preset.value === agent.mode) ? <Select label="权限预设" data={presets} value={agent.mode} allowDeselect={false}
      onChange={(mode) => { if (mode !== null) onChange({ ...agent, mode }); }} />
      : <TextInput label="权限预设标识" value={agent.mode} onChange={(event) => onChange({ ...agent, mode: event.currentTarget.value })} />}
    <Group><Button variant="default" loading={checking.isLoading} disabled={connectionId === null} onClick={async () => {
      if (connectionId === null) return;
      const parsed = externalAgentSchema.safeParse(agent);
      if (!parsed.success) { setResult({ ok: false, message: "请先补全这项登记。" }); return; }
      setResult(null);
      try { setResult(await check({ connectionId, agent: parsed.data }).unwrap()); }
      catch { setResult({ ok: false, message: "检测失败，请检查启动命令与本机登录后重试。" }); }
    }}>检测连接</Button><Text size="xs" c="dimmed">会建立一次空会话，不发送任务。</Text></Group>
    {result === null ? null : <Text size="sm" c={result.ok ? "green" : "red"} role="status">{result.message}</Text>}
    <Divider />
  </Stack>;
}
