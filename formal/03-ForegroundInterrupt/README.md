# 前台打断与终态竞争

> 指向旧版本的链接仅供追溯。旧 Host、团队通信和 Web 应用已移除，相关验证结果只适用于旧版本。

## 维护基线

源码同步提交：`60fd0ceab1085f4f6d849db0469a910dee5941cd`。2026-12-13 复核为 `in sync`。从 `d64d2849` 核对至本次基线，已读相关提交 `d1b323c3`、`28acb485`、`e3e7a3d1`、`6161751a`、`f7663c3b`、`b26ddb98`、`d3a04178`、`a89a1ac2`、`61566d4c`、`6d29f6e2`、`c0e416ca`、`60fd0cea`。

创建进程改经 [start_owned_process](../../konden/execution/owned_process.py)，仍在 `CommandManager.execute` 与暂停共用的锁内完成。按需加载未改变前台暂停、关闭、禁启和停止顺序。进程树归属未建模。

统一 TLC 和 `$statechart` 通过，486 个去重状态。绕过暂停或停止确认分别触发 `NoLateStart`、`InterruptOrdering`。删除 `resume_launches` 对旧身份的禁启，工作区查询受阻的进程回归观察到关闭后的 PID。还原后同一回归通过。

此前在 `34981acdeb69db2483ffb0f332ef114f318b7813` 发现：Runtime 关闭续步不等于 Host 禁止启动，排队命令仍可在停止 IPC 到达前获得 PID。旧模型的 `~closed` 启动条件遗漏了这一交错。Host／Port 路径由 `0ccef5d8f215ed1ec1e43f8ebfa0672039f42dcd` 引入，更早的本地路径 `6562440cf82f057c717b3576514cd0e4d4a74893` 也先启动再观察中断；不是最近呈现改动造成的回归。原审计证据保留在任务 `.tools/formal-source-sync/03/`。

## 实现与范围

`SealLaunches` 对应 [CommandManager.pause_launches](../../konden/execution/processes.py) 与启动共用的锁：已经进入的进程创建必须完成，随后暂停该会话的新启动。暂停等待发生在锁外，其他会话仍可启动。[WorkerCommandPort](../../konden/assistant/host/command_port.py) 收到确认后，[SessionScheduler.cancel_turn](../../konden/assistant/runner.py) 才调用 Runtime 提交关闭续步，再发出停止信号。恢复启动时，Host 把原前台命令身份加入现有禁启集合后释放暂停；之后到达的旧请求直接得到无 PID 的停止结果，新一轮的新身份可以执行。

模型的 `sealed` 表示本 Step 原有身份已经暂停或永久禁启；释放会话暂停没有重新开放这些身份，因此不能把它直接替换成短暂的暂停标志。[CommandInterrupts](../../konden/tools/builtin/command_interrupts.py) 通过窄 [执行端口](../../konden/execution/api.py) 协调，[装配](../../konden/assistant/assembly.py) 和 [Host 路由](../../konden/assistant/host/commands.py) 连接两端，Runtime 不接管进程状态。[Worker 退出清理](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/konden/assistant/host/supervisor.py) 先取消并等待旧 IPC 请求，再解除该会话暂停；这一路径由真实进程回归验证，未纳入本有限模型。

`CloseContinuation` 关闭续步；`Terminate` 对已退出、运行中或尚未启动的同一命令确认停止；`RecordInterrupted` 才登记语义上的未知。`Exit` 与 `RecordNatural` 分开，允许自然退出与中断回执竞争同一终态。停止失败保留未解决状态，未知异常继续上抛；屏障解除与原操作同时失败时保留两项错误。后台交接后命令已离开当前前台集合，其独立生命周期见 [05 后台交接](../05-BackgroundReport/README.md)。

范围为一个 Step、两个前台命令和一次打断，允许终止失败；身份唯一映射到尝试。模型不描述进程树、平台信号、部分输出、跨会话或 Worker 崩溃的全部交错。源码工具回执的 `OutcomeStatus.SUCCEEDED` 不代表外部操作成功，其中 `COMMAND_INTERRUPTED` 的 `ok=None` 表示结果未知。这里只检查安全性质，没有增加公平性或完成时间保证。

## 检查的性质

`InterruptOrdering` 核对登记时已经关闭续步并确认终止；`SingleTerminalPerIdentity` 限制自然结束与打断只接纳一个终局；`InterruptionIsUnknown` 保留未知含义；`ProcessExitBeforeRecord` 按原身份核对退出证据和启动次数；`NoLateStart` 要求每次实际启动时续步尚未关闭。五项性质均保持原定义。

## 实测与变异复核

统一命令 `python scripts/ci.py formal --model 3` 通过：719 个生成状态、486 个去重状态。`$statechart` 确认全部五项性质，本次生成 5 个图状态、4 条箭头；同一图状态内的 476 个转换被合并，包含关闭前的启动、自然结束及部分终局登记，不表示这些动作消失。

在独立副本删除 `Launch` 的 `~sealed` 条件，`NoLateStart` 给出暂停、关闭、旧命令启动的 3 步反例。指定变异把 `RecordInterrupted` 的停止确认换成仅检查关闭，`InterruptOrdering` 同样在 3 步后失败。两次均运行相同统一入口并取得 `$statechart` 最短路径，恢复原模型后通过。

[跨进程回归](https://github.com/firetoweak/konden/blob/23338c848f0673c6abb456223153bb7fe2500731/tests/execution/test_command_recovery_process.py) 使用真实 Worker、PipePeer、SQLite 和 Windows 进程：分别阻塞 Host 工作区查询、进程创建，独立延迟停止 IPC，验证关闭后排队旧命令无 PID、在途创建先于关闭收口、下一轮新身份仍可执行。隔离源码删除恢复启动时的旧身份禁启，前一种回归捕获关闭后的实际 PID；恢复后两种场景通过。

[进程归属回归](../../tests/execution/test_host_process_process.py) 还核对暂停不阻塞其他会话、Worker 退出解除暂停，以及既有后台工作跨 Worker 退出继续存活。原始日志、变异补丁和状态图在任务 `.tools/fix322-323/03/`。本地实跑 Windows；浏览器、真实供应商和其他平台不由这些回归证明，跨平台结果以 PR CI 为准。

## 日落条件

如果前台打断被移除，或同一执行层已经共同验证关闭续步、终止确认和 Journal 终局的顺序，删除本模型。
