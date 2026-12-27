# 前台打断与终态竞争

源码同步提交：`34646fa011d3c151d2edd7c14b3328643e63e125`，`in sync`。从 `ee8631f4` 核到 #475。#474 只在命令描述中列出可用脚本工具。#472 移动了请求停止按钮，前台禁启、关闭续步、停止确认与结果登记的顺序未变。

## 范围与对应

[SessionScheduler.interrupt](../../konden/assistant/runner.py) 经 [CommandInterrupts](../../konden/tools/builtin/command_interrupts.py) 暂停启动，关闭续步，再通知在途命令。恢复启动时把旧身份交给 [WorkerCommandPort](../../konden/assistant/host/command_port.py)，[CommandManager](../../konden/execution/processes.py) 在创建进程的锁内核对禁启集合。`SealLaunches` 只约束本批旧身份。Web 的请求停止是一条发言，不能据此推断已经走到这里。

`Launch`、`Exit`、`Terminate` 和 `StopFailure` 分开。`RecordInterrupted` 等到停止确认才以未知结果收口，`RecordNatural` 需要退出证据。[Journal](../../konden/runtime/journal/sqlite.py) 按尝试接纳首个终局。检查 `NoLateStart`、`InterruptOrdering`、`SingleTerminalPerIdentity`、`InterruptionIsUnknown`、`ProcessExitBeforeRecord`。

两条前台命令，不假设公平性，允许停止失败。未验证进程树清理、信号时延或最终退出。后台交接另见 [05](../05-BackgroundReport/README.md)。

## 复核

`python scripts/ci.py formal --model 3` 与 `$statechart` 检查通过，486 个不同状态。

让 `Launch` 绕过暂停命中 `NoLateStart`，让 `RecordInterrupted` 只看续步关闭命中 `InterruptOrdering`。隔离源码将[打断结果](../../konden/tools/builtin/command_execution.py)从未知改成确定失败，[并行打断回归](../../tests/assistant/test_command_interrupt.py) 检出错误，还原后通过。终局竞争见[先到结果回归](../../tests/runtime/test_attempt_outcome_race.py)。

当打断被移除或执行层已共同验证禁启、停止确认和终局顺序时删除。
