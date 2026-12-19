# konden 验证功能地图

## 单主线

从[验证入口](../SKILL.md)启动独立 home。按[主线与分身](../../../../docs/主线与分身.md)核对下列各页的「单主线」段。真实请求、受控替身和自动化测试分别记录。

- 首次进入和换设备时，查[启动](setup-and-launch.md)、[模型配置](model-settings.md)和[布局](layout-appearance.md)。
- 在[对话与提问](web-session-chat.md)里核对话题、草稿、引用和实际交付。另查[附件](composer-attachments.md)、[多页刷新](realtime-events.md)、[运行控制](run-control.md)和[异常恢复](crash-recovery.md)。
- 委派时查[分身与工作目录](subtasks.md)、[待看收件箱](inbox.md)和[外部执行](external-execution.md)。从[执行轨迹](execution-trace.md)回查模型决策与工具结果。 认知与回顾查[认知文档与内我](proactive-records.md)。
- 在设置里核对[能力与扩展](extensions.md)、[一次性提醒](scheduling.md)、[例行任务](routines.md)和[事件订阅](external-events.md)。

没有「单主线」段的文件仅供追溯。名册、同事私信、群聊、自动落地与同步、独立子任务计划卡依赖旧版 Bot，见[仓库说明](../../../../README.md)。分身回报不计作旧版私信通过。

## 旧版功能地图

以下记录保留重构前的验证依据与取舍，旧版页面和接口不能用来判断当前版本是否可用。

原有条目的历史验证基线与日期保留在各自状态里。2026-10-13 按当前工作区新增会话变更审阅的增量地图，不表示全量重验，也不将源码核对或自动化测试标为真实 UI 通过。

2026-10-22 按 `origin/main@4c000ca` 核对全部 27 个功能文件，使用同一个隔离 Web 实例、真实 DeepSeek 和 Windows Chrome，每个功能至少实跑一条路径；终端另用独立 home 与 ConPTY。该日期保留历史轮次，不代表当前所有子功能和错误路径都通过。该轮记录的窄屏输入缺口属于当时结果；当前状态见下表及 layout-appearance 的增量记录，维护不修改产品代码。

2026-11-10 需求对齐以 `origin/main@bab1ca4b` 为基线：27 个功能逐项关联现行需求并补判据，同一隔离 Windows Web／Chrome、真实 DeepSeek 复核入口，终端另用独立 home 与 ConPTY。新增判据未全部实跑，尤其外部独立验证修复复验闭环、长时间条件与故障交错不能计为通过。

2026-11-21 主线核对使用 `129998ef23ea2a12e0527231303ec1f483c084fa`、隔离 Windows Web／Chrome 和真实 DeepSeek，终端使用独立 ConPTY 与数据目录。27 个功能均核对了源码并实跑至少一条路径。当轮结论留在各条目历史记录，证据在任务 worktree 的 `.tools/verification/main-20261121/evidence/<功能 id>/`。外部交付与修复复验、主动记忆检查的真实模型表现、长时间条件和故障交错仍按各条目的未验证范围记录。

2026-11-29 维护以 `origin/main@5cbfef9f` 为基线：终端入口删除后现有 26 个功能文件均由独立只读子任务核对源码，同一隔离 Windows Web／Chrome 驱动每项至少一条入口路径，模型为真实 DeepSeek。功能覆盖不代表全部判据通过；外部 Codex 回复缺少隔离登录，浏览器实际下载未取证，范围见下表。证据在任务 worktree 的 `.tools/maintain-verification/20261129/evidence/<功能 id>/`，原始日志与源码报告留本地。本轮只修验证技能；隔离实例及其子进程已退出，运行目录删除，证据复查保留。

2026-12-08 维护以 `origin/main@b26ddb98` 为基线：原有26个功能文件及新增的职责记录、外部事件功能均由独立只读子任务核对源码。同一隔离 Windows Web、Chrome 和真实 GPT-6.2-Sol 驱动每项至少一条路径；功能覆盖不表示全部子场景通过，范围见功能表。证据在任务 worktree 的 `.tools/maintain-verification/20261208/evidence/<功能 id>/`。本轮仅修改验证技能。

