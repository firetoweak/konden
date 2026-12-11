import { Alert, Badge, Button, Center, Group, Loader, Paper, ScrollArea, Stack, Text, Textarea } from "@mantine/core";
import { IconArrowDown, IconChevronDown, IconChevronUp } from "@tabler/icons-react";
import { useState } from "react";

import { useGetSubtasksQuery, useObserveSubtaskQuery, useSendSubtaskInputMutation } from "../../api/kondenApi";
import { useAppSelector } from "../../app/hooks";
import { StepDisclosure } from "./ExecutionProcess";
import { ExternalTasks } from "./ExternalTasks";
import { createClientId } from "./clientId";
import { MarkdownMessage } from "./MarkdownMessage";
import { PrivateMessageNotice } from "./PrivateMessageNotice";
import { useFollowOutput } from "./useFollowOutput";
import { visibleTimeline } from "./visibleTimeline";

export function SubtaskPanel({ parentSessionId, commandId }: {
  parentSessionId: string; commandId: string;
}) {
  const query = useObserveSubtaskQuery({ parentSessionId, commandId });
  const subtasks = useGetSubtasksQuery(parentSessionId);
  const status = subtasks.currentData?.find((item) => item.command_id === commandId)?.status;
  const [taskOpened, setTaskOpened] = useState(false);
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [deliveryId, setDeliveryId] = useState(() => createClientId());
  const [send, sending] = useSendSubtaskInputMutation();
  const observation = query.currentData;
  const runtime = useAppSelector((state) => observation === undefined ? undefined : state.runtime.sessions[observation.session_id]);
  const connectionId = useAppSelector((state) => state.runtime.connectionId);
  const connected = connectionId !== null;
  const activity = runtime?.activity ?? observation?.activity;
  const result = observation?.result ?? null;
  const live = connected && (activity === "running" || runtime?.activePreview != null || runtime?.activeThinking != null);
  const follow = useFollowOutput(observation?.session_id, live, observation?.conversation != null);
  const conversation = observation?.conversation;
  const closed = result !== null || observation?.closing === true || status === "closed" || status === "failed";
  async function submit() {
    if (connectionId === null || closed || !text.trim()) return;
    setError(null);
    try {
      await send({ parentSessionId, commandId, connectionId, deliveryId, text }).unwrap();
      setText("");
      setDeliveryId(createClientId());
    } catch { setError("消息尚未确认送达，请检查连接和子任务状态后重试。"); }
  }
  const items = conversation == null ? [] : visibleTimeline(
    conversation, runtime?.committed ?? {}, runtime?.activePreview ?? null, runtime?.tools ?? {},
    runtime?.committedThinking ?? {}, runtime?.activeThinking ?? null, runtime?.activity ?? null,
  );
  const label = result !== null
    ? result.failure !== null ? "执行失败" : "协作已结束"
    : observation?.closing === true ? "正在结束" : !connected ? "连接中断" : status === "failed" ? "执行失败" : status === "closed" ? "协作已结束"
      : conversation === null ? "正在创建" : activity === "running" || status === "running" ? "运行中" : "等待中";

  return <div className="subtask-page">
    <Stack className="subtask-panel-header" gap={8}>
      <Group justify="space-between" wrap="nowrap">
        <Badge variant="light">{label}</Badge>
        {observation === undefined ? null : <Button
          aria-expanded={taskOpened}
          color="gray"
          onClick={() => setTaskOpened((value) => !value)}
          rightSection={taskOpened ? <IconChevronUp size={13} /> : <IconChevronDown size={13} />}
          size="compact-xs"
          variant="subtle"
        >{taskOpened ? "收起任务" : "展开任务"}</Button>}
      </Group>
      {observation === undefined ? null : taskOpened
        ? <ScrollArea.Autosize className="subtask-task-scroll" mah="40vh" type="hover">
          <Text className="pre-wrap" fz={12} c="dimmed">{observation.task}</Text>
        </ScrollArea.Autosize>
        : <Text className="pre-wrap" fz={12} c="dimmed" lineClamp={3}>{observation.task}</Text>}
    </Stack>
    {query.isError ? <Alert color="red" m="md">无法读取子任务过程</Alert>
      : observation === undefined ? <Center><Loader size="sm" /></Center>
      : <ScrollArea className="subtask-panel-scroll" viewportRef={follow.viewportRef} type="hover">
        <Stack className="subtask-panel-content" gap="md" ref={follow.contentRef}>
          {conversation == null || observation === undefined ? null : <ExternalTasks tasks={conversation.external_tasks}
            sessionId={observation.session_id} connectionId={connectionId} disabled={closed} />}
          {items.length === 0 ? <Text c="dimmed" size="sm">{conversation === null && status !== "failed" ? "正在创建子任务…" : "尚无执行记录"}</Text> : null}
          {items.length === 0 ? null : <Paper className="execution-process subtask-process" withBorder radius="md">
            <Stack className="execution-steps" gap={4}>
              {items.map((item, index) => item.kind === "user"
                ? <Stack key={item.key} gap={4}><Text size="xs" c="dimmed">你</Text><MarkdownMessage content={item.text} streaming={false} /></Stack>
                : item.kind === "step" ? item.recipient != null
                  ? <Stack key={item.key} gap={4} p="sm">
                    {item.recipient === "main" ? <Badge variant="light" color="gray" size="sm">发给主线</Badge>
                      : <Text size="xs" c="dimmed">回复给你</Text>}
                    <MarkdownMessage content={item.text ?? ""} streaming={false} />
                  </Stack>
                  : <StepDisclosure key={item.key} step={item} index={index} expandRunning />
                : <PrivateMessageNotice key={item.key} communication={{ key: item.key, message: item, bidirectional: false, messages: [item] }}
                    agentName={conversation?.agent_name ?? "子任务"} />)}
            </Stack>
          </Paper>}
          {runtime?.lastError == null ? null : <Alert color="red">{runtime.lastError}</Alert>}
          {result?.failure == null ? null : <Alert color="red" title="执行失败">{result.failure}</Alert>}
          {result?.reason == null ? null : <Text c="dimmed" size="sm">结束原因：{result.reason}</Text>}
        </Stack>
      </ScrollArea>}
    {follow.following ? null : <Button className="subtask-jump" size="compact-sm" variant="light"
      leftSection={<IconArrowDown size={14} />} onClick={follow.scrollToBottom}>回到最新</Button>}
    <Stack gap="xs" p="md">
      {closed ? <Text size="sm" c="dimmed">{observation?.closing ? "正在收尾，暂时不能发送消息。" : "这条工作线已结束，历史仍可查看。"}</Text>
        : <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
          <Textarea aria-label="给子任务发送消息" placeholder="直接补充要求或询问进展" autosize minRows={2} maxRows={6}
            value={text} disabled={!connected || sending.isLoading || conversation == null}
            onChange={(event) => { setText(event.currentTarget.value); setDeliveryId(createClientId()); }} />
          <Group justify="flex-end" mt="xs"><Button type="submit" size="compact-sm" loading={sending.isLoading}
            disabled={!connected || !text.trim() || conversation == null}>发送消息</Button></Group>
        </form>}
      {error === null ? null : <Alert color="red" role="alert">{error}</Alert>}
    </Stack>
  </div>;
}
