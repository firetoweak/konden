import { Alert, Badge, Button, Group, ScrollArea, Stack, Text, Textarea } from "@mantine/core";
import { useState } from "react";
import type { ExternalTask } from "../../api/externalContracts";
import { useAppSelector } from "../../app/hooks";
import { ExternalApprovals } from "./ExternalTasks";
import { externalTaskLabel, externalTaskTitle, externalWorking, useExternalAction } from "./externalTask";
import { MarkdownMessage } from "./MarkdownMessage";
import { useFollowOutput } from "./useFollowOutput";

export function ExternalTaskPage({ task, sessionId, connectionId, disabled, onBack }: {
  task: ExternalTask; sessionId: string; connectionId: string | null; disabled: boolean; onBack?: () => void;
}) {
  const live = useAppSelector((state) => state.runtime.external[sessionId]?.[task.task]);
  const progress = live?.round === task.round ? live.progress : null;
  const action = useExternalAction(task, sessionId, connectionId, disabled);
  const [text, setText] = useState("");
  const working = externalWorking(task);
  const follow = useFollowOutput(`${sessionId}:${task.task}`, working, true);
  const notice = task.message ?? (task.status === "ended" && task.stop_reason === "cancelled" ? "当前工作已停止，已经产生的修改不会撤销。" : null);
  return <div className="external-task-page">
    <Stack className="subtask-panel-header" gap="xs">
      {onBack === undefined ? null : <Button variant="subtle" size="compact-sm" onClick={onBack} style={{ alignSelf: "flex-start" }}>← 返回子任务</Button>}
      <Group justify="space-between" gap="xs">
        <Text size="sm" fw={600} title={task.directory}>{externalTaskTitle(task)}</Text>
        <Badge variant="light">{externalTaskLabel(task)}</Badge>
        {!working ? null : <Button size="compact-xs" variant="subtle" color="gray" disabled={action.blocked}
          onClick={() => { void action.run({ action: "stop" }); }}>停止工作</Button>}
      </Group>
    </Stack>
    <ScrollArea className="subtask-panel-scroll" viewportRef={follow.viewportRef} type="hover">
      <Stack className="subtask-panel-content" gap="md" ref={follow.contentRef}>
        <details><summary>派单要求与目录</summary><Stack gap="xs" mt="xs">
          <Text size="xs" c="dimmed" className="external-path">{task.directory}</Text><Text size="sm" className="pre-wrap">{task.brief}</Text>
        </Stack></details>
        {notice === null ? null : <Alert color={task.status === "unknown" ? "orange" : "gray"}>{notice}</Alert>}
        <ExternalApprovals task={task} sessionId={sessionId} connectionId={connectionId} disabled={disabled} />
        {progress?.tool == null ? null : <Text size="sm" c="dimmed" role="status" lineClamp={2} title={progress.tool.title}>{progress.tool.title} · {progress.tool.status === "completed" ? "已完成" : progress.tool.status === "failed" ? "失败" : "进行中"}</Text>}
        {(progress?.text || task.reply) ? <MarkdownMessage content={progress?.text || task.reply} streaming={working && !!progress?.text} /> : <Text size="sm" c="dimmed">等待外部 Agent 输出…</Text>}
        {task.files.length === 0 ? null : <Stack gap={4}><Text size="xs" fw={600}>涉及文件</Text>
          {task.files.map((file) => <Text key={file} size="xs" className="external-path">{file}</Text>)}</Stack>}
        {task.instructions.length === 0 ? null : <details><summary>历史补充指令（{task.instructions.length}）</summary>
          <Stack gap="xs" mt="xs">{task.instructions.map((entry) => <Text key={entry.round} size="xs" className="pre-wrap">{entry.actor === "user" ? "你" : "Bot"}：{entry.text}</Text>)}</Stack>
        </details>}
      </Stack>
    </ScrollArea>
    {follow.following ? null : <Button className="subtask-jump" size="compact-xs" variant="subtle" onClick={follow.scrollToBottom}>回到最新</Button>}
    <Stack gap="xs" p="md">
      {task.can_continue || working ? <form onSubmit={(event) => { event.preventDefault();
        if (text.trim()) void action.run({ action: "instruct", text }).then((ok) => { if (ok) setText(""); }); }}>
        <Textarea aria-label={`给 ${task.agent} 补充指令`} placeholder="补充指令，先停下当前工作再继续" autosize minRows={2} maxRows={6}
          value={text} disabled={action.blocked} onChange={(event) => setText(event.currentTarget.value)} />
        <Group justify="flex-end" mt="xs"><Button type="submit" size="compact-sm" disabled={action.blocked || !text.trim()} loading={action.busy}>补充指令</Button></Group>
      </form> : <Text size="sm" c="dimmed">这项外部任务暂时无法继续。</Text>}
      {action.error === null ? null : <Alert color="red" role="alert">{action.error}</Alert>}
    </Stack>
  </div>;
}
