# 后台交接与独立补报

## 维护基线

源码同步提交：`60fd0ceab1085f4f6d849db0469a910dee5941cd`。2026-12-13 复核为 `in sync`。从 `e3d65dfd` 核对至本次基线，已读相关提交 `28acb485`、`e3e7a3d1`、`6161751a`、`f7663c3b`、`d3a04178`、`a89a1ac2`、`61566d4c`、`60fd0cea`。

进程创建入口、子任务返回投影的导入及工具装配改变。`WorkerCommandPort.run` 仍只向在途前台请求转发打断，`CommandHost._deliver` 仍等交接落账后按后台身份补报。独立外派轮次不走这条路径。

统一 TLC 和 `$statechart` 通过，64 个去重状态。允许前台打断后台触发 `InterruptIsForegroundOnly`。隔离端口反转在途判断，显式停止和自然结束回归都观察到后台提前变为 `stopped`。还原后同一回归通过。

## 实现与范围

#332 的外部执行采用独立轮次，未复用后台命令生命周期，本模型不覆盖 ACP。删除旧 Codex 派单及其专属回归，不改变命令后台交接、显式停止和补报的声明范围。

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
