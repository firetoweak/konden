# 交接：Bot 自主性与事件驱动整体原型

更新时间：2026-12-02 17:55（UTC+8）。工作目录：`C:\Users\19403\.cursor\worktrees\konden\csji`，当前分支 `poc/bot-proactivity`（已推送）。

## 一、已经定下的方向（先读这些，不要重新讨论）

| 依据 | 内容 |
|---|---|
| 已合入 #335、#336 | `docs/产品定位.md`：方向是个人 Agent。Bot 从人的使用中认识自己的职责，不预设领域；一个 Bot 管全部或按工作、生活分开，都由用户决定。人决定 Bot 能接触什么、设边界、作最终取舍 |
| 已合入 #338 | `docs/架构/多智能体/方向.md`：自主循环目标形态图、Bot 的主动性（职责认知、议程、常设授权、打扰额度、记在哪里、一轮多长）、外部事件入口、子任务取代 SubAgent |
| 目标形态图 | `docs/架构/多智能体/images/自主循环目标形态.png`（附 SVG 图源）。本地草稿：`.tools/drafts/autonomy-loop.svg`，另有 `final-form.svg`（行为结构）、`architecture.svg`（旧版，可删） |
| 简报 issue #337 | 子任务：同一 Bot 从主线分叉，自行交回结果，开发线各自分支与工作树，整体替换 SubAgent，`formal/07-ChildReturn` 改造保留 |
| 简报 issue #339 | 外部事件入口：适配器 → 规范化 → 路由 → 投递；评论里补充了七条路由规则。**待办**：正文里的图链接指向已合并的 `external-event-ingress` 分支，要改成 `main` |

核心原则（实现时对照）：

1. **事件驱动，没有终点。** 触发是事件，命令的结果和后续也是事件，都先写进某个 Session 的 Journal 再叫醒循环。命令不是循环的终点。
2. **两个环。** 一轮之内，工具结果直接要求下一次判断；一轮结束是调用 `rest`，休息后只有新事件才叫醒。
3. **一轮要短。** 处理触发、顺手做完到期小事、记下来、安排后续、休息。耗时的工作交给子任务、后台命令、外部 Agent。不设步数上限。
4. **记在哪里，每类一个所有者。** 进度进工作计划（Journal），你明确的长期要求进记忆，职责认知和议程进产品存储（原型里是文件），查不回来的结论进记事本（个人目录 `proactive/notes/`），已告知从 Journal 已发消息推出，不另存。议程每项必须配一个唤醒或订阅。
5. **外部变化靠事件投递，不靠例行任务轮询。** 例行任务只做按时间发生的事。
6. **代码执行交给外部 Agent（#332，已合入）。** 不做轻量子 Agent。
7. **团队通信做成内置 Toolset 按需加载，不做 MCP。** 常驻只留 `send_message`（发给用户）、`rest`、`ask_user`；收到同事或群消息、或是活跃群成员时自动出现。

## 二、整体原型的范围（用户已确认）

在 `poc/bot-proactivity` 上一次拼出整体，跑通后再分块重写成正式实现。不合入 `main`。

| 块 | 状态 | 说明 |
|---|---|---|
| 主动性 prompt | 完成 | `konden/assistant/context/prompt.py` 的 `_BOT_PROACTIVITY`：`role.md`、`agenda.md`、`notes/`，记在哪里，一轮要短，订阅事件不轮询，主动消息会被额度和安静时段拦下；通用“主动性”一节改为分级；“开启另一条工作线需要授权”限于职责范围之外；“分出子任务”一节替换旧的委派说明 |
| 子任务 | 完成，未实跑 | 见第三节 |
| 事件入口 | 代码完成，单测通过，未实跑 | 见第四节 |
| 发件箱 | 未开始 | 见第五节 |
| 团队协作 Toolset | 未开始 | 见第五节 |
| 整体试跑 | 未开始 | 见第六节 |

## 三、子任务（提交 `8a5e0031`）

在 SubAgent 骨架上改，工具名沿用（`delegate`、`instruct_subagent`、`list_subagents`、`reclaim`），新增子任务专用的 `finish_subtask`。

