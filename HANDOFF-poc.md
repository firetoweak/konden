# 交接：Bot 自主性与事件驱动整体原型

更新时间：2026-12-02 18:20（UTC+8）。工作目录：`C:\Users\19403\.cursor\worktrees\konden\csji`，当前分支 `poc/bot-proactivity`。下一步从第六节尚未验证的整条链路继续。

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
| 发件箱 | 完成，已实跑 | 默认每日 2 条、22–8 点安静时段；用户直接回复不限，见第五节 |
| 团队协作 Toolset | 完成，已实跑 | `builtin:team` 手动加载、收到私信后自动启用均通过，见第五节 |
| 整体试跑 | 部分完成 | 第六节第 4、6 项通过；其余仍待验证 |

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
- 测试 `tests/events/test_ingress.py`，四个用例都通过。

本轮发现并修复了原型的退出阻塞：`start_automation` 启动事件轮询后，`HostSupervisor.close` 没有取消这项任务，导致 bootstrap 退出和测试挂住。现已纳入关闭流程；原有 bootstrap 用例把限时覆盖到整个上下文的启动和退出。同时修正此前原型的导入排序和 lint 问题。

验证：assistant/events 用例 377 项通过、1 项跳过；统一 Python 检查 1046 项通过、7 项平台条件跳过；统一 smoke 12 项通过；消息进程用例 11 项通过，覆盖发送前崩溃、提交后丢回执和双向恢复。统一 docs 检查通过；统一 web 检查通过（230 项测试、客户端接口核对、类型检查和构建）。原始日志在本工作树 `.tools/poc-*.log`。使用本工作树 `konden-env/Scripts/python.exe`；系统 Python 的 ruff 版本过旧。

已知缺口：订阅不能暂停（字段 `paused` 存在但没有工具和 Web 入口）；GitHub 来源错误只记录到 `list_subscriptions`；没有 Web 管理界面；没有邮件和 IM 适配器；同一来源的事件没有做时间窗口合并（`checks_finished` 本身已经是聚合后的结果）。

## 五、发件箱与团队工具组（已完成）

### 发件箱

- `konden/assistant/outbox.py` 只从主线 Journal 的已发事实推导当天额度，不保存另一份计数或待发队列。`agents.command_trigger` 沿普通工具续步回到最初输入；触发不是用户私聊来信时，发给用户的消息算主动消息。
- 环境变量默认 `KONDEN_PROACTIVE_DAILY=2`、`KONDEN_QUIET_HOURS=22-8`，按运行机器本地日期和小时计算。额度 0 关闭主动消息；安静时段起止相同（如 `0-0`）表示关闭安静限制。用户在私聊里发起的一轮不受这两项限制。
- 在 `agent_messages._message_transport` 的用户发送路径，串行完成读取额度、判断和提交。超额返回 `PROACTIVE_LIMIT_REACHED`，安静时段返回 `QUIET_HOURS`，说明未发送和可再发送的本地时间；不替模型安排重试。
- 沿同一发送身份恢复时先识别已发事实，不重复占额度，也不会因恢复时额度耗尽而把已发消息改为拒绝。正文冲突仍由原有幂等接纳边界报错。
- `test_outbox.py` 覆盖并发超额、工具续步来源、用户回复豁免、跨日、安静时段边界和零额度；原有用户消息丢回执用例补了额度耗尽后的恢复。
- 原型范围是 `send_message` 的文字消息，未把 `send_file` 和 `ask_user` 纳入额度。正式重写时再明确附件与提问的打扰政策；目前每次从完整 Journal 回溯，未做计数索引。

### 团队协作 Toolset

