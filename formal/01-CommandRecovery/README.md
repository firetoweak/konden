# 命令执行与接管

## 维护基线

源码同步提交：`d64d2849bb1827d39103562ec2339b8f35effb5c`。首次维护起点：`dc7bdd6544f9dabda836bdccf8a880ad64ebefab`。2026-11-29 按[项目验证技能](../../.agents/skills/verify-konden-formal/SKILL.md)复核，结论为 `in sync`。已读 `3fae2f87`、`5cbfef9f`：前者删除终端活动通知，后者新增控制提案的领域恢复入口；未改变通用尝试唯一性、接管和未知语义。模型与配置未改。

原始及恢复后统一 TLC、`$statechart` 均通过，1,366 个去重状态。重复尝试、失权写入和把未知改成失败三条模型变异分别命中指定性质；隔离源码移除 SQL Step 提交的持有者核对后，现有接管回归捕获旧 lease 仍能提交。无变异恢复后 Worker 接管、持久化与终局竞争三个测试文件共 12 项、4 个子测试通过。原始记录在任务 `.tools/formal-source-sync/01/`。

本轮修复 #323 后复核：Host 启动暂停和旧身份禁启不改变唯一尝试、确定证据补交及 Worker 独占接管；退出清理仍先等待旧 IPC 收口再释放 Worker。原模型与配置保持不变，统一 TLC、`$statechart` 及真实 Worker 丢失接管回归通过。启动先后另由 [03 前台打断](../03-ForegroundInterrupt/README.md) 验证。

## 实现与范围

一个会话提交一组命令。`Dispatch` 追加尝试，`Observe` 表示执行者取得可核对的成功或失败证据，`Complete` 尝试把证据写入 Journal。接管与旧结果竞争，`MarkOrphan` 为旧执行者留下的尝试登记未知。事件种类与写入入口见 [Dispatcher](../../konden/runtime/dispatcher.py)、[SQLite Journal](../../konden/runtime/journal/sqlite.py) 和 [Worker 恢复入口](../../konden/assistant/host/worker.py)。

范围为两个命令、两个 Worker、一次接管。租约过期后旧执行者仍有提交机会，成功接管才换代。源码中的代次检查用于 Step claim，Attempt 终局按命令、尝试和派发事实核对；Host 先取得独占权并确认旧执行者离场。模型用代次围住两者，并逐条登记 orphan，实际 `prepare_recovery` 在一个事务中登记整批。这里没有验证操作系统的进程隔离，也没有覆盖领域以后补交确定结果的协议。

独占前提对应 [HostSupervisor.request 与生命周期回收](../../konden/assistant/host/supervisor.py)：每会话锁内只创建一个 Worker，旧进程 join、连接关闭和 workers 移除后才释放代次；`SingleWriter` 不能解释成 Attempt 表本身校验 Worker 代次。新加入的 [recover_control_attempts](../../konden/assistant/control.py) 从已提交提案重建同尝试的确定回执，不重新执行；它属于上述领域证据补交范围，未纳入本模型。所有 `start_attempt`、`record_attempt_fact`、`prepare_recovery` 写入入口均按这个区别复核。

## 检查的性质

`NoDuplicateAttempt`、`NoDoubleTerminal` 和 `SingleWriter` 检查每个命令的尝试数、每个尝试的结果数以及写入时的代次。`UnknownStaysUnknown` 要求确定结果有对应证据，`NoBlindRetry` 禁止在 orphan 之后再启动。`EventuallyResolved` 在有限命令、有限故障和启用动作最终获得执行的弱公平前提下，要求已开始的尝试最终得到结果或 orphan 标记。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 1`。Windows、Temurin 21.0.13.1+2、tla2tools 1.7.4、单个 TLC worker，生成 2,222 个状态，去重后 1,366 个。本轮返回码和耗时见任务原始记录。

在模型临时副本中，把 `Dispatch` 的 `~Started(c)` 改成 `(~Started(c) \/ (generation = 2 /\ Orphan(c)))`，让新 Worker 可以重派原命令。用同一条命令运行，TLC 报告 `NoDuplicateAttempt`。最短反例中，第一代启动命令，第二代接管、登记 orphan，随后为同一命令再次追加尝试，共 7 个状态。原模型复核运行通过。

同一命令还复核了两条变异。移除 `Complete` 的 `w = generation` 后，旧 Worker 在接管后写入，触发 `SingleWriter`。把 `MarkOrphan` 的未知值改成失败，触发 `UnknownStaysUnknown`。

## 日落条件

如果命令尝试与接管机制移除，或底层已把尝试唯一性、失权和未知结果的提交顺序一起纳入可执行验证，删除本模型。