2026-12-10 事件入口增量：两次隔离验收分别覆盖了真实邮箱和真实 GitHub。已通过场景、证据及本次未实跑路径见 [external-events](external-events.md#gotchas)。下表 2026-12-08 的本地 Git 记录属于已删除入口。

2026-12-12 维护基线为 `origin/main@60fd0cea`。28 个功能文件逐份核对源码，在同一隔离 Windows Web、Chrome 和真实 DeepSeek Flash 下各走过至少一条路径，含同目录重启。实测了子任务直接输入、计划与窄屏切换、登记 CLI 的子任务调用、私信拒绝和 GitHub 订阅启停。邮箱缺少 Agently CLI 和登录，GitHub 新事件投递、外部 Agent 实际派单与无人查看的长时间条件未复验。外部 Agent 仅验证只读配置与 Codex 空会话。附件长路径对照见 [reply-delivery](reply-delivery.md#gotchas)。证据留在任务工作树的 `.tools/maintain-verification/20261212/konden-verify-evidence/20261212234803/<功能 id>/`。

## 需求与验收怎么对齐

每个功能文件开头的**需求依据**链接到应满足的现行规则，`Driving it with ...` 把规则落实为用户操作、可观察结果与不变量。产品目标先看[产品定位](../../../../docs/产品定位.md)，跨层边界先看[运行语义规约](../../../../docs/架构/运行语义规约.md)；项目约束及登记例外对照 [AGENTS.md](../../../../AGENTS.md) 与[异常边界登记](../../../../tests/architecture/test_exception_boundaries.py)；实现入口再用代码和测试核对。历史与后续方向不作为当前验收要求。

发现差异时：遗漏的需求补判据；与明确需求不符的实际行为记**产品缺口**并保留正确预期；现行依据互相冲突时记**依据冲突**，不凭当前实现替需求作决定。每个功能实跑一条只说明功能可达，不等于其全部需求通过。记录须区分需求已映射、实际通过、失败、受阻和未验证，附实际提交号、场景与证据。

外部执行的验收见 [external-execution](external-execution.md#driving-it-with-the-browser)：Bot 派单、人的轻干预、权限决定与成果核对。单独的协议原型或 CI 通过不能代替真实 Bot、外部 Agent 和页面的闭环。

### 当前差异的处理

| 类型 | 对照 | 验收处理 |
|---|---|---|
| 已登记设计例外 | [通用工具 handler](tool-coding-round.md#gotchas) 在架构测试中明确登记，允许转为可见 `TOOL_HANDLER_ERROR` | 按该显式例外验收，不误报为 Worker 故障；不得扩展到其他内部异常。 |
| 依据冲突 | [Web](../../../../docs/架构/入口/Web.md#对话与操作)仍定义回复耗时，地图和界面已只显示提交时间 | 时间来源继续核对；是否恢复耗时未作需求决定。 |
| 依据冲突 | [模型配置指南](../../../../docs/模型配置.md)称首次准备自动进入终端向导，[运行指南](../../../../docs/运行指南.md#准备选项)规定默认网页、显式选项才进向导 | 分别记录实际默认流程与显式向导范围，不误报默认不进向导为产品失败。 |

## 基线前置条件

2026-11-02 默认目录访问增量：Windows 隔离 Web + 本机受控模型，验证新建 Bot 无目录权限选项、E 盘文件写入与命令 cwd、关闭自动放行后逐项批准，以及 714px 资料抽屉。见 [tool-coding-round.md](tool-coding-round.md)，不代表其他功能全量重验。

编码 Skill 增量：编码方法与 Git 协作分别按需加载，普通目录支持自定义 Skill；验证见 tool-coding-round 与 extensions，既有记录不代表全部重验。

Bot 可不挂项目独立使用，外派按 cwd 选择目录，省略时沿用当前工作目录。名册以 `projects` 列表描述挂载关系，落地、同步需要项目名；子任务共享 Bot 个人目录，分支与工作树由任务自行安排。

- 按 `../SKILL.md` 启动一个隔离实例：地址 `$KONDEN_VERIFY_URL`，数据目录 `$KONDEN_HOME`，临时工作区 `$SCRATCH_WORKSPACE`（内含 `note.txt`，内容为一行 `verify`）。
- 第一次点击前 `doctor.py` 必须对该 pid 和 home 返回 0。
- 视口至少 1280×800，侧栏才在屏幕上（窄屏时侧栏收在 `打开 Agent 名册` 后面）。
- 不要驱动 `~/.konden`、不要占用别人的 8765 端口、不要用带 `--workspace` 或 `--dev` 启动的服务。

## 数据落点速查（判据里反复用到）

来源 `konden/paths.py`、`konden/model_settings.py`、`konden/assistant/host/supervisor.py`、`konden/assistant/host/agent_worktrees.py`：

| 内容 | 位置 |
|---|---|
| 默认模型与候选模型 | `$KONDEN_HOME/config.json` |
| 供应商连接（含密钥） | `$KONDEN_HOME/connections.json` |
| 可选代码项目登记 | `$KONDEN_HOME/workspaces.json` |
| 会话运行数据（journal、附件） | `$KONDEN_HOME/runtime_sessions/<sha256(session_id)>/journal.sqlite` |
| 每会话模型选择 | `$KONDEN_HOME/runtime_sessions/models.json` |
| 定时任务 | `$KONDEN_HOME/state/automation.sqlite` |
| 例行任务 | `$KONDEN_HOME/state/routines.sqlite` |
| Bot 个人目录 | `$KONDEN_HOME/state/bots/<sha256(session_id) 前 20 位>/` |
| Bot 的项目 worktree | Bot 个人目录下 `projects/<项目名>/` |
| 集成 worktree | `$KONDEN_HOME/state/coding_bot/<sha256(workspace_id) 前 20 位>/integration` |
| MCP / Skill / CLI 安装 | `$KONDEN_HOME/mcp/`、`skills/`、`clis/` |

## 判据写法约定

每个功能文件的 `Driving it with ...` 一节汇总以下四类可检查判据；同一场景可以覆盖多个需求，共享边界优先链接已有场景，不为每条规则复制一套操作：

- **(a) 状态**：磁盘、配置文件、journal 或 `GET` 接口里应看到什么。
- **(b) 信号**：HTTP 状态码、SSE 事件、日志或界面文字。
- **(c) 不变量**：哪些东西必须保持不变。
- **(d) 错误路径**：至少一条故意走错的路径及其预期表现。

页面显示「成功」不算证据；以 (a)(c) 的实际读数为准。改动请用对应的 `GET` 复核，不要用直接 `POST` 接口代替用户操作（错误路径探测除外，判据里会写明）。

已经落地的边界用例留在所属功能的 `Driving it with ...` 中，记录可控触发、验收不变量和自动化入口，作为后续相关开发的复用基线；单次日期、结果、证据与未覆盖范围留在 `Gotchas`。例如 [实时响应时序基线](realtime-events.md#driving-it-with-the-browser) 覆盖旧快照晚到、旧选择确认、Bot／群切换和重连流式交错。修改相关流程时先复跑受影响的既有场景，新增用例仍须守住一条有实际外部失败源的契约，不按清单无差别扩张测试。

## 证据与跳过

- 证据（快照、截图、HTTP 响应体、`note.txt`）放在 `$EVIDENCE_DIR/<功能 id>/`，`note.txt` 里写功能 id 与入口。
- `live_model_ready` 为 false 时，跳过所有需要模型回复的步骤，并在 note 里写明。
- 走不到的入口就记为走不到，换一条路走通不算验证了它。

## 功能条目约定

每个功能文件：一个 H1、开场说明与需求依据，然后按顺序四个 H2：`Sub-features`、`How to get to it (user POV)`、`Driving it with <harness>`、`Gotchas`。

## 功能列表（28 个）

| id | 文件 | 一句话 | 2026-11-29 实跑范围 | 2026-12-08 实跑范围 |
|---|---|---|---|---|
| web-session-chat | [web-session-chat.md](./web-session-chat.md) | 空首页 → 新建 Bot → 发消息、引用、回答澄清 | 显式消息、短选项澄清与回答通过；失败消息刷新保留正文和已上传图片，再试接纳。引用、长历史未重验。 | 无项目首次创建、真实显式回复、图片插话与刷新通过。澄清、引用和长历史未重验。 |
| workspace-management | [workspace-management.md](./workspace-management.md) | 创建 Bot 同页选目录、按目录名展示、复用与后续关联 | 两位 Bot 关联同一隔离 Git 项目，各有独立 worktree；人的检出保持不变。原生选目录、解除与重挂未重验。 | 页面创建并挂载隔离仓库；Bot 独立工作树、同步及落地可用，人的 master 保持不变。原生目录选择和解除未重验。 |
| session-sidebar | [session-sidebar.md](./session-sidebar.md) | 全局 Bot 名册、创建、改名、删除与搜索 | 创建两位独立 Bot，工作、等人和待确认状态可见。改名、删除、搜索与头像未重验。 | 创建两位 Bot、切换、未读和待处理状态及群聊入口通过。删除、改名和七天淡出未重验。 |
| colleague-tools | [colleague-tools.md](./colleague-tools.md) | 名册工具、共同和个人记忆、主动检查 | 页面保存个人记忆，真实 list_colleagues 返回同事。共同记忆、冲突与主动检查未重验。 | 实际查询同事；页面保存个人记忆并核对 GET。共同记忆、冲突与独立主动检查未重验。 |
| private-messages | [private-messages.md](./private-messages.md) | `send_colleague_message` 送达、同话题入口、交流边界 | 实际双向送达，私聊弹窗可读。样本未证明同话题 reply_to 合并，额度边界未重验。 | 实际 send_colleague_message 往返、DELIVERED 与私聊弹窗通过。四条同话题合并和上限未重验。 |
| external-execution | [external-execution.md](./external-execution.md) | Bot 派单、任务进度、停止续做与操作决定 | 2026-12-01 Windows 真实 Bot 与 Codex 的五轮同任务验证通过，桌面和窄屏取证；其他 Agent 与平台未验。 | 外部 Agent 配置及真实 Codex 空会话检测通过。任务派单、审批与子任务卡片未在本轮重验。 |
| land-and-sync | [land-and-sync.md](./land-and-sync.md) | `land_branch`、`sync_branch`、提交与草稿边界 | 真实落地后由另一 Bot 同步并读回提交文件；草稿未落地，人的检出干净。冲突与未知恢复未重验。 | 真实 sync_branch、仅提交样例文件、land_branch 快进及 Git 现场核对通过。冲突和未知恢复未重验。 |
| composer-attachments | [composer-attachments.md](./composer-attachments.md) | 附件挂入、发送、图片预览与下载 | 粘贴有效 PNG，草稿预览和放大，失败消息刷新后保留并重试发送。本机选择、识图和实体触屏未重验。 | 有效64×64 PNG 从剪贴板上传、草稿预览、发送与识色通过。大图归一化、本机选择和下载未重验。 |
| inbox | [inbox.md](./inbox.md) | Bot 旁提示 → 对应对话处理控制提案、交流超限与无人查看询问 | 两项提案只归属 AuditAda，各自确认／取消后清除。交流超限和无人查看未重验。 | 本地样例 Skill 提交后继续工作，待处理条确认并安装成功。外部审批、交流上限和无人查看未重验。 |
| group-chat | [group-chat.md](./group-chat.md) | 首页 `新建群聊`、群资料、常用切换、人发言与点名 | 页面建双成员常用群，刷新保留；@all 后两位 Bot 显式群回复。七天淡出与解散未重验。 | 页面建双 Bot 群、@all 后两位各回一条群消息通过。七天淡出、失败重试和解散未重验。 |
| tool-coding-round | [tool-coding-round.md](./tool-coding-round.md) | 文件工具、前台/后台命令与退出结果 | 真实 read_file、write_file 和 execute_command 成功，过程与磁盘一致，无通用批准条。后台组合与非零退出未重验。 | 真实文件写入、读回、命令输出、交付与实际目录一致。非零退出、后台命令和取消副作用未重验。 |
| execution-trace | [execution-trace.md](./execution-trace.md) | Bot 执行轨迹、模型输入、工具结果和子轨迹 | 打开真实模型记录，输出 JSON、工具记录及缓存统计可读。纠正分支、日期筛选和 Compact 未重验。 | 打开真实命令的参数和结果，与已提交工具结果一致。纠正、Compact、日期和子轨迹未重验。 |
| run-control | [run-control.md](./run-control.md) | 运行中继续发送、停止、失败再试与后台命令停止 | 失败消息提供重试／放回／删除，刷新保留已上传附件；父停止结束两子协作。前台长命令与独立后台组合未重验。 | 模型运行中页面停止后恢复等人状态，原输入保留。未证明命令已开始，不计命令副作用取消通过。 |
| subtasks | [subtasks.md](./subtasks.md) | 委派、追加指令、查看过程、共享文件与回收 | 打开真实子过程，普通回复后等待，父停止后协作结束且共享文件保留。追加指令与附件隔离未重验。 | 自然派出、过程页、finish_subtask、交回结果和已结束状态通过。工作树阻挡与人的审批未重验。 |
| work-plan | [work-plan.md](./work-plan.md) | 子任务页头的计划创建、更新、清除与完成 | 两步计划实际更新并完成，已完成计划可展开。清除、目标变化、压缩与子计划未重验。 | 真实两步计划创建、更新、完成归档与展开通过。清除和压缩未重验。 |
| work-plan-and-usage | [work-plan-and-usage.md](./work-plan-and-usage.md) | 消息时间、`上下文用量` 和 compact | 上下文环与 GET 对照；新勾选模型阈值 500000，撤销未保存草稿。真实 compact 与交接未重验。 | 真实输入用量、提交时间与 GET 对照通过。真实 Compact、检索分页未重验。 |
| model-settings | [model-settings.md](./model-settings.md) | `设置 → 模型配置`、连接测试、保存及会话选择 | 目录有效低档真实测试通过；草稿勾选／撤销与保存分开。预置失效 none 被校验拒绝；其他供应商和在途切换未重验。 | ChatGPT 重新授权后目录可读，低档真实测试通过并保存。搜索、生图与其他供应商未重验。 |
| scheduling | [scheduling.md](./scheduling.md) | `schedule_once` / `cancel_schedule` 定时唤醒 | 真实安排 20 秒提醒，无新输入收到显式 AUDIT_SCHEDULE_FIRED。取消与跨到期恢复未重验。 | 真实20秒一次性提醒，无新用户输入后显式 SCHEDULE_OK 通过。取消和跨到期重启未重验。 |
| routines | [routines.md](./routines.md) | `Bot 资料 → 例行任务` 查看、暂停、恢复与删除 | 模型创建 AuditRoutine，人从页面暂停，状态人暂停、下次未安排。自然触发与无人查看未重验。 | 默认每日工作回顾存在；页面人暂停及重启后保持通过。实际每日触发与无人查看未重验。 |
| reply-delivery | [reply-delivery.md](./reply-delivery.md) | 长期 Bot 显式私信与群发言、`send_file` 文件交付 | 显式消息和文本／PNG 文件已交付，图片可预览放大；只读 GET 字节匹配。浏览器下载取证工具超时，实际下载未验证；图文混排未验。 | 显式私信、文本与PNG交付、图片识色、rest和刷新通过。实体下载和图文混排未重验。 |
| extensions | [extensions.md](./extensions.md) | 侧栏 `能力` 清单、MCP / Skill / CLI 的管理与检测 | 同批双 Skill 提案后继续读文件；只批准第二项并取消第一项，仅第二项安装。MCP、CLI 与其他扩展未重验。 | 本地样例 Skill 经提案确认安装，能力清单可见；内置指南和检索 Skill 可见。外部搜索和生图未重验。 |
| realtime-events | [realtime-events.md](./realtime-events.md) | `/api/events` SSE、连接状态、多标签页同步 | Doctor connected 与消息、计划、提醒实时更新通过。双标签、重连和旧响应交错未重验。 | Doctor connected、真实消息更新与 Host 重启后的重连通过。外部进度、旧响应交错未重验。 |
| layout-appearance | [layout-appearance.md](./layout-appearance.md) | 三栏布局、资料栏、`外观`、侧栏宽度与窄屏名册 | 桌面三栏、深色和 390px 名册入口可用，页面宽度未溢出；已恢复亮色和原视口。触屏、拖宽和减少动画未重验。 | 深浅主题、390px名册入口、无横向溢出与恢复桌面通过；资料四页签可见。触屏及拖宽未重验。 |
| subtasks-parallel | [subtasks-parallel.md](./subtasks-parallel.md) | 并行委派、共享文件、选择性回收与父会话控制 | 两子并行写各自文件、执行 20 秒命令；父停止后均结束。选择性回收与失败分支未重验。 | 同轮两子任务并行写不同文件、各自交回，父核对共享文件通过。双外部 Agent 工作树及选择性停止未重验。 |
| crash-recovery | [crash-recovery.md](./crash-recovery.md) | 进程、网络与模型故障恢复、重试与去重 | 无效 Key 触发回合失败，刷新保留；恢复连接再试成功，原输入一条。杀进程、429、断流和未知恢复未重验。 | 同 home 重启后历史、已结束子任务、个人记忆和暂停任务保持；旧进程退出。杀 Worker 和在途副作用未知未重验。 |
| setup-and-launch | [setup-and-launch.md](./setup-and-launch.md) | `setup.sh`/`setup.ps1` 四步准备、模型向导、`start.sh`/`dev.sh` | Windows setup 四步、--check、Doctor、空首页通过；三项旧 Codex 配置升级路径实跑。交互向导和其他平台未验。 | 隔离启动、Doctor、setup --check、前端构建、外部执行依赖准备及空会话检测通过。完整首次安装与其他平台未重验。 |
| proactive-records | [proactive-records.md](./proactive-records.md) | 认知文档、内我通信与梦游 | 单主线 | 按场景分别取证 |
| external-events | [external-events.md](./external-events.md) | 邮箱与 GitHub 订阅、主线投递、暂停恢复 | 本轮新增地图 | 真实本地 master 提交触发主线报告，后续采样无重复；取消订阅通过。GitHub、跨投递中断和路由分歧未实跑。 |

## 入口 → 地图条目 覆盖表

### Web 路由（`web/src/app/App.tsx`）

| 入口 | 条目 |
|---|---|
| `/` → `AgentHome` | session-sidebar、web-session-chat |
| `/capabilities` → `CapabilitiesPage` | extensions |
| `/sessions/:sessionId` → `SessionConversation` | web-session-chat、inbox 及所有会话类条目 |
| `/groups/:groupId` → `GroupChatPage` | group-chat |
| Bot 对话紧凑任务入口、`ExternalTaskPage`、设置抽屉 `ExternalAgentsPanel` | external-execution |
| 侧栏 `设置 → 模型配置` / `共同记忆` → `SettingsMenu` 抽屉（保持聊天路由） | model-settings、colleague-tools |
| 未知前端路径回落 `index.html`（`app.py` 的 `_FrontendFiles`）；未知 API 保持 404 | web-session-chat |

### HTTP / SSE 接口（`konden/channels/web/app.py`）

| 接口 | 条目 |
|---|---|
| `GET /api/events` | realtime-events、reply-delivery（思考、显式私信及文件的实时展示） |
| `GET /api/capabilities`、`PUT /api/capabilities/{kind}/{id}/enabled`（kind 为 skills 或 mcp）、`POST /api/capabilities/mcp/{id}/test` | extensions |
| `GET/PUT /api/model-settings`、`POST /api/model-settings/test`、`GET /api/model-settings/catalog/{provider}` | model-settings |
| `GET/PUT /api/model-settings/search`、`POST .../search/test`、`GET/PUT /api/model-settings/images`、`GET .../images/catalog` | model-settings |
| `POST /api/model-settings/chatgpt/authorization`、`GET .../authorization/{id}`、`GET .../authorization/{id}/open`、`GET /auth/callback` | model-settings |
| `GET/PUT /api/shared-memory` | colleague-tools |
| `GET/PUT /api/sessions/{id}/model` | model-settings |
| `GET /api/agents`、`POST /api/agents`、`DELETE /api/agents/{id}` | session-sidebar、colleague-tools |
| `POST /api/agents/{id}/projects`、`POST /api/agents/{id}/projects/{name}/unlink` | workspace-management |
| `GET /api/sessions/{id}` | web-session-chat、reply-delivery（显式私信、澄清与附件） |
| `GET /api/sessions/{id}/commands`、`POST /api/sessions/{id}/commands/{command_id}/stop` | tool-coding-round |
| `GET /api/sessions/{id}/routines`、`GET .../routines/{routine_id}/fires`、`PUT .../routines/{routine_id}/state` | routines |
| `GET/POST /api/sessions/{id}/events`、`POST .../events/{subscription_id}/state` | external-events |
| `GET /api/sessions/{id}/trace`、`GET .../trace/detail` | execution-trace |
| `GET /api/avatars`、`PUT /api/agents/{id}/avatar`、`POST /api/agents/{id}/avatar/image`、`GET /api/avatars/images/{attachment_id}` | session-sidebar |
| `PUT /api/agents/{id}/name` | session-sidebar |
| `GET/PUT /api/agents/{id}/memory` | colleague-tools |
| `GET /api/inbox`、`POST /api/inbox/absence` | inbox |
| `GET/PUT /api/agents/{id}/proactive` | proactive-records |
| `GET/POST /api/groups`、`GET/DELETE /api/groups/{group_id}`、`POST /api/groups/{group_id}/messages`、`PUT /api/groups/{group_id}/favorite` | group-chat |
| `GET/PUT /api/external-agents`、`POST /api/external-agents/check`、`POST /api/sessions/{id}/external-tasks/{task}/instruct`、`POST .../external-tasks/{task}/stop`、`POST .../external-requests/{request}/decide` | external-execution |
| `POST /api/sessions/{id}/select` | session-sidebar、web-session-chat |
| `GET /api/workspaces`、`POST /api/workspaces/select-directory` | workspace-management |
| `POST .../attachments`（拖入上传）、`POST .../attachments/select`（后端本机选择）、`GET .../attachments/{attachment_id}` | composer-attachments |
| `POST /api/sessions/{id}/inputs` | web-session-chat |
| `PUT /api/sessions/{id}/clarifications/{question_id}/answer` | web-session-chat |
| `POST .../control` | extensions、inbox |
| `POST .../cancel`、`POST .../retry` | run-control、crash-recovery（故障后重试） |
| `GET .../subtasks`、`GET .../subtasks/{command_id}`、`POST .../subtasks/{command_id}/inputs` | subtasks、subtasks-parallel |
| `POST .../subtasks/{command_id}/external-tasks/{task_id}/instruct`、`POST .../subtasks/{command_id}/external-tasks/{task_id}/stop`、`POST .../subtasks/{command_id}/external-requests/{request_id}/decide` | external-execution |
| `/assets/*`、`/` 静态挂载与前端回落 | web-session-chat |

### 模型可调用的工具（Assistant 能力，经对话触发）

核对执行轨迹时区分主线与子任务，按实际请求中的工具列表判断可用范围。下表中的 `builtin:*` 工具集未常驻时可通过 `load_toolset` 按需取得。团队协作和事件投递也会让对应工具自动可见。

| 工具 | 来源 | 条目 |
|---|---|---|
| `read_file` 常驻，`glob` `grep` 属于 `builtin:search`（子任务常驻），`write_file` `apply_patch` `replace_all` 属于 `builtin:edit`，`execute_command` 属于 `builtin:commands` | `konden/tools/builtin/` | tool-coding-round |
| `start_subtask` `instruct_subtask` `list_subtasks` `stop_subtask` `finish_subtask` | `konden/assistant/subtasks.py` | subtasks、subtasks-parallel |
| `read_image` | `konden/assistant/attachments.py` | composer-attachments |
| `update_plan`（仅子任务） | `konden/assistant/work_plan.py` | work-plan |
| `find_history`（`model_usage` 不是工具，是用量元数据键，模型调不到） | `konden/assistant/compact/core.py` | work-plan-and-usage |
| `read_command` `stop_command` `list_commands`（后台命令，Linux/Windows/macOS，`builtin:commands`） | `konden/tools/builtin/background_commands.py` | tool-coding-round |
| `schedule_once` `cancel_schedule`（`builtin:reminders`） | `konden/automation/tool.py` | scheduling |
| `save_routine` `set_routine_state` `list_routines`（主线，`builtin:routines`） | `konden/automation/routine_tool.py` | routines |
| `list_colleagues`（`builtin:team`） | `konden/assistant/agent_messages.py` | colleague-tools |
| `read_shared_memory` `update_shared_memory`、`read_personal_memory` `update_personal_memory`（`builtin:memory`） | `konden/assistant/memory.py` | colleague-tools |
| `send_colleague_message`（按需加载 `builtin:team`） | `konden/assistant/agent_messages.py` | private-messages |
| `ask_user` | `konden/assistant/clarification.py` | web-session-chat |
| `delegate_external`、`instruct_external`、`stop_external`、`decide_external_request` | `konden/assistant/external_execution.py`、`konden/assistant/host/external_execution.py` | external-execution |
| `create_group`、`send_group_message`（`builtin:team`） | `konden/assistant/agent_messages.py` | group-chat |
| `link_project` `unlink_project`（主线，`builtin:projects`） | `konden/assistant/agent_tools.py` | workspace-management |
| `land_branch` `sync_branch`（主线，`builtin:projects`） | `konden/assistant/agent_tools.py` | land-and-sync |
| `send_message` 发给 `user`、`send_file`、`rest` | `konden/assistant/agent_messages.py`、`konden/assistant/rest.py` | reply-delivery |
| `load_management_tools` `load_toolset` `list_mcp_servers` `test_mcp_server` `propose_mcp_*` `load_skill` `read_skill_resource` `list_installed_skills` `test_installed_skill` `propose_skill_*` `load_cli` `list_installed_clis` `inspect_cli` `test_cli` `propose_cli_*` | `konden/mcp/`、`konden/skills/`、`konden/cli/`、`konden/assistant/management.py` | extensions |
| `subscribe_events` `list_subscriptions` `unsubscribe_events`（`builtin:events`） | `konden/events/tool.py` | external-events |
| `read_personal_memory` `update_personal_memory` `read_experience`（`builtin:memory`） | `konden/assistant/personal_memory.py` | proactive-records |
| `read_content` | `konden/assistant/content.py` | tool-coding-round（读取或检索工具结果/历史返回的真实引用） |

### 命令行与脚本

| 入口 | 条目 |
|---|---|
| `web_chat.py [--dev] [--host] [--port] [--workspace]` | web-session-chat（`--workspace` 见 workspace-management Gotchas） |
| `scripts/setup.sh`、`scripts/setup.ps1`、`scripts/setup.py [--configure] [--check]` | setup-and-launch |
| `python -m konden.initialize --configure / --if-needed` | setup-and-launch |
| `scripts/start.sh`、`scripts/start.ps1`（→ `scripts/launch.py` → `web_chat.py`） | setup-and-launch |
| `scripts/dev.sh`、`scripts/dev.ps1`（→ `scripts.launch --dev`） | setup-and-launch |

### 非入口类场景（故障与边界）

| 场景 | 源码 | 条目 |
|---|---|---|
| Worker 失败 → SSE `session_failed` | `konden/channels/web/app.py` `report_worker_failures`、`assistant/host/supervisor.py` | crash-recovery |
| 未完成命令 `CommandPhase.UNKNOWN` / `NO_RESULT_YET` | `runtime/state.py`、`assistant/context/projection.py`、`assistant/conversations.py` | crash-recovery |
| 模型错误分类与重试 | `thinllm/chat_completions.py`、`assistant/failures.py` | crash-recovery |
| 输入去重 `delivery_id` | `runtime/journal/sqlite.py` | crash-recovery |
| 子任务重启接管与中断回传 | `assistant/subtasks.py` `rehydrate`、`record_interrupted_return` | subtasks-parallel、crash-recovery |
| compact 窗口继承 | `assistant/compact/core.py` | work-plan-and-usage |

### 有意不覆盖

- `thinllm/`：底层 LLM 适配库，不是用户入口；经 model-settings 的 `测试` 间接覆盖。
- `konden/runtime/journal` 的内部恢复逻辑：用户不可直接触发；判据里通过 `GET /api/sessions/{id}` 读 journal 投影。


## 历史轮次

以下轮次记录保留当时事实。2026-10-18 起文件回退整体移除：agent-workspace-restore、file-rewind、rewind-edge-cases、edit-and-branch 已删除，setup-and-sandbox-install 改为 setup-and-launch，Doctor 不再检查 `sandbox.ready`。

## 2026-10-12 live 实跑
证据根目录：`/workspace/verify-run-20261012`（下文路径相对于它），完整报告见该目录 `REPORT.md`。

该轮次对应源码基线 `main@1a4790a`。其后的 2026-10-12 修复轮次已把落地契约写入对应架构文档（如 `docs/架构/入口/Web.md` 与当时的文件操作与回退文档）：隔离 API 复跑记录在仓库 `.tools/verification/fixapi-20261012/`（16 项检查，覆盖附件入口边界、已知入口错误、模型失败可见与再试）；真实 UI 流程未在该环境复跑，本表中相关条目标注「UI 待复跑」。

## 2026-10-16 维护轮次

源码基线 `main@e191eab`，隔离实例 + DeepSeek 真模型 + Linux 沙箱，经 HTTP/SSE/磁盘驱动（本轮无浏览器，所有条目「界面未验证」）。修正：doctor 沙箱路径、工作区重命名/移除、持续进程工具、`execute_command` 授权范围、回滚产生新会话、`model_usage` 非工具、安装脚本参数与前置。表中旧状态未逐条改写。

## 2026-10-18 源码核对轮次

源码基线 `main@b7a21c3`。25 个功能文件逐个对照源码核对并改写，**没有驱动 Web 页面**：表中「live 验证状态」沿用旧记录，各文件 `Gotchas` 里的历史验证条目注明「2026-10-18 按源码改写，未 live 复跑」。主要漂移来自统一内容页（`文件改动`、`子任务`）、停止与再试语义、模型可见文案压缩、回滚结果提示上线和 `skill_help` 删除。各文件原有的额外 H2（`Live status` 等）已并入 `Gotchas`。

Harness 修正已在 Windows 上按 `../SKILL.md` 原文实跑 Launch → Doctor → Cleanup：`doctor.py` 在 Windows 上不再用 `os.kill(pid, 0)`（该调用在 Windows 等于发送 Ctrl+C），改为查询进程状态并核对命令行，并检查 Windows 命令执行组件；Windows 启动片段改为可直接运行的 PowerShell。Linux 上的 Doctor 路径未改动、未在本轮复跑。

源码核对发现、待 live 确认或修复的产品缺口（记录在对应文件 `Gotchas`，判据保持正确预期）：

- web-session-chat（历史缺口）：未知 API 被静态兜底吞掉、静态目录缺少路径约束；当前已改用标准 StaticFiles，2026-10-20 对照测试通过，尚待 Web live 复验。
- extensions：`/control` 决定冲突与无待确认请求没有异常处理器，返回 500 而非 409。
- crash-recovery（已修复）：同一 `delivery_id` 改文本重放，2026-10-20 live 确认修复前为 500 + Worker 失败，修复后为 409、原事件不变且后续对话可用。历史 Worker 卡死在同日后续实测未复现，范围见条目。
- workspace-management：空名称创建工作区可能 500（界面已拦）。
- composer-attachments：隐藏的文件 `input` 没有任何入口触发。

## 2026-10-18 Windows live 轮次

同日在 Windows 上按 `../SKILL.md` 隔离启动实跑（`setup.ps1` 全流程、Doctor `--require-model --require-sandbox` 通过、模型 `deepseek/deepseek-flash`、agentFS 0.5.1），用桌面 app 内置浏览器面板驱动，证据（`note.txt`、`state.json`、`page*.jpg`）留在本机证据目录。本节仅记录移除前版本的 live 结果，不作为当前版本通过的依据；执行方式与判据有变化的条目需重新 live 验证。

| 结果 | 功能 |
|---|---|
| 通过 | web-session-chat、session-file-changes、run-control、subtasks、subtasks-parallel（并行派发）、scheduling、model-settings、session-sidebar、realtime-events、work-plan、work-plan-and-usage |
| 失败（产品缺口） | tool-coding-round（Windows 退出码折叠为 1）、crash-recovery（Worker 崩溃后会话永久卡死） |
| 走不到 | workspace-management（重命名/移除）、layout-appearance（外观菜单）、composer-attachments、extensions、console-chat——中途浏览器面板隐藏后 `requestAnimationFrame`/`ResizeObserver` 不触发（实测 0 次），弹窗、菜单与虚拟时间线无法渲染；console-chat 需要交互终端 |

已从地图删除的功能包括终端聊天，以及当时记为通过 agent-workspace-restore、file-rewind、rewind-edge-cases、edit-and-branch。setup-and-sandbox-install 已改为 setup-and-launch。

本轮 live 新发现的产品缺口（已写入对应文件 `Gotchas`）：Windows 命令退出码折叠为 1；Worker 崩溃后会话永久卡死；自动放行批准后 `等待授权` 弹窗不关闭（已随待处理条消除）；会话页高频轮询 `/model` 与 `/model-settings`。地图漂移已按实测修正：停止命令后不出现 `继续`（run-control）、SSE keep-alive 实际为 `: ping`（realtime-events）。

## 已确认的设计边界（不当问题报）

- Web API 没有登录鉴权，是刻意设计。
- Web 不提供文件改动页；用真实工作目录与 Git 核对改动。没有系统内文件回退。
- 工作计划由模型制定和控制，没有完整状态机。
- `select-directory` 是 human-in-the-loop，人不选就一直等。
- 停止：只有一个 `停止`；一次性写入写完再停，长命令杀进程组，中断调用标 unknown 并给模型简短提示；后续新消息仍可推进，未知结果不自动重跑。

