import { ActionIcon, Alert, Button, Drawer, Group, Tabs, Text } from "@mantine/core";
import { useDidUpdate, useMediaQuery } from "@mantine/hooks";
import { IconArrowLeft, IconFolder, IconLayoutSidebarRightCollapse, IconLayoutSidebarRightExpand, IconUsersGroup } from "@tabler/icons-react";
import { lazy, Suspense, useRef, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { useGetAgentsQuery, useGetConversationQuery, useGetGroupsQuery, useGetWorkspacesQuery, useUnlinkProjectMutation } from "../../api/kondenApi";
import { useAppSelector } from "../../app/hooks";
import { AgentStatus } from "../sessions/AgentStatus";
import { LinkProjectModal } from "../sessions/LinkProjectModal";
import { EditableAgentName } from "../sessions/EditableAgentName";

import { Conversation, type ConversationHandle } from "./Conversation";
import { RoutineList } from "./RoutineList";
import { BotAvatar } from "./ChatPresentation";
import { BotAvatarPicker } from "./BotAvatarPicker";
import { BackgroundCommands } from "./BackgroundCommands";
import { BotDetailsPanel } from "./BotDetailsPanel";
import { SubtaskList } from "./SubtaskList";
import { PersonalMemoryPanel } from "./PersonalMemoryPanel";
import { ProactivePanel } from "./ProactivePanel";
import { EventSubscriptionsPanel } from "./EventSubscriptionsPanel";

const ExecutionTrace = lazy(async () => ({ default: (await import("../trace/ExecutionTrace")).ExecutionTrace }));

export function SessionConversation() {
  const { sessionId } = useParams();
  const location = useLocation();
  const fromGroup = (location.state as { fromGroup?: { id: string; name: string } } | null)?.fromGroup;
  const [search, setSearch] = useSearchParams();
  const { data: agents = [] } = useGetAgentsQuery();
  const { currentData: history } = useGetConversationQuery(sessionId ?? "", { skip: sessionId === undefined });
  const { data: workspaces = [] } = useGetWorkspacesQuery();
  const { data: groups = [] } = useGetGroupsQuery();
  const connectionId = useAppSelector((state) => state.runtime.connectionId);
  const narrow = useMediaQuery("(max-width: 73.75em)", false, { getInitialValueInEffect: false });
  const [detailsOpened, setDetailsOpened] = useState(!narrow);
  const [detailsTab, setDetailsTab] = useState<string | null>("details");
  useDidUpdate(() => setDetailsOpened(!narrow), [narrow]);
  useDidUpdate(() => setDetailsTab("details"), [sessionId]);
  const agent = agents.find((item) => item.session_id === sessionId);
  const traceOpen = agent !== undefined && search.get("view") === "trace";
  const selectView = (showTrace: boolean) => {
    if (traceOpen === showTrace) return;
    const next = new URLSearchParams(search);
    if (showTrace) next.set("view", "trace");
    else next.delete("view");
    setSearch(next, { state: location.state });
  };
  const name = agent?.name ?? history?.agent_name ?? "Agent";
  const [linking, setLinking] = useState(false);
  const [unlinkProject, unlinking] = useUnlinkProjectMutation();
  const [unlinkError, setUnlinkError] = useState<string | null>(null);
  const conversationRef = useRef<ConversationHandle>(null);
  const agentGroups = groups.filter((group) => group.members.includes(agent?.name ?? ""));
  const details = agent === undefined ? null : (
    <Tabs key={agent.session_id} value={detailsTab} onChange={setDetailsTab} keepMounted
      classNames={{ root: "bot-details-tabs", list: "bot-details-tab-list", panel: "bot-details-tab-panel" }}>
      <div className="agent-details-profile">
        <BotAvatarPicker key={`avatar-${agent.session_id}`} name={agent.name} sessionId={agent.session_id} connectionId={connectionId} />
        <EditableAgentName key={agent.session_id} agent={agent} connectionId={connectionId} size="md" />
        <AgentStatus agent={agent} />
      </div>
      <Tabs.List aria-label="Bot 资料分页">
        <Tabs.Tab value="details">详情</Tabs.Tab>
        <Tabs.Tab value="proactive">职责与议程</Tabs.Tab>
        <Tabs.Tab value="memory">个人记忆</Tabs.Tab>
        <Tabs.Tab value="routines">例行任务</Tabs.Tab>
        <Tabs.Tab value="events">事件订阅</Tabs.Tab>
      </Tabs.List>
      <Tabs.Panel value="details">
      <div className="bot-details-sections">
      <div className="agent-details-section">
        <Text className="agent-details-label" size="xs" c="dimmed">代码项目</Text>
        {agent.projects.map((project) => <div key={project.workspace_id}>
          <Group gap={6} wrap="nowrap" justify="space-between">
            <div className="agent-details-project"><IconFolder size={16} /><span>{project.name}</span></div>
            <Button size="compact-xs" variant="subtle" color="gray" aria-label={`解除 ${project.name}`}
              disabled={connectionId === null || unlinking.isLoading}
              onClick={() => {
                if (connectionId === null) return;
                setUnlinkError(null);
                unlinkProject({ connectionId, sessionId: agent.session_id, name: project.name }).unwrap()
                  .catch((cause) => setUnlinkError(typeof cause === "string" ? cause : "解除项目失败"));
              }}>解除</Button>
          </Group>
          <Text className="agent-details-path" size="xs" c="dimmed">{project.directory}</Text>
        </div>)}
        {unlinkError === null ? null : <Alert color="orange" p="xs">{unlinkError}</Alert>}
        <Button size="compact-xs" variant="light" disabled={connectionId === null} onClick={() => setLinking(true)}>关联项目</Button>
        <LinkProjectModal opened={linking} agent={agent} workspaces={workspaces} connectionId={connectionId}
          onClose={() => setLinking(false)} />
      </div>
      {agentGroups.length === 0 ? null : <div className="agent-details-section">
        <Text className="agent-details-label" size="xs" c="dimmed">参与的群聊</Text>
        {agentGroups.map((group) => <Link className="agent-details-project" key={group.group_id} to={`/groups/${encodeURIComponent(group.group_id)}`}>
          <IconUsersGroup size={16} /><span>{group.name}</span>
        </Link>)}
      </div>}
        <BackgroundCommands key={`commands-${agent.session_id}`} sessionId={agent.session_id} connectionId={connectionId} />
        <SubtaskList sessionId={agent.session_id}
          onObserve={(commandId) => {
            conversationRef.current?.observeSubtask(commandId);
            if (narrow) setDetailsOpened(false);
          }} />
      </div>
      </Tabs.Panel>
      <Tabs.Panel value="proactive">
        <div className="agent-details-section">
          <ProactivePanel sessionId={agent.session_id} active={detailsOpened && detailsTab === "proactive"} />
        </div>
      </Tabs.Panel>
      <Tabs.Panel value="memory">
        <div className="agent-details-section">
          <PersonalMemoryPanel sessionId={agent.session_id} active={detailsOpened && detailsTab === "memory"} />
        </div>
      </Tabs.Panel>
      <Tabs.Panel value="routines">
      <RoutineList key={agent.session_id} sessionId={agent.session_id} connectionId={connectionId}
        onOpenTimeline={narrow ? () => setDetailsOpened(false) : undefined} />
      </Tabs.Panel>
      <Tabs.Panel value="events">
        <div className="agent-details-section">
          <EventSubscriptionsPanel key={agent.session_id} sessionId={agent.session_id} connectionId={connectionId}
            active={detailsOpened && detailsTab === "events"} />
        </div>
      </Tabs.Panel>
    </Tabs>
  );
  return (
    <div className="session-page">
      <div className="session-main">
      <header className={`page-header session-header ${traceOpen ? "session-header-trace" : "session-header-overlay"}`}>
        {fromGroup === undefined ? null : <ActionIcon component={Link} to={`/groups/${encodeURIComponent(fromGroup.id)}`} aria-label={`返回 ${fromGroup.name}`} title={`返回 ${fromGroup.name}`} variant="subtle" color="gray"><IconArrowLeft size={18} /></ActionIcon>}
        <Group gap={10} wrap="nowrap" className="session-header-identity">
          <BotAvatar name={name} sessionId={sessionId} />
          <div className="session-header-name">{agent === undefined ? <Text fw={600} size="sm">{name}</Text>
            : <EditableAgentName key={agent.session_id} agent={agent} connectionId={connectionId} size="sm" />}
            <div className="session-header-subtitle">{agent === undefined ? null : <AgentStatus agent={agent} />}</div></div>
        </Group>
        {agent === undefined ? null : <nav className="session-view-nav" aria-label="Bot 会话视图">
          <button type="button" aria-pressed={!traceOpen} onClick={() => selectView(false)}>对话</button>
          <button type="button" aria-pressed={traceOpen} onClick={() => selectView(true)}>执行轨迹</button>
        </nav>}
        {traceOpen || agent === undefined || agent.projects.length === 0 ? null : <span className="session-project-link">
          <IconFolder size={15} /><span>{agent.projects.map((project) => project.name).join("、")}</span></span>}
        {traceOpen ? null : <ActionIcon className="agent-details-toggle" aria-label={detailsOpened ? "收起 Bot 资料" : "显示 Bot 资料"} aria-expanded={detailsOpened} variant="subtle" color="gray" onClick={() => setDetailsOpened((opened) => !opened)}>{detailsOpened ? <IconLayoutSidebarRightCollapse size={18} /> : <IconLayoutSidebarRightExpand size={18} />}</ActionIcon>}
      </header>
      <div className="session-page-body" hidden={traceOpen}><Conversation ref={conversationRef} key={sessionId} agentName={agent?.name ?? history?.agent_name ?? undefined} agentNames={agents.map((item) => item.name)} /></div>
      {traceOpen && <Suspense fallback={<Text role="status" p="md" size="sm">读取执行轨迹…</Text>}>
        <ExecutionTrace key={agent.session_id} sessionId={agent.session_id} />
      </Suspense>}
      </div>
      {agent === undefined || traceOpen ? null : narrow ? (
        <Drawer opened={detailsOpened} onClose={() => setDetailsOpened(false)}
          title="Agent 资料" position="right" size="min(292px, 85vw)"
          classNames={{ header: "details-heading", body: "details-body" }}
          closeButtonProps={{ "aria-label": "关闭 Agent 资料" }}>
          {details}
        </Drawer>
      ) : !detailsOpened ? null : (
        <BotDetailsPanel onClose={() => setDetailsOpened(false)}>{details}</BotDetailsPanel>
      )}
    </div>
  );
}
