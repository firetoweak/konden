import { Button, Group, Paper, ScrollArea, Stack, Text } from "@mantine/core";
import { IconCheck, IconX } from "@tabler/icons-react";
import { useState } from "react";

import type { ConversationView } from "../../api/contracts";

type Control = ConversationView["session"]["control_approvals"][number];
type Decide = (requestId: string, approved: boolean) => Promise<void>;

function ControlRequest({ control, disabled, onDecide }: {
  control: Control;
  disabled: boolean;
  onDecide: Decide;
}) {
  const [pending, setPending] = useState<boolean | null>(null);
  const [failed, setFailed] = useState(false);

  async function decide(approved: boolean) {
    setPending(approved);
    setFailed(false);
    try {
      await onDecide(control.request_id, approved);
    } catch {
      setFailed(true);
    } finally {
      setPending(null);
    }
  }

  return <Stack component="section" aria-label={control.summary} gap={4}>
    <Text className="pre-wrap" fz={13}>{control.summary}</Text>
    <Text c="dimmed" className="pre-wrap" fz={12}>风险：{control.risk}</Text>
    <Group justify="flex-end" gap="xs">
      <Button color="gray" disabled={disabled || pending !== null} loading={pending === false}
        leftSection={<IconX size={14} />} onClick={() => void decide(false)} size="compact-sm" variant="light">
        取消
      </Button>
      <Button color="ember" disabled={disabled || pending !== null} loading={pending === true}
        leftSection={<IconCheck size={14} />} onClick={() => void decide(true)} size="compact-sm" variant="light">
        确认
      </Button>
    </Group>
    {failed ? <Text role="alert" c="red" size="sm">未能取得操作结果，请检查连接后重试。</Text> : null}
  </Stack>;
}

export function ControlConfirmation({ controls, disabled, onDecide }: {
  controls: Control[];
  disabled: boolean;
  onDecide: Decide;
}) {
  if (controls.length === 0) return null;
  return (
    <Paper aria-label="待处理" component="section" mb={8} p="sm" radius="md" withBorder>
      <Stack gap="sm">
        <Text fw={600} size="sm">待处理 · {controls.length} 项</Text>
        <ScrollArea.Autosize mah="40dvh" type="auto">
          <Stack gap="md">
            {controls.map((control) => <ControlRequest key={control.request_id} control={control}
              disabled={disabled} onDecide={onDecide} />)}
          </Stack>
        </ScrollArea.Autosize>
      </Stack>
    </Paper>
  );
}
