import { Alert, Badge, Button, Group, Paper, Stack, Text } from "@mantine/core";
import type { ExternalTask } from "../../api/externalContracts";
import { useAppSelector } from "../../app/hooks";
import { externalTaskLabel, externalTaskTitle, useExternalAction } from "./externalTask";

export function ExternalTaskCard({ task, sessionId, onOpen }: {
  task: ExternalTask; sessionId: string; onOpen: () => void;
}) {
  const live = useAppSelector((state) => state.runtime.external[sessionId]?.[task.task]);
  const progress = live?.round === task.round ? live.progress : null;
  return <Paper className="external-task-entry" withBorder radius="md" p="sm">
    <Group justify="space-between" gap="xs">
      <Text size="sm" fw={600} title={task.directory}>{externalTaskTitle(task)}</Text>
      <Badge variant="light" color={task.requests.some((r) => r.status === "user") ? "orange" : "gray"}>{externalTaskLabel(task)}</Badge>
    </Group>
    <Text size="xs" c="dimmed" lineClamp={2} mt={6}>{progress?.text || task.reply || task.brief}</Text>
    <Group justify="flex-end" mt={6}><Button size="compact-xs" variant="subtle" onClick={onOpen}>查看独立页 →</Button></Group>
  </Paper>;
}

export function ExternalApprovals({ task, sessionId, connectionId, disabled, onOpen }: {
  task: ExternalTask; sessionId: string; connectionId: string | null; disabled: boolean; onOpen?: () => void;
}) {
  const action = useExternalAction(task, sessionId, connectionId, disabled);
  const requests = onOpen === undefined ? task.requests : task.requests.filter((request) => request.status === "user");
  if (requests.length === 0) return null;
  return <Stack gap="xs" aria-label={`${task.agent} 的操作请求`}>
    {requests.map((request) => <Paper key={request.request} withBorder radius="md" p="sm"><Stack gap="xs">
      <Text size="sm" fw={600}>{task.agent} · {request.status === "user" ? "需要你的确认" : "操作请求"}</Text>
      {request.reason === null ? null : <Text size="sm" className="pre-wrap" lineClamp={onOpen === undefined ? undefined : 2} title={request.reason}>{request.reason}</Text>}
      {request.operation.locations?.map((location) => <Text key={location.path} size="xs" className="external-path">{location.path}</Text>)}
      {request.operation.title == null && request.operation.rawInput === undefined ? null : <details><summary>查看完整操作</summary>
        {request.operation.title == null ? null : <Text size="xs" className="external-operation">{request.operation.title}</Text>}
        {request.operation.rawInput === undefined ? null : <pre className="external-operation">{JSON.stringify(request.operation.rawInput, null, 2)}</pre>}
      </details>}
      {request.status === "bot" ? <Text size="xs" c="dimmed">Bot 正在判断这项请求。</Text> : <Group gap="xs" justify="flex-end">
        {request.options.map((option) => <Button key={option.optionId} size="compact-sm"
          variant={option.kind.startsWith("allow") ? "light" : "default"} disabled={action.blocked} loading={action.busy}
          onClick={() => { void action.run({ action: "decide", request: request.request, option: option.optionId }); }}>
          {({ allow_once: "允许一次", reject_once: "拒绝一次", allow_always: "总是允许", reject_always: "总是拒绝" })[option.kind]}</Button>)}
      </Group>}
      {onOpen === undefined ? null : <Button size="compact-xs" variant="subtle" onClick={onOpen}>去任务页看现场 →</Button>}
    </Stack></Paper>)}
    {action.error === null ? null : <Alert color="red" role="alert">{action.error}</Alert>}
  </Stack>;
}
