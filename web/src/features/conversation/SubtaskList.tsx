import { ActionIcon, Badge, Button, Group, Stack, Text } from "@mantine/core";
import { useLocalStorage } from "@mantine/hooks";
import { IconTrash } from "@tabler/icons-react";
import { z } from "zod";
import { useGetSubtasksQuery } from "../../api/kondenApi";

const STATUS_LABEL = {
  creating: "创建中",
  running: "运行中",
  waiting: "等待中",
  closed: "已结束",
  failed: "失败",
};

export function SubtaskList({ sessionId, onObserve }: {
  sessionId: string; onObserve: (commandId: string) => void;
}) {
  const query = useGetSubtasksQuery(sessionId);
  const [hidden, setHidden] = useLocalStorage<string[]>({
    key: "konden.hiddenSubagents",
    defaultValue: [],
    getInitialValueInEffect: false,
    deserialize: (value) => value === undefined ? [] : z.array(z.string().min(1)).parse(JSON.parse(value)),
  });
  const hiddenIds = new Set(hidden);
  const subtasks = (query.currentData ?? []).filter((item) => !hiddenIds.has(item.child_session_id));
  return <section className="agent-details-section" aria-label="子任务">
    <Group className="agent-details-label" justify="space-between" gap={6}>
      <Text size="xs" c="dimmed">子任务</Text>
      {subtasks.length === 0 ? null : <Text size="xs" c="dimmed">{subtasks.length} 项</Text>}
    </Group>
    {query.isError ? <Text role="alert" c="red" size="xs">子任务读取失败</Text>
      : query.isLoading ? <Text size="sm" c="dimmed">正在读取…</Text>
      : subtasks.length === 0 ? <Text size="sm" c="dimmed">无运行中的子任务</Text>
      : <Stack gap={0}>
        {subtasks.slice().reverse().map((subtask) => <Stack className="subtask-summary-row" key={subtask.command_id} gap={6}>
          <Group justify="space-between" gap={6}>
            <Badge size="xs" variant="light"
              color={subtask.status === "failed" ? "red" : subtask.status === "running" ? "ember" : "gray"}>
              {STATUS_LABEL[subtask.status]}
            </Badge>
            {subtask.status !== "closed" && subtask.status !== "failed" ? null : <ActionIcon
              variant="subtle" color="gray" size="md" title="从列表删除"
              aria-label={`删除子任务：${subtask.task}`}
              onClick={() => setHidden((current) => [...current, subtask.child_session_id])}>
              <IconTrash size={14} />
            </ActionIcon>}
          </Group>
          <Text size="xs" className="subtask-summary-task" lineClamp={4} title={subtask.task}>{subtask.task}</Text>
          <Button size="compact-xs" variant="subtle" color="gray" className="subtask-summary-open"
            aria-label={`查看子任务过程：${subtask.task}`}
            onClick={() => onObserve(subtask.command_id)}>查看过程</Button>
        </Stack>)}
      </Stack>}
  </section>;
}
