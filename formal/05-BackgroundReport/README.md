# 后台交接与补报

源码同步提交：`64cdb073eb4cbe7c3fc626493d27a04d0848b359`，`in sync`。从 `1b3da6c3` 核对 `9d60e0ae` 和 `64cdb073`。重启后没有退出记录的补报按未知展示。保留后台身份、投递一次及父级叫停后不请求决策的规则未变。模型不验证提示文本和退出证据。

## 范围与对应

- [WorkerCommandPort.run](../../konden/assistant/host/command_port.py) 只打断在途的前台等待。`Handoff` 交还后台身份，`Follow` 不必等待进程最终退出。`Interrupt` 与 `StopBackground` 分别打断前台和停止指定后台进程。
- [CommandHost._deliver](../../konden/assistant/host/commands.py) 等 [Journal 中的后台身份](../../konden/assistant/commands.py) 和进程结果。`ParentStop` 对应 [SessionHost._stop](../../konden/assistant/host/session_host.py) 的叫停切点，记录此前已有几次补报。`Report` 对应 `command_finished` 在投递锁内按原操作判断叫停与否，只有切点以后的旧工作补报不请求决策。`ReportRespectsStop` 检查两种顺序。
- 一条前台命令、一个可转后台的命令。检查原轮可继续、补报唯一、前台不误停后台、显式停止结果和叫停后的唤醒。`Follow` 和 `Report` 弱公平，最终补报以已有终局、投递可推进为前提。未穷尽进程创建、丢回执、跨会话传播及 ACP 外派。

## 复核

`python scripts/ci.py formal --model 5` 与 `$statechart` 检查通过，114 个不同状态。

允许 `Interrupt` 选中后台命中 `InterruptIsForegroundOnly`，让所有补报都唤醒命中 `ReportRespectsStop`。隔离源码反转前台在途判断，或让已叫停的补报请求决策，[进程回归](../../tests/assistant/test_session_commands_process.py) 分别观察到提前停止和错误唤醒标志。在 Windows 短临时目录还原后通过。

原调用终局与补报不再分开或后台交接被移除时删除。
