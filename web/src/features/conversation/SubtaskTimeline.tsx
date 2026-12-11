import { Group, Stack, Text } from "@mantine/core";
import { BotAvatar } from "./ChatPresentation";
import { attachmentUrl } from "./AttachmentTile";
import { FileAttachmentTile } from "./FileAttachmentTile";
import { StepDisclosure } from "./ExecutionProcess";
import { MarkdownMessage } from "./MarkdownMessage";
import { PrivateMessageNotice } from "./PrivateMessageNotice";
import { stepHeading } from "./stepHeading";
import { timelineTurns } from "./timelineTurns";
import type { VisibleItem, VisibleStep } from "./visibleTimeline";

export function SubtaskTimeline({ items, sessionId }: { items: VisibleItem[]; sessionId: string }) {
  const communications = new Map(timelineTurns(items).flatMap((turn) => turn.communications).map((item) => [item.key, item]));
  const groups: ({ kind: "process"; key: string; steps: VisibleStep[] } | { kind: "item"; key: string; item: VisibleItem })[] = [];
  for (const item of items) {
    if (item.kind === "private_message" && !communications.has(item.key)) continue;
    const last = groups.at(-1);
    if (item.kind === "step" && item.recipient == null) {
      if (last?.kind === "process") last.steps.push(item);
      else groups.push({ kind: "process", key: item.key, steps: [item] });
    } else groups.push({ kind: "item", key: item.key, item });
  }
  return groups.map((group) => {
    if (group.kind === "process") {
      const running = group.steps.slice().reverse().find((step) => step.pending || step.tools.some((tool) => tool.status === "running"));
      return <details className="subtask-execution" key={group.key}>
        <summary>🔧 执行过程（{group.steps.length} 步）{running === undefined ? null : <Text component="span" size="xs" c="dimmed" ml="xs">{stepHeading(running)}</Text>}</summary>
        <Stack gap={4} mt="xs">{group.steps.map((step, index) => <StepDisclosure key={step.key} step={step} index={index} sessionId={sessionId} />)}</Stack>
      </details>;
    }
    const item = group.item;
    if (item.kind === "private_message") return <PrivateMessageNotice key={item.key} communication={communications.get(item.key)!} agentName="子任务" selfSessionId={sessionId} />;
    const user = item.kind === "user";
    return <article className={`subtask-message ${user ? "subtask-message-user" : "subtask-message-assistant"}`} key={item.key} aria-label={user ? "你的消息" : "子任务的回复"}>
      {!user ? <BotAvatar name="子任务" sessionId={sessionId} /> : null}
      <Stack className="subtask-message-bubble" gap={6}>
        <MarkdownMessage content={item.text ?? ""} streaming={item.kind === "step" && item.pending} />
        <Group gap="xs">{item.files.map((file) => <FileAttachmentTile key={file.attachment_id} name={file.name} size={file.size} href={attachmentUrl(sessionId, file.attachment_id)} />)}</Group>
      </Stack>
    </article>;
  });
}