- `konden/assistant/team.py` 提供内置 `builtin:team`，包含 `list_colleagues`、`send_colleague_message`、`create_group`、`send_group_message`，通过已有 `load_toolset` 加载并恢复。
- 常驻 `send_message` 只接受 `recipient=user`；联系同事必须用 `send_colleague_message`。schema 与执行边界都限制收件范围，旧的模型工具混合入口已移除。Host 内部投递操作仍沿用原协议。
- Session 收到过同事或群消息，或者仍是活跃群成员时，四项工具自动出现；手动加载与自动出现去重。工具名由内置工具组预占，外部工具组不能覆盖。
- 原 `_BOT_CHANNELS` 拆为常驻的用户通信/休息说明和 `TEAM_PROMPT`；协作细则随团队工具出现，原型放在 `list_colleagues` 描述中。常驻只保留团队工具组的加载入口。
- 单测覆盖默认隐藏、群加入/解散、收到私信、手动加载/恢复/去重、收件范围；真实 Web 中两 Bot 已完成手动加载发信和自动启用后的往返。
- 群落账、回应消费和恢复逻辑未改。尝试 `python scripts/ci.py formal --model 6`，当前环境缺少 JDK 21，未运行 TLC；`$statechart`、模型及源码负对照也未执行，不能据此声称形式化验证通过。`formal/07` 仍未与第三节子任务改造同步。

### 本轮真实应用证据

通过 verify-konden 启动两个隔离实例，Doctor 和真实模型测试通过，未使用正式数据根。默认额度实例先主动问候一次，提醒触发后 `OUTBOX_A` 成功、`OUTBOX_B` 被额度拦下；用户直接回复 `USER_REPLY_OK` 成功。另一实例仅为验证设置 `KONDEN_QUIET_HOURS=0-23`，主动问候被拦下，用户直接回复 `QUIET_USER_REPLY_OK` 成功。团队往返为 `TEAM_AUTO_OK` / `TEAM_MANUAL_OK`。

截图、页面快照、只读 HTTP 状态和说明留在本工作树 `.tools/verification/outbox-team/`，不提交原始证据。以上只证明第五节场景，不代表下一节的 GitHub、子任务或外部 Codex 链路已跑通。

## 六、整体试跑（验收）

运行：按 verify-konden 创建独立数据根和端口，用真实模型驱动，不占用正式实例。同一个数据根只能有一个 Host。若后续明确需要用正式数据，再先停掉持有该数据根的实例。

要跑通的链路：

1. 在 GitHub 上推一个提交，事件叫醒负责的子任务（归属路由）或订阅者；没有变化时不产生模型调用。
2. 子任务在自己的工作树里派 Codex 修复，修完 `finish_subtask`，主线只收到一次结果，子任务自动回收。
3. Codex 的权限请求交给用户时，卡片出现在主线窗口，点击生效。
4. **已通过**：主动消息超额或在安静时段被拦下，Bot 收到原因；用户直接回复不限。
5. 每日回顾更新 `proactive/role.md`、`agenda.md`，主动行为能追溯到依据。
6. **已通过**：收到同事消息时团队协作工具自动出现；主动联系同事时手动加载也通过。

真实应用验证按 `.claude/skills/verify-konden/SKILL.md`。

## 七、踩过的坑

- **写文件工具保存 `.svg` 会把中文写坏**：每个汉字只剩低位字节，`.md` 不受影响。做法：先写成 `xxx.svg.md`，再用 `Move-Item` 改名；后续修改用 PowerShell 按 UTF-8 读写（`[IO.File]::ReadAllText/WriteAllText` 加无 BOM 的 `UTF8Encoding`）。
- **PowerShell 会把中文引号“”当作字符串定界符**，含中文引号的命令会整条解析失败。PR 和 issue 正文写进 `.tools/*.md`，再用 `--body-file`。
- **渲染 SVG 为 PNG**：Edge 无头模式，`msedge --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1.5 --window-size=<宽>,<高> --screenshot=<png> file:///<svg>`。文档配图用 1.5 倍，约 400 到 500KB。
- `docs` 检查不校验 Markdown 锚点，新锚点要手动核对（GitHub 规则：ASCII 转小写，空格变连字符，中文保留）。
- 仓库约定（`AGENTS.md`）：讨论时先停在讨论态；原型放 `poc/` 分支，不合入；正式实施前收口一屏简报；提交前按改动运行 `python scripts/ci.py docs|python|web|smoke|formal`；未经用户明确授权不合并 PR。
