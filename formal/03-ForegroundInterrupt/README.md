# 前台打断与终态竞争

## 维护基线

源码同步提交：`34981acdeb69db2483ffb0f332ef114f318b7813`。首次维护起点：`2727da792ccc38c72929dfff272528ec686bd7b7`。2026-11-29 按[项目验证技能](../../.agents/skills/verify-konden-formal/SKILL.md)复核，结论为 **`updated + bug`**：旧模型通过，但把 Runtime 关闭续步误作 Host 启动屏障；按源码修正后，原有 `NoLateStart` 失败。性质、范围和配置没有削弱。

缺陷及完成条件跟踪于 [#323](https://github.com/firetoweak/konden/issues/323)，本条源码同步记录不表示该保证已通过。

已读 `dc7bdd65`、`5cbfef9f` 对原覆盖路径的变更，并跟踪装配、端口、Host 路由及 Journal 终局写入。该窗口早于本次历史区间：当前 Host／Port 路径由 `0ccef5d8f215ed1ec1e43f8ebfa0672039f42dcd` 引入，更早的本地路径 `6562440cf82f057c717b3576514cd0e4d4a74893` 也先启动再观察中断。首次模型已经漏掉这个交错，不能归因于最近的授权删除或控制提案改动。

## 实现与范围

`CloseContinuation` 关闭续步，`Terminate` 对已退出、正在运行或尚未启动的同一命令完成终止核对，`RecordInterrupted` 才记录语义上的未知。`Exit` 与 `RecordNatural` 分开，允许自然退出证据与中断回执争同一终态。对应 [SessionScheduler.cancel_turn](../../konden/assistant/runner.py)、[CommandInterrupts](../../konden/tools/builtin/command_interrupts.py) 和 [CommandManager](../../konden/execution/processes.py)。

`Launch` 指实际进入 Host 进程启动端，不能合并成 Worker 预先提交启动意图。路径还经过 [with_command_interrupts](../../konden/assistant/decision.py)、[WorkerCommandPort.run](../../konden/assistant/host/command_port.py) 和 [CommandHost.route](../../konden/assistant/host/commands.py)。Runtime 先提交关闭事实再置 Worker 中断事件；Host 在工作区查询后才调用 `execute`。启动和 `interrupt` 共用 CommandManager 锁，但只检查 Host 已受理的同身份停止。因此 `Launch` 的旧 `~closed` 改为 `c \notin stops`，如实保留关闭后、停止确认前的启动机会。

一个 Step 配两个前台命令，允许一次打断及终止失败。命令身份在此范围内唯一映射到尝试。源码把已取得的中断工具回执装入 `OutcomeStatus.SUCCEEDED`，其中 `COMMAND_INTERRUPTED` 才表示外部操作的结果未知。模型记录的是后者。进程树、信号送达和部分输出内容须用平台测试验证。

## 检查的性质

`InterruptOrdering` 核对结果登记时已经关闭续步并确认终止。`SingleTerminalPerIdentity` 约束自然结束与打断只接纳一个终局，`InterruptionIsUnknown` 检查其含义。`ProcessExitBeforeRecord` 按原身份接纳退出证据并检查启动次数，`NoLateStart` 检查每次实际启动时续步尚未关闭。终止失败可以留下尚未解决的命令。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 3`。维护前原模型与 `$statechart` 通过，664 个生成状态、459 个去重状态。对应修正后，统一 TLC 报 `NoLateStart`；`$statechart` 探索 1,141 个状态，最短反例为关闭续步后启动原已排队命令，其他四条性质通过。图受 500 状态预算限制，只画反例路径。

实现重放使用现行 `CommandHost.route` 的 `_git_workspace` 等待点及独立中断 IPC 的交付顺序。进入 `CommandManager.execute` 前已读到 SQLite 关闭事实且 Worker 停止事件已置位，但 Host 还未收到停止；随后产生实际 PID。相同场景让 Host 先接纳停止，则无 PID。两条路径取消最终均完成、进程均停止。这证实旧 README 的“实际启动时续步尚未关闭”不成立，影响是取消进行中仍可能发生额外副作用；**没有证明取消返回后还会新启动或漏停，也未观测具体文件副作用**。[运行时打断约定](../../docs/架构/运行/Runtime.md)要求派发与终止收口，不能让排队命令在打断后开始；在明确改变这项保证之前保留失败。

在维护前模型的临时副本中，把 `RecordInterrupted` 的 `c \in stops` 改成 `closed`，允许关闭续步后立即登记中断。用同一条命令运行，TLC 报告 `InterruptOrdering`。初态、关闭续步、登记中断共 3 个状态，记录出现时没有终止确认。清除该变异后旧描述通过；按源码修正后的正式模型仍保留上述 `NoLateStart` 失败。

隔离源码把 `COMMAND_INTERRUPTED` 的 `ok=None` 改为 `True`，现有命令中断回归捕获错误成功语义。恢复后中断与等待两个文件共 7 项通过，另有真实 Windows 进程归属回归通过；这些绿测未保护上述 Runtime 到 Host 的启动窗口。原始日志、代码级调度复现、负对照和图在任务 `.tools/formal-source-sync/03/`；未实跑 Web 和跨进程 PipePeer，不能当作 UI 或跨平台 E2E。产品修复另行处理，本次只修验证描述。

## 日落条件

如果前台打断被移除，或同一执行层已经共同验证关闭续步、终止确认和 Journal 终局的顺序，删除本模型。
