import { Alert, Button, Group, Stack, Tabs, Text, Textarea } from "@mantine/core";
import { useEffect, useRef, useState } from "react";
import { proactiveConflictSchema, type ProactiveRecord } from "../../api/contracts";
import { useGetProactiveRecordsQuery, useSaveProactiveRecordMutation } from "../../api/kondenApi";
import { useAppSelector } from "../../app/hooks";
import { createClientId } from "./clientId";

export function ProactivePanel({ sessionId, active }: { sessionId: string; active: boolean }) {
  const query = useGetProactiveRecordsQuery(sessionId, {
    skip: !active, pollingInterval: active ? 5000 : 0, refetchOnMountOrArgChange: true,
  });
  const data = query.currentData;
  if (!data) return <Text role={query.error ? "alert" : "status"}>
    {query.error ? "读取失败，请重新打开此页。" : "正在读取职责与议程…"}
  </Text>;
  return <Stack>
    <Text size="sm" c="dimmed">职责记录 Bot 的工作范围与依据，议程记录待办、进展和跟进安排。你可以直接纠正，保存后会通知 Bot。</Text>
    {query.error ? <Alert color="red">刷新失败，已保留当前正文和草稿。</Alert> : null}
    <Tabs defaultValue="role" keepMounted>
      <Tabs.List><Tabs.Tab value="role">职责</Tabs.Tab><Tabs.Tab value="agenda">议程</Tabs.Tab></Tabs.List>
      <Tabs.Panel value="role" pt="md"><RecordEditor sessionId={sessionId} record="role" data={data.role} /></Tabs.Panel>
      <Tabs.Panel value="agenda" pt="md"><RecordEditor sessionId={sessionId} record="agenda" data={data.agenda} /></Tabs.Panel>
    </Tabs>
    <Text size="xs" c="dimmed">时间安排在「例行任务」中查看和暂停；仅修改议程文字不会修改提醒。长期工作要求在「个人记忆」中管理。</Text>
    <Text size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>知识笔记目录：{data.notes_directory}</Text>
  </Stack>;
}

function RecordEditor({ sessionId, record, data }: {
  sessionId: string; record: "role" | "agenda"; data: ProactiveRecord;
}) {
  const label = record === "role" ? "职责" : "议程";
  const connectionId = useAppSelector((state) => state.runtime.connectionId);
  const [save, state] = useSaveProactiveRecordMutation();
  const [base, setBase] = useState(data);
  const [content, setContent] = useState(data.content);
  const [notice, setNotice] = useState("");
  const pending = useRef<{ deliveryId: string; version: string; content: string } | null>(null);
  const conflictResponse = proactiveConflictSchema.safeParse(state.error);
  const [latest, setLatest] = useState(data);
  useEffect(() => { setLatest(data); }, [data]);
  useEffect(() => {
    const conflict = proactiveConflictSchema.safeParse(state.error);
    if (conflict.success) setLatest(conflict.data.current);
  }, [state.error]);

  const conflict = latest.version !== base.version;
  async function submit() {
    if (connectionId === null) return;
    if (!pending.current || pending.current.version !== base.version || pending.current.content !== content) {
      pending.current = { deliveryId: createClientId(), version: base.version, content };
    }
    try {
      const updated = await save({ sessionId, connectionId, record, ...pending.current }).unwrap();
      setLatest(updated); setBase(updated); setContent(updated.content); pending.current = null;
      setNotice("已保存并通知 Bot 读取最新记录。");
    } catch { setNotice(""); } // 请求状态呈现失败；重试沿用同一消息身份。
  }
  return <Stack>
    {conflict ? <Alert color="orange" title={`${label}已有更新`}>
      <Text size="sm">草稿已保留，请核对最新正文后继续编辑。</Text>
      <Text size="sm" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{latest.content || "（为空）"}</Text>
      <Group mt="sm"><Button size="xs" variant="light" onClick={() => { setBase(latest); state.reset(); }}>已核对，继续编辑</Button>
        <Button size="xs" variant="subtle" onClick={() => { setBase(latest); setContent(latest.content); state.reset(); }}>使用最新正文</Button></Group>
    </Alert> : null}
    <Textarea label={`${label}正文`} autosize minRows={9} maxRows={24} value={content} disabled={state.isLoading}
      placeholder="尚无记录，可以留空。" onChange={(event) => { setContent(event.currentTarget.value); setNotice(""); }} />
    {state.error && !conflictResponse.success ? <Alert color="red">保存失败，草稿已保留，请重试。</Alert> : null}
    {notice ? <Text role="status" size="sm">{notice}</Text> : null}
    <Group>
      <Button loading={state.isLoading} disabled={!connectionId || content === base.content || conflict} onClick={() => void submit()}>保存{label}</Button>
      <Button variant="subtle" disabled={state.isLoading || content === base.content} onClick={() => {
        setBase(latest); setContent(latest.content); setNotice(""); state.reset();
      }}>撤销修改</Button>
    </Group>
  </Stack>;
}
