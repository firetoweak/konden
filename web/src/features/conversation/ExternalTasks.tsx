import { Accordion, Alert, Badge, Button, Group, ScrollArea, Stack, Text, Textarea } from "@mantine/core";
import { useState } from "react";
import type { ExternalTask } from "../../api/externalContracts";
import { useActExternalMutation } from "../../api/kondenApi";
import { useAppSelector } from "../../app/hooks";
import { MarkdownMessage } from "./MarkdownMessage";

const labels = { starting: "正在交付", running: "进行中", stopping: "正在停止", ended: "本轮已结束", unknown: "结果未知", unavailable: "暂时无法继续" };

export function ExternalTasks({ tasks, sessionId, connectionId, disabled }: {
  tasks: ExternalTask[]; sessionId: string; connectionId: string | null; disabled: boolean;
}) {
  if (tasks.length === 0) return null;
  return <ScrollArea.Autosize mah="40dvh" mb={8} type="auto" aria-label="外部执行任务">
    <Accordion multiple defaultValue={tasks.filter((task) => task.status !== "ended").map((task) => task.task)} variant="contained">
      {tasks.map((task) => <Task key={`${task.session_id ?? sessionId}:${task.task}`} task={task}
        sessionId={task.session_id ?? sessionId} connectionId={connectionId} disabled={disabled} />)}
    </Accordion>
  </ScrollArea.Autosize>;
}

function Task({ task, sessionId, connectionId, disabled }: { task: ExternalTask; sessionId: string; connectionId: string | null; disabled: boolean }) {
  const live = useAppSelector((state) => state.runtime.external[sessionId]?.[task.task]);
  const progress = live?.round === task.round ? live.progress : null;
  const [act, acting] = useActExternalMutation();
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const working = task.status === "running" || task.status === "starting" || task.status === "stopping";
  const pending = task.requests.length > 0;
  const stopped = task.status === "ended" && task.stop_reason === "cancelled";
  const notice = task.message ?? (stopped ? "当前工作已停止，已经产生的修改不会撤销。" : null);
  const blocked = disabled || connectionId === null || acting.isLoading || task.status === "stopping";
  async function run(input: { action: "instruct"; text: string } | { action: "stop" } | { action: "decide"; request: string; option: string }) {
    if (connectionId === null) return;
    setError(null);
    try {
      const result = await act(input.action === "decide" ? { connectionId, sessionId, ...input }
        : { connectionId, sessionId, task: task.task, ...input }).unwrap();
      if (result.ok !== true) setError(result.error ?? "操作结果未确认，请核对任务状态。");
      else if (input.action === "instruct") setText("");
    } catch { setError("操作结果未确认，请检查连接与任务的最新状态。"); }
  }
  return <Accordion.Item value={task.task}>
    <Accordion.Control><Group gap="sm" wrap="nowrap"><Text size="sm" fw={600} title={task.directory}>{task.agent} · {task.directory.split(/[\\/]/).filter(Boolean).at(-1) ?? task.directory}</Text>
      <Badge variant="light" color={pending ? "orange" : task.status === "unknown" ? "red" : "gray"}>{pending ? "等待决定" : stopped ? "已停止" : labels[task.status]}</Badge></Group></Accordion.Control>
    <Accordion.Panel><Stack gap="sm">
      <Text size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>{task.directory}</Text>
      {pending ? <details><summary>任务要求</summary><Text size="sm" className="pre-wrap">{task.brief}</Text></details>
        : <Text size="sm" className="pre-wrap">{task.brief}</Text>}
      {notice === null ? null : <Alert color={task.status === "unknown" ? "orange" : "gray"}>{notice}</Alert>}
      {task.requests.map((request) => <Stack key={request.request} gap="xs" pt="xs" style={{ borderTop: "1px solid var(--mantine-color-default-border)" }}>
        <Text size="sm" fw={600} lineClamp={2} title={request.operation.title ?? "操作请求"}>{request.operation.title ?? "操作请求"}</Text>
        {request.reason === null ? null : <Text size="sm" className="pre-wrap">{request.reason}</Text>}
        {request.operation.locations?.map((location) => <Text key={location.path} size="xs" style={{ overflowWrap: "anywhere" }}>{location.path}</Text>)}
        {request.operation.rawInput === undefined ? null : <details><summary>查看完整操作</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 12, margin: 0 }}>{JSON.stringify(request.operation.rawInput, null, 2)}</pre></details>}
        {request.status === "bot" ? <Text size="xs" c="dimmed">Bot 正在判断这项请求。</Text> : <Group justify="flex-end" gap="xs">
          {request.options.map((option) => <Button key={option.optionId} size="compact-sm" variant={option.kind.startsWith("allow") ? "light" : "default"}
            disabled={blocked} loading={acting.isLoading} onClick={() => { void run({ action: "decide", request: request.request, option: option.optionId }); }}>
            {({ allow_once: "允许一次", reject_once: "拒绝一次", allow_always: "总是允许", reject_always: "总是拒绝" })[option.kind]}</Button>)}
        </Group>}
      </Stack>)}
      {progress?.tool == null ? null : <Text size="xs" c="dimmed">{progress.tool.title} · {progress.tool.status === "completed" ? "已完成" : progress.tool.status === "failed" ? "失败" : "进行中"}</Text>}
      {progress?.plan.map((entry, index) => <Text key={index} size="xs" c={entry.status === "completed" ? "dimmed" : undefined}>
        {entry.status === "completed" ? "已完成" : entry.status === "in_progress" ? "进行中" : "待处理"} · {entry.content}</Text>)}
      {(progress?.text || task.reply) ? <MarkdownMessage content={progress?.text || task.reply} streaming={working} /> : null}
      {task.files.length === 0 ? null : <div><Text size="xs" fw={600}>涉及文件</Text>{task.files.map((file) => <Text key={file} size="xs" style={{ overflowWrap: "anywhere" }}>{file}</Text>)}</div>}
      {task.instructions.filter((entry) => entry.actor === "user").map((entry) => <Text key={entry.round} size="xs" className="pre-wrap">你的补充指令：{entry.text}</Text>)}
      {task.can_continue || working ? <form onSubmit={(event) => { event.preventDefault(); if (text.trim()) void run({ action: "instruct", text }); }}>
        <Textarea aria-label={`给 ${task.agent} 补充指令`} placeholder="补充指令，先停下当前工作再继续" autosize minRows={2}
          value={text} disabled={blocked} onChange={(event) => setText(event.currentTarget.value)} />
        <Group justify="flex-end" mt="xs" gap="xs">
          {!working ? null : <Button variant="subtle" color="gray" disabled={blocked} onClick={() => { void run({ action: "stop" }); }}>停止当前工作</Button>}
          <Button type="submit" size="compact-sm" disabled={blocked || !text.trim()} loading={acting.isLoading}>补充指令</Button>
        </Group>
      </form> : null}
      {error === null ? null : <Alert color="red" role="alert">{error}</Alert>}
    </Stack></Accordion.Panel>
  </Accordion.Item>;
}