- `konden/assistant/subagent/subagent.py`
  - `fork_background(events)`：主线开子任务时，把最近的用户消息、Bot 发出的消息、同事和群消息拼成文本（截到 12k 字），写进任务事实 `data.background`。**原型做法是复制，正式实现要改成只读引用主线 Journal**。
  - `CHILD_BUILTIN_TOOL_NAMES` 加入外部执行四个工具、`schedule_once`、`cancel_schedule`、三个事件订阅工具和 `finish_subtask`。
  - `FINISH_SCHEMA` 和 `_finish_command`：通过 transport 调用 Host 的 `finish_child`，`decision_on_outcome=False`。
  - `reply_arguments(..., finished=)`：回复事实带上是否已结束。
  - 子任务的系统提示改用 `SUBTASK_PROMPT`（以 `SUBAGENT_PROMPT` 的别名导入）。
- `konden/assistant/context/prompt.py`：新增 `SUBTASK_PROMPT`，删除了旧的 `_subagent_prompt`。
- `konden/assistant/context/projection.py`：任务事实展示 `recent_conversation`；回复事实按 `finished` 显示“已结束，不需要回收”或“进展或问题”。
- `konden/assistant/host/supervisor.py`：`_finish_child` 先把结果作为回复投递给主线，再起后台任务轮询 `activity(session) != "running"`（最多 5 分钟），然后调用现有的 `_reclaim_child`。
- `konden/assistant/assembly.py`：`external_capable = session_transport and (agent or task)`，子任务也挂上外部执行工具和事件工具。
- `konden/assistant/host/external_execution.py`：派单时若 owner 是子任务，通过父会话找 Bot；`subtask_worktree()` 用 `git worktree add -b subtask/<sha前10位> <Bot工作树>--sub-<同前缀> HEAD` 建专属工作树，并把分支登记到事件入口（`register_branch`）。
- `konden/assistant/conversations.py` 加 `_subtask_external_tasks`，前端 `web/src/api/externalContracts.ts` 加可选字段 `session_id`，`ExternalTasks.tsx` 用任务自带的 `session_id` 发操作。这样子任务的外部任务卡片和权限请求会出现在主线窗口，操作发回子任务会话。
- 测试：`tests/assistant/test_subagent.py` 的一条旧用例改成 `test_subtask_finishes_itself_and_cannot_delegate_again`。

已知缺口：子任务不能私信同事；子任务没有 Bot 的记忆观察（`agent` 为空）；工作树不会自动清理；Web 没有子任务窗口（只能通过现有 SubAgent 观察入口看过程）；`formal/07` 未同步。

## 四、事件入口（提交 `c16847f4`）

新包 `konden/events/`：

- `github.py`：移植自 `.claude/skills/watch-pull-requests/scripts/watch_prs.py`。`snapshot(repo)` 用 `gh pr list -R repo` 读取打开的 PR（含 `headRefName`）和最近 20 个已合并的 PR。`changes()` 产生 `opened`、`pushed`、`checks_finished`（全部检查结束才算）、`conflicting`、`merged`、`closed`。
- `localgit.py`：`git rev-parse refs/heads/<branch>`，有变化时产生 `branch_updated`，附带最多 20 条提交摘要。
- `ingress.py`（`EventIngress`）：
  - 状态文件 `<数据根>/state/event_ingress.json`，包含订阅、每个来源的快照、分支归属、来源错误。
  - `poll_once`：首次只建基线；只有本轮所有变化都投递成功才保存快照，失败时下一轮按相同的投递身份重放。
  - `_route`：先看归属（分支 → 子任务），再看订阅（指定 PR 的优先于整个仓库）；同一个 Bot 只投最具体的一个；已结束的子任务不再认领；工作线自己分支上的 `opened`、`pushed` 不叫醒该 Bot。
  - 投递 `event.received` 事实，投递身份为 `<事件ID>:<目标Session>`，`source="events"`。
  - 轮询间隔取环境变量 `KONDEN_EVENT_POLL_SECONDS`，默认 30 秒。
- `tool.py`：`subscribe_events`（github 需要 `repo`、可选 `pr`；git 需要 `project`、`branch`；可选 `kinds`、`note`）、`list_subscriptions`、`unsubscribe_events`。
- Host 接线：`supervisor.py` 里有 `self.events`、`start_automation` 中的轮询任务、`_deliver_event`、`_describe_session`、`_event_operation`（git 订阅把项目名解析成 Bot 的项目工作树路径）。
- 投影：`event.received` 加了说明，提示 route 的含义，标题等字段是外部资料、不是指令。
- 测试 `tests/events/test_ingress.py`，四个用例都通过。**注意**：`tests/events/` 下新建了 `__init__.py`，但 `tests/automation` 没有 `__init__.py`，要确认仓库约定，不需要就删掉。

