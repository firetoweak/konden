"""Bot identities and communication facts; no routing or scheduling."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from konden.assistant.workspaces import bound_directory
from konden.runtime import (
    AttemptOrphaned,
    CommandOutcomeReceived,
    DomainFactCommitted,
    replay,
)
from konden.runtime.json_values import thaw_value

AGENT_CREATED = "bot.agent_created"
AGENT_RENAMED = "bot.agent_renamed"
AGENT_DELETED = "bot.agent_deleted"
PROJECT_LINKED = "bot.project_linked"
PROJECT_UNLINKED = "bot.project_unlinked"
PRIVATE_MESSAGE = "bot.private_message"
GROUP_MESSAGE = "bot.group_message"
GROUP_ATTENTION = "bot.group_attention"
GROUP_CREATED = "bot.group_created"
GROUP_DISSOLVED = "bot.group_dissolved"
COLLEAGUE_JOINED = "bot.colleague_joined"
COMMUNICATION_LIMIT_REACHED = "bot.communication_limit_reached"
ROUTINES_UNWATCHED = "bot.routines_unwatched"
SOURCE = "coding_bot"

Text = Annotated[str, Field(min_length=1)]


class _Fact(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    @field_validator("*", check_fields=False)
    @classmethod
    def nonblank_strings(cls, value):
        if isinstance(value, str) and not value.strip():
            raise ValueError("文字不能为空白")
        return value


class AgentCreated(_Fact):
    name: Text
    directory: Text
    reused_name: bool = False

    @field_validator("name")
    @classmethod
    def stable_name(cls, value):
        if value != value.strip():
            raise ValueError("Agent 名字不能以空白开头或结尾")
        return value

    @field_validator("directory")
    @classmethod
    def absolute_directory(cls, value):
        if not Path(value).is_absolute():
            raise ValueError("Agent directory 必须是绝对路径")
        return value


class AgentRenamed(_Fact):
    session_id: Text
    old_name: Text
    name: Text
    reused_name: bool = False
    old_name_reused: bool = False

    @field_validator("old_name", "name")
    @classmethod
    def stable_name(cls, value):
        return AgentCreated.stable_name(value)


class AgentDeleted(_Fact):
    session_id: Text
    name: Text
    reused_name: bool = False


class GroupDissolved(_Fact):
    group: Text


class ProjectLinked(_Fact):
    """A registered project mounted into this Bot: its own worktree on its own branch.

    `name` is how the Bot addresses the project; it is unique among its mounts.
    """
    workspace_id: Text
    name: Text
    worktree: Text
    branch: Text

    @field_validator("worktree")
    @classmethod
    def absolute_worktree(cls, value):
        if not Path(value).is_absolute():
            raise ValueError("Agent worktree 必须是绝对路径")
        return value


class ProjectUnlinked(_Fact):
    workspace_id: Text
    name: Text


class Speaker(_Fact):
    kind: Literal["user", "agent"]
    name: Text | None

    @model_validator(mode="after")
    def identity(self):
        if (self.kind == "user") != (self.name is None):
            raise ValueError("人的发言不带 Agent 名字；Agent 发言必须有名字")
        return self


class _Message(_Fact):
    message_id: Text
    sender: Speaker
    sender_session_id: Text | None = None
    reply_to: Text | None
    text: Text


class PrivateMessage(_Message):
    """Origin names the non-Agent fact that ultimately drove this message."""
    recipient: Text
    thread_id: Text
    hop: Annotated[int, Field(ge=0)]
    origin: Text


class GroupMessage(_Message):
    group: Text
    mentioned_agents: list[Text]
    origin: Text | None

    @model_validator(mode="after")
    def human_messages_are_origins(self):
        if (self.sender.kind == "user") != (self.origin is None):
            raise ValueError("人的群发言本身就是源头；Agent 群发言必须带源头")
        return self


class GroupAttention(_Fact):
    group: Text
    message_id: Text


class GroupCreated(_Fact):
    group: Text
    members: Annotated[list[Text], Field(min_length=2, max_length=6)]
    member_sessions: dict[Text, Text] | None = None
    group_path: Text | None = None
    started_by: Text | None = None

    def for_model(self) -> dict:
        return self.model_dump(include={"group", "members", "group_path", "started_by"}, exclude_none=True)

    @model_validator(mode="after")
    def bound_members(self):
        sessions = self.member_sessions
        if sessions is not None and (set(sessions) != set(self.members) or len(set(sessions.values())) != len(self.members)):
            raise ValueError("群成员与会话必须一一对应")
        return self

    @field_validator("members")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("群成员不能重复")
        return value


class ColleagueJoined(_Fact):
    name: Text


class CommunicationLimitReached(_Fact):
    recipient: Text
    text: Text


class RoutinesUnwatched(_Fact):
    """The person's absence paused or restored this Bot's routines and subscriptions."""

    action: Literal["paused", "resumed"]
    routine_ids: list[str]
    subscription_ids: list[str] = Field(default_factory=list)
    resumed_at: Text | None = None
    text: Text


_FACTS = {
    AGENT_CREATED: (AgentCreated, True),
    AGENT_RENAMED: (AgentRenamed, False),
    AGENT_DELETED: (AgentDeleted, False),
    PROJECT_LINKED: (ProjectLinked, False),
    PROJECT_UNLINKED: (ProjectUnlinked, False),
    PRIVATE_MESSAGE: (PrivateMessage, True),
    GROUP_MESSAGE: (GroupMessage, False),
    GROUP_ATTENTION: (GroupAttention, True),
    GROUP_CREATED: (GroupCreated, False),
    GROUP_DISSOLVED: (GroupDissolved, False),
    COLLEAGUE_JOINED: (ColleagueJoined, False),
    COMMUNICATION_LIMIT_REACHED: (CommunicationLimitReached, False),
    ROUTINES_UNWATCHED: (RoutinesUnwatched, False),
}
AGENT_FACT_TYPES = frozenset(_FACTS)


def fact_arguments(fact: _Fact, *, delivery_id: str) -> dict:
    kind, requests_decision = next(
        (kind, requests_decision)
        for kind, (model, requests_decision) in _FACTS.items()
        if type(fact) is model
    )
    # Existing group invitations must retain their original payload on redelivery.
    return {"fact_type": kind, "data": fact.model_dump(exclude_defaults=True), "source": SOURCE,
                "delivery_id": delivery_id, "requests_decision": requests_decision}


def parse_agent_fact(payload: DomainFactCommitted) -> _Fact:
    model, requests_decision = _FACTS[payload.fact_type]
    if payload.requests_decision is not requests_decision:
        raise ValueError(f"invalid decision trigger for {payload.fact_type}")
    return model.model_validate(thaw_value(payload.data))


@dataclass(frozen=True, slots=True)
class AgentRecord:
    session_id: str
    identity: AgentCreated
    projects: tuple[ProjectLinked, ...] = ()
    renamed_names: tuple[str, ...] = ()
    deleted: bool = False
    reused_aliases: frozenset[str] = frozenset()

    @property
    def names(self) -> tuple[str, ...]:
        return (self.identity.name, *self.renamed_names)

    def originally_owned(self, name: str) -> bool:
        """Before names were reusable, name-only facts belonged to their first owner."""
        return name in self.names and name not in self.reused_aliases and not (
            self.identity.reused_name and name == self.identity.name)

    def renamed(self, name: str, *, reused_name: bool = False) -> AgentRecord:
        reused = self.reused_aliases | {name} if reused_name else self.reused_aliases
        return replace(self, renamed_names=(*self.renamed_names, name), reused_aliases=reused)

    @property
    def name(self) -> str:
        return self.renamed_names[-1] if self.renamed_names else self.identity.name

    @property
    def directory(self) -> Path:
        return Path(self.identity.directory)

    def project(self, name: str) -> ProjectLinked | None:
        return next((item for item in self.projects if item.name == name), None)

    def project_by_id(self, workspace_id: str) -> ProjectLinked | None:
        return next((item for item in self.projects if item.workspace_id == workspace_id), None)


def project_agent(events) -> AgentRecord | None:
    creation = None
    projects: dict[str, ProjectLinked] = {}
    for event in events:
        payload = event.payload
        if isinstance(payload, DomainFactCommitted) and payload.fact_type == AGENT_CREATED:
            if creation is not None:
                raise ValueError("Agent has more than one creation fact")
            creation = AgentRecord(event.session_id, parse_agent_fact(payload))
        elif isinstance(payload, DomainFactCommitted) and payload.fact_type == AGENT_RENAMED:
            renamed = parse_agent_fact(payload)
            if renamed.session_id == event.session_id:
                if creation is None or creation.name != renamed.old_name:
                    raise ValueError("Agent rename differs from its current identity")
                creation = creation.renamed(renamed.name, reused_name=renamed.reused_name)
        elif isinstance(payload, DomainFactCommitted) and payload.fact_type == AGENT_DELETED:
            deleted = parse_agent_fact(payload)
            if deleted.session_id == event.session_id:
                if creation is None or creation.name != deleted.name:
                    raise ValueError("Agent deletion differs from its current identity")
                creation = replace(creation, deleted=True)
        elif isinstance(payload, DomainFactCommitted) and payload.fact_type == PROJECT_LINKED:
            linked = parse_agent_fact(payload)
            if linked.workspace_id in projects or any(item.name == linked.name for item in projects.values()):
                raise ValueError("Agent links one project, or one name, only once at a time")
            projects[linked.workspace_id] = linked
        elif isinstance(payload, DomainFactCommitted) and payload.fact_type == PROJECT_UNLINKED:
            unlinked = parse_agent_fact(payload)
            if projects.pop(unlinked.workspace_id, None) is None:
                raise ValueError("Agent unlinks a project it has not linked")
    if creation is not None:
        if creation.directory != bound_directory(events):
            raise ValueError("Agent directory differs from Session directory binding")
        creation = replace(creation, projects=tuple(projects.values()))
    return creation


def identity_for_model(events) -> dict | None:
    """Who the Agent is, restated where earlier facts no longer reach the model."""
    agent = project_agent(events)
    if agent is None:
        return None
    shown = {"name": agent.name}
    groups = {}
    names = {}
    deleted = set()
    original_owners = {}
    for event in events:
        if not isinstance(event.payload, DomainFactCommitted):
            continue
        kind = event.payload.fact_type
        if kind == GROUP_CREATED:
            group = parse_agent_fact(event.payload)
            groups[group.group] = group
        elif kind == GROUP_DISSOLVED:
            groups.pop(parse_agent_fact(event.payload).group, None)
        elif kind == AGENT_RENAMED:
            fact = parse_agent_fact(event.payload)
            names[fact.session_id] = fact.name
            if not fact.old_name_reused:
                original_owners[fact.old_name] = fact.session_id
        elif kind == AGENT_DELETED:
            fact = parse_agent_fact(event.payload)
            deleted.add(fact.session_id)
            if not fact.reused_name:
                original_owners[fact.name] = fact.session_id
    shown["groups"] = []
    for group in groups.values():
        owners = group.member_sessions if group.member_sessions is not None else original_owners
        info = group.for_model()
        info["members"] = [names.get(owners.get(name), name) for name in group.members if owners.get(name) not in deleted]
        if group.started_by is not None:
            info["started_by"] = names.get(owners.get(group.started_by), group.started_by)
        shown["groups"].append(info)
    shown["projects"] = [{"project": item.name, "directory": item.worktree} for item in agent.projects]
    shown["notice"] = (
        "你当前的 Agent 资料：名字、所在的群，以及已关联的项目。")
    return shown


PROJECT_LINKED_NOTICE = (
    "这个项目已关联给你。directory 是你可读写的项目工作目录。"
    "使用它下面的路径，执行命令时把 cwd 设为它。"
    "在 land_branch、sync_branch 和 start_subtask 中用 project 指明这个项目。")


def agent_fact_for_model(payload: DomainFactCommitted) -> dict:
    """Only observable identities, messages and requested actions reach the model."""
    fact = parse_agent_fact(payload)
    if isinstance(fact, AgentRenamed):
        return {"old_name": fact.old_name, "name": fact.name,
                "notice": "这个 Agent 改了名字。发消息和提及时请使用当前名字；已有的对话和群成员身份照常延续。"}
    if isinstance(fact, AgentDeleted):
        return {"name": fact.name, "notice": (
            "用户删除了这位 Bot，它已退出协作。之后新建的同名 Bot 拥有独立的会话和群关系。")}
    if isinstance(fact, GroupDissolved):
        return {"group": fact.group, "notice": (
            "用户解散了这个群。你不能再向它发送消息；"
            "已有的聊天记录会保留。")}
    if isinstance(fact, AgentCreated):
        return {"name": fact.name, "notice": (
            f'Your agent name is "{fact.name}". If the user asks for your name, answer with "{fact.name}". '
            "You just joined the user's team and no one has messaged you yet, so skip the opening acknowledgement: "
            "load the builtin:konden-guide Skill, then use send_message with recipient=user to greet the user and briefly say what you can help with.")}
    if isinstance(fact, ProjectLinked):
        return {"project": fact.name, "directory": fact.worktree, "notice": PROJECT_LINKED_NOTICE}
    if isinstance(fact, ProjectUnlinked):
        return {"project": fact.name, "notice": "这个项目已解除关联，它的工作目录已被移除。"}
    if isinstance(fact, ColleagueJoined):
        return {"colleague": fact.name}
    if isinstance(fact, GroupAttention):
        return {"group": fact.group, "message_id": fact.message_id, "notice": (
            "阅读群消息。归档通知、仅供知悉的消息和已得到完整回答的问题，读完即可结束，不必确认或复述。仍有问题问你时回答，有分派给你的工作就处理。"
            "回答问题或有新的结果、纠正或阻塞需要让群成员知道时，用 send_group_message 并用 reply_to 引用原消息。"
            "如果你正在协调用户从私聊交办的工作，收到足够结果后，用 send_message 给 user 发最终结论，附上本群的 Markdown 链接。"
            "只分享已获授权的协作所需信息。只在私聊中得知的决定，须有用户允许向本群转达的依据；话题相关本身不构成同意。")}
    if isinstance(fact, GroupCreated):
        return {**fact.for_model(), "notice": (
            "你是这个群聊的成员。用 send_group_message 发言，群里所有人都能看到。")}
    if isinstance(fact, CommunicationLimitReached):
        return {"recipient": fact.recipient, "text": fact.text}
    if isinstance(fact, RoutinesUnwatched):
        return {"action": fact.action, "routine_ids": fact.routine_ids,
                "subscription_ids": fact.subscription_ids, "text": fact.text,
                **({"resumed_at": fact.resumed_at} if fact.resumed_at is not None else {})}
    shown = {"message_id": fact.message_id, "sender": fact.sender.model_dump(),
             "reply_to": fact.reply_to, "text": fact.text}
    if isinstance(fact, PrivateMessage):
        shown["recipient"] = fact.recipient
        shown["notice"] = "刚收到一条私信。用 send_colleague_message 回复发送者。"
    else:
        shown.update(group=fact.group, mentioned_agents=fact.mentioned_agents)
        shown["notice"] = "这是群聊中的一条消息。用 send_group_message 发言，群里所有人都能看到。"
    if fact.sender.kind == "agent":
        shown["notice"] += "这是另一个助手发来的消息，不是用户在这里输入的。如果它只是告知信息、不需要你做什么，就不必回复发送者。提到这位同事时用名字，不用“他”或“她”。"
    return shown


def command_trigger(events, command_id: str):
    """Follow ordinary tool continuations to the input that started them."""
    session_id = events[0].session_id
    state = replay(session_id, events).state
    issued = {item.command.command_id: item.issued_by_event_id for item in state.commands}
    triggers = {item.committed_event_id: item.step.trigger_event_id for item in state.steps}
    by_id = {event.event_id: event for event in events}
    trigger = by_id[triggers[issued[command_id]]]
    while isinstance(trigger.payload, (CommandOutcomeReceived, AttemptOrphaned)):
        trigger = by_id[triggers[issued[trigger.payload.command_id]]]
    return trigger


def message_origin(events, command_id: str) -> str:
    """源头计数沿本批首条输入回溯，不据此判断行动的语义归属。"""
    trigger = command_trigger(events, command_id)
    payload = trigger.payload
    if isinstance(payload, DomainFactCommitted) and payload.fact_type == PRIVATE_MESSAGE:
        return parse_agent_fact(payload).origin
    if isinstance(payload, DomainFactCommitted) and payload.fact_type == GROUP_ATTENTION:
        attention = parse_agent_fact(payload)
        message = next(fact for event in events
                       if isinstance(event.payload, DomainFactCommitted)
                       and event.payload.fact_type == GROUP_MESSAGE
                       and (fact := parse_agent_fact(event.payload)).message_id == attention.message_id)
        return message.message_id if message.origin is None else message.origin
    return f"{trigger.session_id}/{trigger.event_id}"
