# 后台交接与独立补报

## 维护基线

源码同步提交：`e3d65dfd6e6babaec3c7b6740a2772c68e135e9d`。首次维护起点：`2727da792ccc38c72929dfff272528ec686bd7b7`。2026-11-29 按[项目验证技能](../../.claude/skills/verify-konden-formal/SKILL.md)复核，结论为 `in sync`（已提交后台交接的声明范围）。原覆盖三文件从起点起未变；补查 Worker 端口、中断登记与包装函数，`dc7bdd65` 仅删除包装返回值的通用授权字段，未改交接和取消行为。

原模型及 `$statechart` 均通过，64 个去重状态。指定模型变异命中 `InterruptIsForegroundOnly`；隔离源码把 Worker 端口“请求尚未完成才转发前台打断”的条件反转后，真实 Host／Worker 进程回归明确看到后台已 `stopped`，而预期仍 `running`。恢复后的显式停止、自然结束两条进程回归通过，原模型与图再次通过。原始记录在任务 `.tools/formal-source-sync/05/`；未确认启动的前台排队窗口由 03 模型另查，不从本条后台交接结论外推。

本轮修复 #323 后复核：启动屏障只持有当前前台身份，已提交的后台交接不重新进入中断集合；后台命令归属、稳定身份补报和显式停止均未改变。原模型与配置保持不变，统一 TLC、`$statechart` 与真实后台跨 Worker 退出回归通过；旧前台身份禁启另见 [03 前台打断](../03-ForegroundInterrupt/README.md)。

## 实现与范围

2026-11-30 随 #326 复核为 `in sync`。原覆盖的命令所有权、已提交交接、独立补报和前台打断范围未变；公共调用身份作用域的提取不改变中断登记或释放顺序。Codex 委派沿用 Journal 按原调用身份接纳独立结果的契约，由 [CodexDelegation](../../konden/assistant/host/codex_delegation.py) 持有跟进；接纳前后、快速完成先于原工具结果提交、原生执行核对和 Host 重启均不在本模型的声明范围，用领域回归和真实 Host／Worker 进程回归保护，不将 05 的通过外推为 Codex 协议的穷尽证明。

统一 TLC 与 `$statechart` 通过，仍为 64 个去重状态，视图合并为 9 个状态、18 条箭头，省略同一展示状态内部的 62 步。指定模型变异命中 `InterruptIsForegroundOnly`，最短路径为关闭本轮、后台交接、误发前台打断，共 4 个状态。另在隔离源码中去掉 Codex 交付事实的决策请求，进程回归因交付后没有续步失败；还原后，私信先处理、Worker 退出后交付、重复交付不再续步及 Host 重启报未知均通过。Codex 端使用可控替身，未实测已登录 Codex。原始证据在本任务 `.tools/issue-326/formal/`。

`Handoff` 提交原调用的后台身份，`Follow` 处理原 Step 的续步。后续 `Report` 使用后台命令身份单独投递完成事实；`Interrupt` 与 `StopBackground` 拥有不同的目标。对应 [CommandHost](../../konden/assistant/host/commands.py)、[命令事实投影](../../konden/assistant/commands.py) 和 [进程管理](../../konden/execution/processes.py)。

前台转发边界还经过 [WorkerCommandPort.run／stop](../../konden/assistant/host/command_port.py) 与 [CommandInterrupts 的登记和完成](../../konden/tools/builtin/command_interrupts.py)，由 [with_command_interrupts](../../konden/assistant/decision.py)包在执行等待之外。已返回的后台交接不再保留原前台等待；显式停止使用后台身份。`Report` 对应 `CommandHost._deliver` 先等 Journal 接纳交接、再等退出记录，并用原后台身份幂等投递新事实；通知重投不重新执行命令。

两个命令中一个可转后台。模拟前台自然结束、后台完成或未知、显式停止、当前轮打断和重复补报机会。源码允许后台完成通知请求一次新的判断；它独立于原 Step 的收口。停止与自然退出相撞时源码也能认回已完成状态，这里用先发生的动作表示。跨 Host 重启后的文件和进程核对留给进程测试。

## 检查的性质

`BackgroundDoesNotBlockFollowUp` 只假设可执行续步会得到调度，后台可以一直运行。`BackgroundReportedOnce` 核对补报次数和身份，`BackgroundEventuallyReported` 在结果已知且投递弱公平时要求最终补报。`InterruptIsForegroundOnly` 限制前台打断目标，`StopIsNotInterrupt` 核对独立停止的结果。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 5`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 119 个状态，去重后 64 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，删除 `Interrupt` 的 `c \notin background` 条件，保留对存活进程的检查。用同一条命令运行，TLC 报告 `InterruptIsForegroundOnly`。后台交接、关闭续步、对已经后台化的进程发出前台打断，最短轨迹共 4 个状态。原模型复核运行通过。

## 日落条件

如果原调用终局和后台补报合并为同一生命周期，或移除后台交接能力，删除本模型。
