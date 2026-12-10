import { Alert, Badge, Button, Group, NativeSelect, Stack, Text, TextInput } from "@mantine/core";
import { useState } from "react";
import type { EventSubscription } from "../../api/contracts";
import {
  useCreateEventSubscriptionMutation,
  useGetEventSubscriptionsQuery,
  useSetEventSubscriptionStateMutation,
} from "../../api/kondenApi";
import { formatMessageTime } from "./messageTime";

const STATUS_LABEL: Record<EventSubscription["status"], string> = {
  active: "启用", paused_by_user: "你已暂停", paused_for_absence: "无人查看已暂停",
  expired: "已失效", cancelled: "已取消",
};

export function EventSubscriptionsPanel({ sessionId, connectionId, active }: {
  sessionId: string; connectionId: string | null; active: boolean;
}) {
  const query = useGetEventSubscriptionsQuery(sessionId, {
    skip: !active, pollingInterval: active ? 5000 : 0, refetchOnMountOrArgChange: true,
  });
  const [create, creating] = useCreateEventSubscriptionMutation();
  const [setState, changing] = useSetEventSubscriptionStateMutation();
  const [sender, setSender] = useState("");
  const [note, setNote] = useState("");
  const [notice, setNotice] = useState("");
  const data = query.currentData;
  const busy = creating.isLoading || changing.isLoading;
  const failure: unknown = creating.error ?? changing.error;
  if (!data) return <Text role={query.error ? "alert" : "status"} size="sm">
    {query.error ? "读取事件订阅失败，请重新打开此页。" : "正在读取事件订阅…"}
  </Text>;
  const source = data.sources.find((item) => item.source === "mail");

  async function add() {
    if (connectionId === null) return;
    setNotice(""); changing.reset();
    try {
      await create({ sessionId, connectionId, sender, note }).unwrap();
      setSender(""); setNote(""); setNotice("已添加订阅，从现在开始接收新邮件。");
    } catch { /* 请求错误由下方提示呈现，保留输入。 */ }
  }

  async function change(subscriptionId: string, action: "pause" | "resume" | "cancel") {
    if (connectionId === null) return;
    setNotice(""); creating.reset();
    try {
      await setState({ sessionId, connectionId, subscriptionId, action }).unwrap();
      setNotice(action === "resume" ? "已恢复，只接收恢复后的新邮件。" : action === "pause" ? "已暂停订阅。" : "已取消订阅。");
    } catch { /* 请求错误由下方提示呈现。 */ }
  }

  return <Stack gap="md">
    <Stack gap="xs">
      <NativeSelect label="来源" value="mail" data={[{ value: "mail", label: "邮箱 · Agently" }]} />
      {source?.ready ? <Text size="sm" style={{ overflowWrap: "anywhere" }}>已授权邮箱：{source.address}</Text>
        : <Alert color="orange" title="邮箱尚未就绪">{source?.message ?? "请安装 Agently CLI，并在本机运行 agently-cli auth login 完成授权。"}</Alert>}
      <Button size="compact-xs" variant="subtle" w="fit-content" loading={query.isFetching}
        onClick={() => void query.refetch()}>重新检查邮箱</Button>
      <TextInput label="发件人筛选" placeholder="留空接收全部；也可填写邮箱或 @域名" value={sender}
        disabled={busy} onChange={(event) => setSender(event.currentTarget.value)} />
      <TextInput label="关注说明" placeholder="可选，告诉 Bot 为什么关注" value={note}
        disabled={busy} onChange={(event) => setNote(event.currentTarget.value)} />
      <Button size="xs" w="fit-content" loading={creating.isLoading}
        disabled={connectionId === null || busy || !source?.ready} onClick={() => void add()}>添加订阅</Button>
    </Stack>
    {query.error ? <Alert color="orange">刷新失败，当前显示上次读取的订阅。</Alert> : null}
    {failure ? <Alert color="red">{typeof failure === "string" ? failure : "操作失败，请检查连接后重试。"}</Alert> : null}
    {notice ? <Text role="status" size="sm">{notice}</Text> : null}
    <Stack gap="sm">
      <Text className="agent-details-label" size="xs" c="dimmed">订阅</Text>
      {data.subscriptions.length === 0 ? <Text size="sm" c="dimmed">暂无事件订阅</Text> : null}
      {data.subscriptions.map((subscription) => {
        const ended = subscription.status === "expired" || subscription.status === "cancelled";
        const label = subscription.note || subscription.filters.sender || "全部新邮件";
        return <Stack key={subscription.subscription_id} gap={5} p="xs" style={{ border: "1px solid var(--mantine-color-default-border)", borderRadius: "var(--mantine-radius-sm)" }}>
          <Group gap="xs" justify="space-between">
            <Text size="sm" fw={500}>邮箱 · Agently</Text>
            <Badge size="xs" color={subscription.status === "active" ? "ember" : "gray"} variant="light">{STATUS_LABEL[subscription.status]}</Badge>
          </Group>
          <Text size="xs" style={{ overflowWrap: "anywhere" }}>{subscription.filters.sender || "全部收件箱邮件"}</Text>
          <Text size="xs" c="dimmed">创建者：{subscription.owner === "main" ? "主线" : `子任务 ${subscription.owner}`}{subscription.created_by === "user" ? " · 你添加" : ""}</Text>
          {subscription.note ? <Text size="sm" style={{ overflowWrap: "anywhere" }}>{subscription.note}</Text> : null}
          {subscription.last_error ? <Text size="xs" c="red" role="alert">{subscription.last_error}</Text> : null}
          {ended ? null : <Group gap="xs">
            <Button size="compact-xs" variant="light" disabled={connectionId === null || busy}
              aria-label={`${subscription.status === "active" ? "暂停" : "恢复"} ${label}`}
              onClick={() => void change(subscription.subscription_id, subscription.status === "active" ? "pause" : "resume")}>
              {subscription.status === "active" ? "暂停" : "恢复"}
            </Button>
            <Button size="compact-xs" variant="subtle" color="gray" disabled={connectionId === null || busy}
              aria-label={`取消 ${label}`} onClick={() => void change(subscription.subscription_id, "cancel")}>取消</Button>
          </Group>}
        </Stack>;
      })}
    </Stack>
    <details>
      <summary>最近收到（{data.recent_deliveries.length}）</summary>
      <Stack gap="xs" mt="xs">
        {data.recent_deliveries.length === 0 ? <Text size="sm" c="dimmed">尚无送达记录</Text> : null}
        {data.recent_deliveries.map((delivery) => <div key={delivery.delivery_id}>
          <Text size="xs" c="dimmed">{formatMessageTime(delivery.delivered_at).short} · 邮箱</Text>
          <Text size="sm" style={{ overflowWrap: "anywhere" }}>{delivery.summary}</Text>
        </div>)}
      </Stack>
    </details>
  </Stack>;
}