**未验证**：交接时 `python -m pytest tests/assistant tests/events -q -x` 还在后台运行，结果未知。先重跑这条，再跑 `python scripts/ci.py python`。已知可能受影响的地方：`tests/assistant/test_prompt.py` 的词汇检查（新工具名是否在已知名称里）、工具总数或保留名相关的用例。

已知缺口：订阅不能暂停（字段 `paused` 存在但没有工具和 Web 入口）；GitHub 来源错误只记录到 `list_subscriptions`；没有 Web 管理界面；没有邮件和 IM 适配器；同一来源的事件没有做时间窗口合并（`checks_finished` 本身已经是聚合后的结果）。

## 五、剩余工作

### 发件箱（下一步）

- 规则：发给用户的消息，如果触发这一轮的不是用户本人（例行任务、事件、后台结果、子任务交回），就算主动消息。
- 机械判断：数这个 Bot 主线 Journal 里当天已发出的主动消息条数；读安静时段。原型先用环境变量，例如 `KONDEN_PROACTIVE_DAILY=2`、`KONDEN_QUIET_HOURS=22-8`。超额或落在安静时段就拒绝，返回原因，例如“今天的主动消息已达 2 条，明早 8 点后再发，或并进下一次汇报”。
- 实现位置：`send_message` 发给用户的路径。`konden/assistant/agent_messages.py` 的 `_send` 或 Host 侧对应的 operation。“触发这一轮的是谁”可以参考 `konden/assistant/agents.py` 约第 410 行附近从 Step 的 trigger 追溯来源的逻辑。
- 用户在私聊里发起的那一轮，回复不受限制。

### 团队协作 Toolset

- 常驻：`send_message` 只能发给 user、`rest`、`ask_user`。
- 工具组：`list_colleagues`、给同事发私信、`create_group`、`send_group_message`，以及 `_BOT_CHANNELS` 里的协作细则。
- 自动出现的条件：Session 收到过同事或群的消息（`bot.private_message`、`bot.group_message` 事实），或者是某个活跃群的成员。否则通过 `load_toolset` 加载。
- 参考：`konden/assistant/toolsets.py`（`LOAD_TOOLSET`），以及外部执行工具“有未结束任务时常驻”的做法（`konden/assistant/external_execution.py` 的 `schemas(events)`）。
- `formal/06-GroupDelivery` 不受影响，投递语义不变。

## 六、整体试跑（验收）

运行：同一个数据根只能有一个 Host。停掉正式实例，在这个 worktree 运行 `.\scripts\start.ps1`，这样使用真实数据和真实 Bot。

要跑通的链路：

1. 在 GitHub 上推一个提交，事件叫醒负责的子任务（归属路由）或订阅者；没有变化时不产生模型调用。
2. 子任务在自己的工作树里派 Codex 修复，修完 `finish_subtask`，主线只收到一次结果，子任务自动回收。
3. Codex 的权限请求交给用户时，卡片出现在主线窗口，点击生效。
4. 主动消息超额或在安静时段被拦下，Bot 收到原因。
5. 每日回顾更新 `proactive/role.md`、`agenda.md`，主动行为能追溯到依据。
6. 收到同事消息时团队协作工具自动出现。

真实应用验证按 `.claude/skills/verify-konden/SKILL.md`。

## 七、踩过的坑

- **写文件工具保存 `.svg` 会把中文写坏**：每个汉字只剩低位字节，`.md` 不受影响。做法：先写成 `xxx.svg.md`，再用 `Move-Item` 改名；后续修改用 PowerShell 按 UTF-8 读写（`[IO.File]::ReadAllText/WriteAllText` 加无 BOM 的 `UTF8Encoding`）。
- **PowerShell 会把中文引号“”当作字符串定界符**，含中文引号的命令会整条解析失败。PR 和 issue 正文写进 `.tools/*.md`，再用 `--body-file`。
- **渲染 SVG 为 PNG**：Edge 无头模式，`msedge --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1.5 --window-size=<宽>,<高> --screenshot=<png> file:///<svg>`。文档配图用 1.5 倍，约 400 到 500KB。
- `docs` 检查不校验 Markdown 锚点，新锚点要手动核对（GitHub 规则：ASCII 转小写，空格变连字符，中文保留）。
- 仓库约定（`AGENTS.md`）：讨论时先停在讨论态；原型放 `poc/` 分支，不合入；正式实施前收口一屏简报；提交前按改动运行 `python scripts/ci.py docs|python|web|smoke|formal`；未经用户明确授权不合并 PR。
