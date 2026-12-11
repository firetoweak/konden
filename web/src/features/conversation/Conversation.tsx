import {
  Alert,
  Box,
  Button,
  Center,
  Group,
  Loader,
  Stack,
  Text,
  ThemeIcon,
} from "@mantine/core";
import {
  IconAlertCircle,
  IconArrowDown,
  IconCheck,
  IconSparkles,
} from "@tabler/icons-react";
import { useCallback, useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";
import type { VirtuosoHandle } from "react-virtuoso";
import { useParams } from "react-router-dom";

import {
  useCancelTurnMutation,
  useGetConversationQuery,
  useGetSubtasksQuery,
  useResolveControlMutation,
  useSelectSessionMutation,
  useSendInputMutation,
  useRetryTurnMutation,
} from "../../api/kondenApi";
import { useAppDispatch, useAppSelector } from "../../app/hooks";
import { kondenMark } from "../../app/brand";
import { ConversationWelcome } from "../../app/ConversationWelcome";
import {
  controlNotice,
  outgoingConfirmed,
  outgoingFailed,
  outgoingHydrated,
  outgoingQueued,
  outgoingRemoved,
  viewing,
  type OutgoingUserMessage,
} from "../../realtime/runtimeSlice";
import { Composer, type RestoredComposerDraft, type SentAttachmentMeta } from "./Composer";
import { ClarificationCard } from "./ClarificationCard";
import { createClientId } from "./clientId";
import {
  loadFailedUserMessages,
  removeFailedUserMessage,
  saveFailedUserMessages,
  upsertFailedUserMessage,
} from "./outgoingStorage";
import { attachmentUrl } from "./AttachmentTile";
import { FileAttachmentTile } from "./FileAttachmentTile";
import { UserMessage } from "./UserMessage";
import { ErrorDetails, ErrorNotice } from "./ErrorNotice";
import { ContentPage } from "./ContentPage";
import { ExecutionProcess } from "./ExecutionProcess";
import { MarkdownMessage } from "./MarkdownMessage";
import { formatMessageTime } from "./messageTime";
import { PrivateMessageNotice } from "./PrivateMessageNotice";
import { ControlConfirmation } from "./ControlConfirmation";
import { ExternalApprovals } from "./ExternalTasks";
import { ExternalTaskPage } from "./ExternalTaskPage";
import { externalTaskLabel, externalTaskTitle, subtaskLabel } from "./externalTask";
import type { ExternalTask } from "../../api/externalContracts";
import { SessionAttention } from "./SessionAttention";
import { ScheduledWait } from "./ScheduledWait";
import { ThinkingBlock } from "./ThinkingBlock";
import { turnNeedsSubtaskHint } from "./subtask";
import {
  timelineTurns,
  turnIsSettled,
  turnNeedsSilentEnd,
  turnNeedsThinkingHint,
  turnReplies,
  type TimelineTurn,
} from "./timelineTurns";
import { ConversationTimeline } from "./ConversationTimeline";
import { registerTimelineFocus } from "./timelineFocus";
import { visibleTimeline } from "./visibleTimeline";
import { SubtaskPanel } from "./SubtaskPanel";
import { BotAvatar, ChatPresentation, MessageMenu, type MessageReference } from "./ChatPresentation";

const privateReading = new Map<string, { following: boolean; count: number }>();
const sendChains = new Map<string, Promise<void>>();

function enqueueSend(key: string, task: () => Promise<void>): Promise<void> {
  const previous = sendChains.get(key) ?? Promise.resolve();
  const next = previous.catch(() => {}).then(task);
  const tracked = next.finally(() => {
    if (sendChains.get(key) === tracked) sendChains.delete(key);
  });
  sendChains.set(key, tracked);
  return next;
}

type OpenPage = { kind: "subtask"; commandId: string }
  | { kind: "external"; ownerSessionId: string; taskId: string; returnSubtaskCommandId?: string }
  | { kind: "error"; title: string; message: string };

function turnHasOutput(turn: TimelineTurn, outputId: string): boolean {
  return [turn.active, turn.final, ...turn.process].some((step) => step?.outputId === outputId);
}

export type ConversationHandle = { observeSubtask: (commandId: string) => void };

export function Conversation({ agentName, agentNames = [], ref }: {
  agentName?: string; agentNames?: string[]; ref?: Ref<ConversationHandle>;
}) {
  const dispatch = useAppDispatch();
  const { sessionId: routeSessionId } = useParams();
  const routeId = routeSessionId ?? "";
  const connectionId = useAppSelector((state) => state.runtime.connectionId);
  const ownerSessionId = useAppSelector((state) => state.runtime.ownerSessionId);
  const sessionId = routeId;
  const [openPage, setOpenPage] = useState<OpenPage | null>(null);
  useImperativeHandle(ref, () => ({
    observeSubtask: (commandId) => setOpenPage({ kind: "subtask", commandId }),
  }), []);
  const runtime = useAppSelector((state) => state.runtime.sessions[sessionId]);
  const selected = useGetConversationQuery(sessionId, {
    skip: routeSessionId === undefined,
  });
  const subtasks = useGetSubtasksQuery(sessionId, { skip: routeSessionId === undefined });
  const timelineRef = useRef<VirtuosoHandle>(null);
  const wheelAreaRef = useRef<HTMLDivElement>(null);
  const focusRef = useRef<(outputId: string) => void>(() => {});
  const [following, setFollowingState] = useState(privateReading.get(sessionId)?.following ?? true);
  const [quote, setQuote] = useState<MessageReference | null>(null);
  const [quoteReturn, setQuoteReturn] = useState<number | null>(null);
  const jumpRef = useRef<(id: string) => void>(() => {});
  const readCount = useRef(privateReading.get(sessionId)?.count ?? null);
  const messageKeys = (selected.currentData?.items ?? [])
    .filter((item) => item.kind === "user" || (item.kind === "step"
      && ((item.text ?? "").trim() !== "" || (item.files ?? []).length > 0)))
    .map((item) => item.kind === "step" ? `output:${item.output_id}` : item.message_id);
  const count = messageKeys.length;
  const [newCount, setNewCount] = useState(0);
  const setFollowing = useCallback((value: boolean) => {
    setFollowingState(value);
    const old = privateReading.get(sessionId);
    privateReading.set(sessionId, { following: value, count: old?.count ?? 0 });
  }, [sessionId]);
  useEffect(() => {
    if (selected.currentData === undefined) return;
    if (following || readCount.current === null) readCount.current = count;
    setNewCount(Math.max(0, count - readCount.current));
    privateReading.set(sessionId, { following, count: readCount.current });
  }, [count, following, selected.currentData, sessionId]);
  const [highlightedKey, setHighlightedKey] = useState<string | null>(null);
  const [quotedMessage, setQuotedMessage] = useState<string | null>(null);
  const [restoredDraft, setRestoredDraft] = useState<RestoredComposerDraft | null>(null);
  const [selectSession] = useSelectSessionMutation();
  const [sendInput] = useSendInputMutation();
  const [resolveControl] = useResolveControlMutation();
  const [cancelTurn, stopping] = useCancelTurnMutation();
  const [retryTurn, retrying] = useRetryTurnMutation();
  const hydratedSessionRef = useRef<string | null>(null);
  const outgoing = runtime?.outgoing ?? [];

  useEffect(() => {
    dispatch(viewing(sessionId === "" ? null : sessionId));
    return () => {
      dispatch(viewing(null));
    };
  }, [dispatch, sessionId]);

  useEffect(() => {
    if (sessionId === "" || selected.currentData === undefined) return;
    const committedIds = new Set(
      selected.currentData.items.flatMap((item) =>
        item.kind === "user" && item.delivery_id != null ? [item.delivery_id] : [],
      ),
    );
    if (hydratedSessionRef.current !== sessionId) {
      hydratedSessionRef.current = sessionId;
      const stored = loadFailedUserMessages(sessionId);
      const remaining = stored.filter((item) => !committedIds.has(item.deliveryId));
      if (remaining.length > 0) {
        dispatch(outgoingHydrated({ sessionId, messages: remaining }));
      }
      if (remaining.length !== stored.length) {
        saveFailedUserMessages(sessionId, remaining);
      }
    }
    for (const item of outgoing) {
      if (committedIds.has(item.deliveryId)) {
        dispatch(outgoingConfirmed({ sessionId, deliveryId: item.deliveryId }));
        removeFailedUserMessage(sessionId, item.deliveryId);
      }
    }
  }, [dispatch, outgoing, selected.currentData, sessionId]);

  useEffect(() => registerTimelineFocus((outputId) => focusRef.current(outputId)), []);

  useEffect(() => {
    if (highlightedKey === null && quotedMessage === null) return;
    const timer = window.setTimeout(() => { setHighlightedKey(null); setQuotedMessage(null); }, 2400);
    return () => window.clearTimeout(timer);
  }, [highlightedKey, quotedMessage]);

  useEffect(() => {
    if (connectionId === null || routeSessionId === undefined) {
      return;
    }
    if (ownerSessionId === sessionId) {
      return;
    }
    void selectSession({ connectionId, sessionId });
  }, [connectionId, ownerSessionId, routeSessionId, selectSession, sessionId]);

  const conversation = selected.currentData;
  const notice = runtime?.controlNotice ?? conversation?.session.control_message ?? null;
  const [noticeDismissed, setNoticeDismissed] = useState(false);
  useEffect(() => {
    setNoticeDismissed(false);
  }, [notice]);
  if (
    conversation === undefined &&
    (selected.isLoading || selected.isUninitialized || selected.isFetching)
  ) {
    return (
      <Center h="100%">
        <Stack align="center" gap="sm">
          <Loader size="sm" />
          <Text c="dimmed" size="sm">
            正在打开会话…
          </Text>
        </Stack>
      </Center>
    );
  }
  if (selected.isError || conversation === undefined) {
    const missing =
      selected.isError &&
      "status" in selected.error &&
      selected.error.status === 404;
    return (
      <Center h="100%" p="xl">
        <Alert color="red" icon={<IconAlertCircle size={18} />} title="无法打开会话">
          {missing ? "这个会话不存在。请从左侧新建或选择会话。" : "会话加载失败"}
        </Alert>
      </Center>
    );
  }
  const items = visibleTimeline(
    conversation,
    runtime?.committed ?? {},
    runtime?.activePreview ?? null,
    runtime?.tools ?? {},
    runtime?.committedThinking ?? {},
    runtime?.activeThinking ?? null,
    runtime?.activity ?? null,
    outgoing,
  );
  const turns = timelineTurns(items);
  const firstUnread = newCount === 0 ? undefined : messageKeys.at(-newCount);
  jumpRef.current = (id) => {
    const index = turns.findIndex((turn) => (turn.user?.messageId ?? turn.user?.key) === id || turnReplies(turn, true).some((reply) => reply.key === id));
    if (index < 0) return;
    if (quoteReturn === null) timelineRef.current?.getState((state) => setQuoteReturn(state.scrollTop));
    setFollowing(false);
    setQuotedMessage(id);
    timelineRef.current?.scrollIntoView({ index, align: "start",
      calculateViewLocation: () => ({ index, align: "start" }),
      done: () => requestAnimationFrame(() => {
        const viewport = wheelAreaRef.current?.parentElement?.querySelector<HTMLElement>(".virtual-timeline");
        const target = Array.from(viewport?.querySelectorAll<HTMLElement>("[data-message-id]") ?? [])
          .find((message) => message.dataset.messageId === id);
        if (viewport !== null && viewport !== undefined && target !== undefined)
          viewport.scrollTop += target.getBoundingClientRect().top - viewport.getBoundingClientRect().top - 20;
      }),
    });
  };
  focusRef.current = (outputId: string) => {
    const index = turns.findIndex((turn) => turnHasOutput(turn, outputId));
    if (index < 0) return;
    setFollowing(false);
    setHighlightedKey(turns[index].key);
    timelineRef.current?.scrollToIndex({ index, align: "center" });
  };
  const running = !conversation.deleted && runtime?.activity === "running";
  const lastError = running ? null : runtime?.lastError ?? conversation.session.last_error;
  const compactPhase =
    runtime?.conversationStatus?.compactPhase ?? conversation.compact_phase;
  const lastTurnKey = turns.at(-1)?.key;
  const awaitingControl = conversation.session.control_approvals.length > 0;
  const subtasksOpen = conversation.session.has_open_subtasks;
  const externalPage = openPage?.kind === "external" ? openPage : null;
  const externalTask = externalPage === null ? undefined : conversation.external_tasks.find((task) =>
    (task.session_id ?? sessionId) === externalPage.ownerSessionId && task.task === externalPage.taskId);
  const openExternal = (task: ExternalTask, owner: string, returnCommand?: string) => setOpenPage({
    kind: "external", ownerSessionId: owner, taskId: task.task, returnSubtaskCommandId: returnCommand,
  });

  function submitOutgoing(message: OutgoingUserMessage, activeConnectionId: string) {
    const targetSessionId = sessionId;
    dispatch(outgoingQueued({ sessionId: targetSessionId, message: { ...message, status: "sending", error: null } }));
    setFollowing(true);
    requestAnimationFrame(() => timelineRef.current?.scrollToIndex({ index: "LAST", align: "end" }));
    return enqueueSend(`session:${targetSessionId}`, async () => {
      try {
        await sendInput({
          connectionId: activeConnectionId,
          sessionId: targetSessionId,
          deliveryId: message.deliveryId,
          text: message.text,
          artifactRefs: message.artifactRefs,
          interrupt: false,
        }).unwrap();
        removeFailedUserMessage(targetSessionId, message.deliveryId);
        dispatch(controlNotice({ sessionId: targetSessionId, message: null }));
      } catch (cause) {
        const error = requestErrorMessage(cause, "消息发送失败，请确认后端连接后重试。");
        dispatch(outgoingFailed({
          sessionId: targetSessionId,
          deliveryId: message.deliveryId,
          error,
        }));
        upsertFailedUserMessage(targetSessionId, { ...message, status: "failed", error });
      }
    });
  }

  function send(text: string, artifactRefs: string[], meta?: SentAttachmentMeta) {
    if (connectionId === null) {
      return;
    }
    const images = meta?.images ?? artifactRefs.filter((ref) => ref.startsWith("sha256:"));
    const files = meta?.files ?? [];
    const message: OutgoingUserMessage = {
      deliveryId: `web-${createClientId()}`,
      text,
      artifactRefs,
      images,
      files,
      createdAt: new Date().toISOString(),
      status: "sending",
      error: null,
    };
    void submitOutgoing(message, connectionId);
  }

  function retryOutgoing(deliveryId: string) {
    if (connectionId === null) return;
    const message = outgoing.find((item) => item.deliveryId === deliveryId);
    if (message === undefined) return;
    void submitOutgoing(message, connectionId);
  }

  function restoreOutgoing(deliveryId: string) {
    const message = outgoing.find((item) => item.deliveryId === deliveryId);
    if (message === undefined) return;
    setRestoredDraft({
      id: createClientId(),
      text: message.text,
      images: message.images,
      files: message.files,
    });
    dispatch(outgoingRemoved({ sessionId, deliveryId }));
    removeFailedUserMessage(sessionId, deliveryId);
  }

  function discardOutgoing(deliveryId: string) {
    dispatch(outgoingRemoved({ sessionId, deliveryId }));
    removeFailedUserMessage(sessionId, deliveryId);
  }

  async function decideControl(requestId: string, approved: boolean) {
    if (connectionId === null) {
      return;
    }
    await resolveControl({ connectionId, sessionId, requestId, approved }).unwrap();
    setNoticeDismissed(false);
  }

  return (
    <ChatPresentation value={{ names: agentNames.length > 0 ? agentNames : agentName === undefined ? [] : [agentName], quote, onQuote: setQuote, onJump: (id) => jumpRef.current(id) }}>
    <Box className="conversation-layout">
    <Box component="section" className="conversation">
      {items.length === 0 ? (
        <ConversationWelcome />
      ) : (
        <ConversationTimeline
          conversationKey={sessionId}
          turns={turns}
          listRef={timelineRef}
          wheelAreaRef={wheelAreaRef}
          following={following}
          onFollowingChange={setFollowing}
          renderTurn={(turn) => {
              const thinking = replyThinking(turn);
              const latest = turn.key === lastTurnKey;
              const settled = turnIsSettled(turn, {
                latest,
                running,
                awaitingControl,
              });
              const replies = turnReplies(turn, settled);
              const hasTools = turn.process.some((step) => step.tools.length > 0);
              const body = (
                <div className="assistant-turn">
                  {replies.map((reply) => (
                    <div className="assistant-message" key={reply.key}>
                    {firstUnread !== undefined && reply.key === firstUnread ? <div className="unread-divider" role="separator">以下是未读消息</div> : null}
                    <Box
                      component="article"
                      className={`message message-assistant${reply.key !== (turn.final ?? turn.active)?.key ? " message-progress" : ""}${quotedMessage === reply.key ? " is-quote-target" : ""}`}
                      data-message-id={reply.key}
                      aria-label={`${agentName ?? "konden"} 的回复`}
                    >
                        <AssistantAvatar name={agentName} />
                        <MessageMenu id={reply.key} author={agentName ?? "konden"} text={reply.text}>
                        <Stack className="assistant-reply" gap={6} tabIndex={0}>
                          {reply.clarification != null ? <ClarificationCard question={reply.text}
                            card={reply.clarification} sessionId={sessionId} connectionId={connectionId}
                            deleted={conversation.deleted} /> : reply.text.trim() === "" ? null : <MarkdownMessage
                            content={reply.text}
                            streaming={reply.streaming}
                          />}
                          {reply.files.length === 0 ? null : (
                            <Group gap={8}>
                              {reply.files.map((file) => (
                                <FileAttachmentTile
                                  key={file.attachment_id}
                                  name={file.name}
                                  size={file.size}
                                  href={attachmentUrl(sessionId, file.attachment_id)}
                                />
                              ))}
                            </Group>
                          )}
                        </Stack>
                        </MessageMenu>
                    </Box>
                    </div>
                  ))}
                  {turnNeedsThinkingHint(turn, { latest, running, settled }) ? (
                    <RunningHint label="思考中" agentName={agentName} />
                  ) : conversation.agent_name === null && turnNeedsSilentEnd(turn, settled) &&
                    !(latest && notice !== null) ? (
                    <SilentEndHint />
                  ) : null}
                  {!(replies.length > 0 && settled) && !hasTools && thinking === null ? null : <div className="turn-details" aria-label="消息操作与过程" key="details">
                  {!hasTools ? null : (
                    <ExecutionProcess
                      steps={turn.process}
                      onObserveSubtask={(commandId) => setOpenPage({ kind: "subtask", commandId })}
                    />
                  )}
                  {thinking === null ? null : (
                    <ThinkingBlock
                      streaming={thinking.thinkingPending && !settled}
                      text={thinking.thinking}
                    />
                  )}
                  {replies.length > 0 && settled && turn.final?.occurredAt != null ? (
                    <Text className="message-time" component="time" dateTime={turn.final.occurredAt} c="dimmed" fz={11}
                      title={`回复提交于 ${formatMessageTime(turn.final.occurredAt).full}`}>
                      {formatMessageTime(turn.final.occurredAt).short}
                    </Text>
                  ) : null}
                  </div>}
                </div>
              );
              const userMessageId = turn.user === null ? undefined : (turn.user.messageId ?? turn.user.key);
              const userDeliveryId = turn.user?.deliveryId ?? null;
              return (
              <Stack className={turn.key === highlightedKey ? "conversation-turn is-focused" : "conversation-turn"} gap={24} key={turn.key}>
                {firstUnread !== undefined && userMessageId === firstUnread ? <div className="unread-divider" role="separator">以下是未读消息</div> : null}
                {turn.user === null ? null : (
                  <Box component="article" className={`message message-user${quotedMessage === userMessageId ? " is-quote-target" : ""}`} data-message-id={userMessageId}>
                    <span className="agent-avatar human-avatar" aria-hidden="true">你</span>
                    <UserMessage
                      messageId={userMessageId}
                      images={turn.user.images}
                      files={turn.user.files}
                      sessionId={sessionId}
                      text={turn.user.text}
                      occurredAt={turn.user.occurredAt}
                      deliveryState={turn.user.deliveryState}
                      deliveryError={turn.user.deliveryError}
                      retryDisabled={connectionId === null}
                      onRetry={userDeliveryId === null ? undefined : () => retryOutgoing(userDeliveryId)}
                      onRestore={userDeliveryId === null ? undefined : () => restoreOutgoing(userDeliveryId)}
                      onDiscard={userDeliveryId === null ? undefined : () => discardOutgoing(userDeliveryId)}
                    />
                  </Box>
                )}
                {turn.communications.map((communication) => <PrivateMessageNotice key={communication.key}
                  communication={communication} agentName={conversation.agent_name ?? agentName ?? "konden"} />)}
                {body}
                {latest && notice !== null && !noticeDismissed ? (
                  <ControlNotice message={notice} onClose={() => setNoticeDismissed(true)} />
                ) : null}
                {turnNeedsSubtaskHint(
                  turn.key === lastTurnKey,
                  subtasksOpen,
                ) ? (
                  <Text c="dimmed" size="sm">有未结束的子任务协作</Text>
                ) : null}
                {turn.key === lastTurnKey
                  ? (conversation.subtask_terminals ?? []).map((terminal) => (
                    terminal.failure === null ? null : (
                      <Alert
                        key={terminal.command_id}
                        color="red"
                        icon={<IconAlertCircle size={16} />}
                        title="子任务执行失败"
                      >
                        <Text className="pre-wrap" size="sm">{terminal.failure}</Text>
                      </Alert>
                    )
                  ))
                  : null}
              </Stack>
              );
          }}
        />
      )}
      <Box className="composer-dock" ref={wheelAreaRef}>
        {quoteReturn !== null ? <Button className="jump-to-latest" variant="default" size="compact-sm" onClick={() => { timelineRef.current?.scrollTo({ top: quoteReturn }); setQuoteReturn(null); }}>返回刚才的位置</Button> : items.length === 0 || following ? null : (
          <Button
            className="jump-to-latest"
            leftSection={<IconArrowDown size={14} />}
            onClick={() => {
              setFollowing(true);
              timelineRef.current?.scrollToIndex({ index: "LAST", align: "end" });
            }}
            size="compact-sm"
            variant="default"
          >
            {newCount > 0 ? `${newCount} 条新消息` : "跳到最新"}
          </Button>
        )}
        <Box>
          <Box className="composer-column">
            <Stack className="task-dock" gap={6}>
              {conversation.external_tasks.filter((task) => task.requests.some((r) => r.status === "user")).map((task) => {
                const owner = task.session_id ?? sessionId;
                const child = subtasks.currentData?.find((item) => item.child_session_id === owner);
                return <ExternalApprovals key={`${owner}:${task.task}`} task={task} sessionId={owner} connectionId={connectionId}
                  disabled={conversation.deleted} onOpen={() => openExternal(task, owner, child?.command_id)} />;
              })}
              {(subtasks.currentData ?? []).filter((task) => task.status !== "closed" && task.status !== "failed").map((task) =>
                <Button key={task.command_id} className="task-entry-row" variant="subtle" color="gray" size="compact-sm"
                  onClick={() => setOpenPage({ kind: "subtask", commandId: task.command_id })}>
                  <span className="task-entry-status">{subtaskLabel(task.status, conversation.external_tasks.filter((external) => external.session_id === task.child_session_id))}</span>
                  <span className="task-entry-title">{task.task}</span><span>打开右侧 →</span>
                </Button>)}
              {conversation.external_tasks.filter((task) => task.session_id === undefined || task.session_id === sessionId).map((task) =>
                <Button key={task.task} className="task-entry-row" variant="subtle" color="gray" size="compact-sm" onClick={() => openExternal(task, sessionId)}>
                  <span className="task-entry-status">{externalTaskLabel(task)}</span><span className="task-entry-title">{externalTaskTitle(task)}</span><span>打开右侧 →</span>
                </Button>)}
            </Stack>
            {agentName === undefined || conversation.deleted ? null : <SessionAttention key={sessionId} sessionId={sessionId} connectionId={connectionId} />}
            <ControlConfirmation
              controls={conversation.session.control_approvals}
              disabled={conversation.deleted || connectionId === null}
              onDecide={decideControl}
            />
          </Box>
        </Box>
        <Stack className="composer-column" gap={8}>
        {conversation.waiting_until === null ? null : (
          <ScheduledWait dueAt={conversation.waiting_until} />
        )}
        {compactPhase !== "failed" ? null : (
          <Alert
            className="composer-error"
            color="red"
            icon={<IconAlertCircle size={16} />}
            py="xs"
          >
            <Text className="pre-wrap" ff="monospace" fz={11}>
              上下文整理失败。窗口仍超预算时会话无法继续推进。
            </Text>
          </Alert>
        )}
        {lastError == null ? null : (
          <ErrorNotice title="执行已停止" message={lastError}
            onOpen={(message) => setOpenPage({ kind: "error", title: "执行已停止", message })}>
            <Button
              disabled={conversation.deleted || connectionId === null}
              loading={retrying.isLoading}
              onClick={() => {
                if (connectionId === null) {
                  return;
                }
                void retryTurn({ connectionId, sessionId }).unwrap();
              }}
              size="compact-xs"
              variant="white"
            >
              再试
            </Button>
          </ErrorNotice>
        )}
        {retrying.isError || stopping.isError ? (
          <ErrorNotice title="操作失败" onOpen={(message) => setOpenPage({ kind: "error", title: "操作失败", message })} message={stopping.isError
              ? requestErrorMessage(stopping.error, "停止失败，请确认后端连接后重试。")
              : requestErrorMessage(retrying.error, "再试失败，请确认后端连接后重试。")} />
        ) : null}
        {conversation.deleted ? <Text size="sm" c="dimmed" ta="center" py="md">Bot 已删除，此处仅保留聊天记录。</Text> : <Composer
          sessionId={sessionId}
          workspaceId={conversation.workspace_id}
          connectionId={connectionId}
          disabled={connectionId === null}
          running={running}
          canStop={running || subtasksOpen}
          stopBusy={stopping.isLoading}
          inputTokens={conversation.context_input_tokens}
          restoredDraft={restoredDraft}
          onRestoredDraftConsumed={() => setRestoredDraft(null)}
          onSend={send}
          onStop={() => {
            if (connectionId === null) {
              return;
            }
            void cancelTurn({
              connectionId,
              sessionId,
            });
          }}
        />}
        </Stack>
      </Box>
    </Box>
    {openPage === null ? null : (
      <ContentPage title={openPage.kind === "subtask" ? "子任务" : openPage.kind === "external" ? "外部任务" : `${openPage.title} · 错误详情`}
        onClose={() => setOpenPage(null)}>
        {openPage.kind === "subtask" ? <SubtaskPanel key={openPage.commandId}
            parentSessionId={sessionId} commandId={openPage.commandId}
            onOpenExternal={(task, owner) => openExternal(task, owner, openPage.commandId)} />
          : openPage.kind === "external" ? externalTask === undefined ? <Alert m="md">正在读取外部任务…</Alert>
            : <ExternalTaskPage key={`${openPage.ownerSessionId}:${openPage.taskId}`} task={externalTask}
              sessionId={openPage.ownerSessionId} connectionId={connectionId} disabled={conversation.deleted || (subtasks.currentData ?? [])
                .some((child) => child.child_session_id === openPage.ownerSessionId && (child.status === "closed" || child.status === "failed"))}
              onBack={openPage.returnSubtaskCommandId === undefined ? undefined : () => setOpenPage({ kind: "subtask", commandId: openPage.returnSubtaskCommandId! })} />
          : <ErrorDetails message={openPage.message} />}
      </ContentPage>
    )}
    </Box>
    </ChatPresentation>
  );
}

function AssistantAvatar({ name }: { name?: string }) {
  const { sessionId } = useParams();
  return name === undefined
    ? <img className="assistant-mark" src={kondenMark} alt="konden" width={28} height={28} />
    : <BotAvatar name={name} sessionId={sessionId} />;
}

function RunningHint({ label, agentName }: { label: string; agentName?: string }) {
  return (
    <Box component="article" className="message message-assistant">
      <Group align="center" gap="sm" wrap="nowrap">
        <AssistantAvatar name={agentName} />
        <Group gap={8} wrap="nowrap">
          <Loader color="ember" size={12} />
          <Text c="dimmed" size="sm">
            {label}
          </Text>
        </Group>
      </Group>
    </Box>
  );
}

function SilentEndHint() {
  return (
    <Box component="article" className="message message-assistant">
      <Group align="center" gap="sm" wrap="nowrap">
        <ThemeIcon radius="xl" size={28} variant="subtle">
          <IconSparkles size={15} />
        </ThemeIcon>
        <Text c="dimmed" size="sm">
          这一轮没有文字回复
        </Text>
      </Group>
    </Box>
  );
}

function ControlNotice({ message, onClose }: { message: string; onClose: () => void }) {
  return (
    <Alert
      className="control-notice"
      color="ember"
      icon={<IconCheck size={16} />}
      title="操作结果"
      withCloseButton
      closeButtonLabel="关闭操作结果"
      onClose={onClose}
      variant="light"
    >
      <Text className="pre-wrap" size="sm">
        {message}
      </Text>
    </Alert>
  );
}

function replyThinking(turn: TimelineTurn) {
  const thinking = [...turn.process, turn.active, turn.final]
    .flatMap((step) => step?.thinking?.trim() ? [step.thinking] : [])
    .join("\n\n");
  if (thinking === "") {
    return null;
  }
  return { thinking, thinkingPending: turn.active?.thinkingPending === true };
}

function requestErrorMessage(error: unknown, fallback: string) {
  if (typeof error !== "object" || error === null || !("data" in error)) {
    return fallback;
  }
  const data = error.data;
  if (typeof data !== "object" || data === null || !("detail" in data)) {
    return fallback;
  }
  return typeof data.detail === "string" ? data.detail : fallback;
}
