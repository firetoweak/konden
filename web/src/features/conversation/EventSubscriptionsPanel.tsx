import { Alert, Badge, Button, Group, MultiSelect, NativeSelect, Stack, Text, TextInput } from "@mantine/core";
import { useState } from "react";
import {
  createEventSubscriptionSchema, eventSourceSchema, githubEventKindSchema,
  type EventSource, type EventSubscription, type GithubEventKind,
} from "../../api/contracts";
import {
  useCreateEventSubscriptionMutation,
  useGetEventSubscriptionsQuery,
  useRefreshEventSourcesMutation,
  useSetEventSubscriptionStateMutation,
} from "../../api/kondenApi";
import { formatMessageTime } from "./messageTime";

const STATUS_LABEL: Record<EventSubscription["status"], string> = {
  active: "启用", paused_by_user: "你已暂停", paused_for_absence: "无人查看已暂停",
  expired: "已失效", cancelled: "已取消",
};
const SOURCE_LABEL: Record<EventSource, string> = { mail: "邮箱 · Agently", github: "GitHub" };
const GITHUB_KIND_LABEL: Record<GithubEventKind, string> = {
  opened: "新 PR", pushed: "PR 新提交", ready_for_review: "草稿转正", wrong_base: "目标分支错误",
  checks_finished: "CI 完成", conflicting: "合并冲突", merged: "PR 合并", closed: "PR 关闭",
  main_ci_failed: "主干 CI 变红", main_ci_still_red: "主干 CI 持续红", main_ci_recovered: "主干 CI 恢复",
};

function subscriptionSummary(subscription: EventSubscription) {
  if (subscription.source === "mail") return subscription.filters.sender || "全部收件箱邮件";
  const { repo, pr, kinds, author } = subscription.filters;
  return [repo, pr === undefined ? "全部 PR" : `PR #${pr}`,
    kinds?.length ? kinds.map((kind) => GITHUB_KIND_LABEL[kind]).join("、") : "全部事件",
    author ? `作者 ${author}` : ""].filter(Boolean).join(" · ");
}

