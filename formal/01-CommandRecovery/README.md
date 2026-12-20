# 命令执行与接管

源码同步提交：`64cdb073eb4cbe7c3fc626493d27a04d0848b359`，`in sync`。从 `1b3da6c3` 核对 `9d60e0ae` 和 `64cdb073`。接管仍按原尝试整批标为未知。明确拒绝交付是有证据的终局，与失联后的未知不同。是否继续判断由 [04](../04-ToolPairing/README.md) 检查。

## 范围与对应

- [Dispatcher](../../konden/runtime/dispatcher.py) 先在 [Journal](../../konden/runtime/journal/sqlite.py) 登记尝试，再执行命令。`Dispatch` 只启动一次，`Observe` 取得证据，`Complete` 按尝试身份提交结果。
- [Worker.watch](../../konden/assistant/host/supervisor.py) 等到旧进程退出才释放身份，模型用 `Crash` 表示这个切点。[SessionHost](../../konden/assistant/host/session_host.py) 启动和恢复 Worker 时调用 `prepare_recovery`。`Takeover` 按原启动顺序，在同一事务中把全部未收口尝试标为未知。旧模型逐条标记，允许了事务内部不可见的交错。
- 两条命令、两代执行者、至多一次旧进程故障和一次接管。接管以旧进程退出为前提。Step 领取过期不会触发接管，也不授权其他进程提交尝试结果。代次抽象宿主独占，Attempt 表本身不校验进程代次。未建模操作系统隔离及领域随后补交的确定回执。

`TakeoverSettlesBatch` 检查接管后没有遗漏。`SingleWriter`、`NoDuplicateAttempt`、`NoDoubleTerminal`、`UnknownStaysUnknown` 和 `NoBlindRetry` 检查写权、唯一性和证据。`EventuallyResolved` 依赖有限故障及 `Progress` 弱公平，未知也是一种收口。

## 复核

`python scripts/ci.py formal --model 1` 与 `$statechart` 检查通过，497 个不同状态。

分别跳过整批标记、把未知写成失败、允许旧代提交、允许接管后重派一次，命中 `TakeoverSettlesBatch` 与 `EventuallyResolved`、`UnknownStaysUnknown`、`SingleWriter`、`NoDuplicateAttempt` 与 `NoBlindRetry`。隔离源码跳过 `prepare_recovery` 中未完成尝试的登记，[接管回归](../../tests/runtime/test_worker_recovery.py) 检出缺少失联事实，还原后通过。

日落条件为命令尝试与接管机制移除，或同一层已可执行地覆盖接管、失权和未知结果。