export function EventSubscriptionsPanel({ sessionId, connectionId, active }: {
  sessionId: string; connectionId: string | null; active: boolean;
}) {
  const query = useGetEventSubscriptionsQuery(sessionId, {
    skip: !active, pollingInterval: active ? 5000 : 0, refetchOnMountOrArgChange: true,
  });
  const [create, creating] = useCreateEventSubscriptionMutation();
  const [setState, changing] = useSetEventSubscriptionStateMutation();
  const [refresh, refreshing] = useRefreshEventSourcesMutation();
  const [sourceKind, setSourceKind] = useState<EventSource>("mail");
  const [sender, setSender] = useState("");
  const [repo, setRepo] = useState("");
  const [pr, setPr] = useState("");
  const [kinds, setKinds] = useState<GithubEventKind[]>([]);
  const [note, setNote] = useState("");
  const [notice, setNotice] = useState("");
  const [inputError, setInputError] = useState("");
  const data = query.currentData;
  const busy = creating.isLoading || changing.isLoading || refreshing.isLoading;
  const failure: unknown = creating.error ?? changing.error ?? refreshing.error;
  if (!data) return <Text role={query.error ? "alert" : "status"} size="sm">
    {query.error ? "读取事件订阅失败，请重新打开此页。" : "正在读取事件订阅…"}
  </Text>;
  const source = data.sources.find((item) => sourceKind === "github" && item.source === "github"
    && item.source_key === `github:${repo.trim().toLowerCase()}`)
    ?? data.sources.find((item) => item.source === sourceKind && !item.source_key)
    ?? data.sources.find((item) => item.source === sourceKind);

  async function add() {
    if (connectionId === null) return;
    setNotice(""); setInputError(""); changing.reset(); refreshing.reset();
    const parsed = createEventSubscriptionSchema.safeParse(sourceKind === "mail"
      ? { source: "mail", sender, note }
      : { source: "github", repo: repo.trim(), ...(pr.trim() ? { pr: Number(pr) } : {}), kinds, note });
    if (!parsed.success) {
      setInputError(sourceKind === "github" && repo.trim() ? "PR 编号须为正整数。" : "请填写 owner/repo 格式的仓库名。");
      return;
    }
    try {
      await create({ sessionId, connectionId, ...parsed.data }).unwrap();
      setSender(""); setRepo(""); setPr(""); setKinds([]); setNote("");
      setNotice("已添加订阅，从现在开始接收新变化。");
    } catch { /* 请求错误由下方提示呈现，保留输入。 */ }
  }

  async function change(subscriptionId: string, action: "pause" | "resume" | "cancel") {
    if (connectionId === null) return;
    setNotice(""); setInputError(""); creating.reset(); refreshing.reset();
    try {
      await setState({ sessionId, connectionId, subscriptionId, action }).unwrap();
      setNotice(action === "resume" ? "已恢复，只接收恢复后的新变化。" : action === "pause" ? "已暂停订阅。" : "已取消订阅。");
    } catch { /* 请求错误由下方提示呈现。 */ }
  }

  return <Stack gap="md">
    <Stack gap="xs">
      <NativeSelect label="来源" value={sourceKind} disabled={busy}
        data={eventSourceSchema.options.map((value) => ({ value, label: SOURCE_LABEL[value] }))}
        onChange={(event) => {
          setSourceKind(eventSourceSchema.parse(event.currentTarget.value));
          setNotice(""); setInputError(""); creating.reset(); changing.reset(); refreshing.reset();
        }} />
      {source?.ready ? <Text size="sm" style={{ overflowWrap: "anywhere" }}>
        {sourceKind === "mail" ? `已授权邮箱：${source.address}` : "GitHub 已就绪"}
      </Text> : <Alert color="orange" title={`${SOURCE_LABEL[sourceKind]} 尚未就绪`}>
        {source?.message ?? (sourceKind === "mail"
          ? "请安装 Agently CLI，并在本机运行 agently-cli auth login 完成授权。"
          : "请安装 GitHub CLI，并在本机运行 gh auth login 完成授权。")}
      </Alert>}
      <Button size="compact-xs" variant="subtle" w="fit-content" loading={refreshing.isLoading} disabled={busy}
        onClick={() => { setNotice(""); creating.reset(); changing.reset(); void refresh(sessionId); }}>重新检查来源</Button>
      {sourceKind === "mail" ? <TextInput label="发件人筛选" placeholder="留空接收全部；也可填写邮箱或 @域名" value={sender}
        disabled={busy} onChange={(event) => setSender(event.currentTarget.value)} /> : <>
        <TextInput label="仓库" placeholder="owner/repo" value={repo} required disabled={busy}
          onChange={(event) => setRepo(event.currentTarget.value)} />
        <TextInput label="PR 编号" placeholder="可选，留空关注仓库" inputMode="numeric" value={pr} disabled={busy}
          onChange={(event) => setPr(event.currentTarget.value)} />
        <MultiSelect label="事件类型" placeholder="可选，留空关注全部事件" value={kinds} clearable disabled={busy}
          data={githubEventKindSchema.options.map((value) => ({ value, label: GITHUB_KIND_LABEL[value] }))}
          onChange={(values) => setKinds(githubEventKindSchema.array().parse(values))} />
      </>}
      <TextInput label="关注说明" placeholder="可选，告诉 Bot 为什么关注" value={note}
        disabled={busy} onChange={(event) => setNote(event.currentTarget.value)} />
      <Button size="xs" w="fit-content" loading={creating.isLoading}
        disabled={connectionId === null || busy || !source?.ready || (sourceKind === "github" && !repo.trim())}
        onClick={() => void add()}>添加订阅</Button>
    </Stack>
    {query.error ? <Alert color="orange">刷新失败，当前显示上次读取的订阅。</Alert> : null}
    {failure ? <Alert color="red">{typeof failure === "string" ? failure : "操作失败，请检查连接后重试。"}</Alert> : null}
    {inputError ? <Alert color="red">{inputError}</Alert> : null}
    {notice ? <Text role="status" size="sm">{notice}</Text> : null}
    <Stack gap="sm">
      <Text className="agent-details-label" size="xs" c="dimmed">订阅</Text>
      {data.subscriptions.length === 0 ? <Text size="sm" c="dimmed">暂无事件订阅</Text> : null}
      {data.subscriptions.map((subscription) => {
        const ended = subscription.status === "expired" || subscription.status === "cancelled";
        const summary = subscriptionSummary(subscription);
        const label = subscription.note || summary;
        return <Stack key={subscription.subscription_id} gap={5} p="xs" style={{ border: "1px solid var(--mantine-color-default-border)", borderRadius: "var(--mantine-radius-sm)" }}>
          <Group gap="xs" justify="space-between">
            <Text size="sm" fw={500}>{SOURCE_LABEL[subscription.source]}</Text>
            <Badge size="xs" color={subscription.status === "active" ? "ember" : "gray"} variant="light">{STATUS_LABEL[subscription.status]}</Badge>
          </Group>
          <Text size="xs" style={{ overflowWrap: "anywhere" }}>{summary}</Text>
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
          <Text size="xs" c="dimmed">{formatMessageTime(delivery.delivered_at).short} · {SOURCE_LABEL[delivery.source]}</Text>
          <Text size="sm" style={{ overflowWrap: "anywhere" }}>{delivery.summary}</Text>
        </div>)}
      </Stack>
    </details>
  </Stack>;
}
