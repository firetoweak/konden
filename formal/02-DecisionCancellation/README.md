# 冻结批次、提交与取消

## 维护基线

源码同步提交：`38a7dde9af43239edab6efede271a8cc88098654`。2026-12-16 复核为 `updated`。主线新增用户消息抢占，普通投递仍可与冻结决策并行。

主线的 `Arrive(i, TRUE)` 对应 SQLite 接纳新消息并在同一事务撤销旧领取。重投无变化。若消息先于领取，Runtime 登记当前决策后核对新增输入并释放过期领取。模型把这段不能提交的短暂领取合并进 `Discard`，通过 `interrupt` 记录最近一次抢占位置。实现以 Journal 为准，无额外持久化位置。取消模型请求用于缩短等待，提交安全由事务保证。

`NoPreemptedCommit` 要求每次提交的冻结位置不早于当时最近一次抢占。统一 TLC 检查遍历 4,134 个去重状态，八项性质通过。`$statechart` 检查了全部规则，正例超出 500 状态绘图预算。负对照去掉抢占时的撤销，最短反例依次为输入、预检、冻结、领取、插话、旧提交。隔离源码移除同一撤销后，`test_new_input_preempts_but_replay_and_late_reply_cannot_change_the_decision` 捕获旧回复和新回复同时送达。恢复后通过。模型不保证供应商响应取消的速度。

## 实现与范围

`Prepare` 读取预检位置；`Validate` 对应 `AgentRuntime.advance` 比较该位置并构建冻结 `DecisionFrame`；`Acquire` 对应 `SqliteJournal.acquire_step` 检查输入未被消费、有效 claim 和租约。后者不再次比较 Journal 位置。`Commit` 对应 [StepRunner.commit](../../konden/runtime/step.py) 与 Journal 消费事务，原子消费整批。取消请求保存目标，若目标已经提交，`CloseContinuation` 只关闭对应 Step 的续步。入口实现在 [SessionScheduler](../../konden/assistant/runner.py)、[AgentRuntime](../../konden/runtime/runtime.py) 和 [Journal](../../konden/runtime/journal/sqlite.py)。

两个输入身份可以分别到达或合成一批，两个 Worker 竞争有效 claim，最多一次取消与一次失败回滚。源码对预检与开始推进之间的 Journal 位置做比较，提交时核对已领取的请求和输入消费。模型调用期间收到非抢占输入，当前 Step 仍可基于原冻结切面提交，后到输入保留给下一步。外部事实的优先级、跨进程续租和实际模型调用时长留给相应实现。

## 检查的性质

`AtMostOnceConsume`、`CancelCommitExclusive` 保证提交批次互不重复，取消与提交互斥。`NoStaleDecision` 对照预检和冻结时的位置（`seen = atValidation`），`NoConcurrentDecision` 限制有效 claim，`NoSwallowedInput` 对照原取消范围、待处理输入和已提交批次。`EventuallyProgress` 在回滚次数有界且调度弱公平时要求已到达输入最终获提交或明确取消。 `CancellationSettles` 还要求已定位到运行中决策的取消最终收口。

旧谓词是 `seen = atClaim`，把 SQL 领取误作冻结切点；修正依据是现行 `advance` 顺序、[冻结输入规约](../../docs/架构/运行/Runtime.md)以及 `test_boundary_slice.py`、`test_user_input_batch.py`。默认非抢占路径受控插入真实新消息的实现复现得到冻结位置 1、SQL 领取时位置 2：原批正常提交，后到输入仍 pending。这是修正观察点，保证“过期预检不得开始决策”不变。

## 实测与变异复核

在仓库根目录运行 `python scripts/ci.py formal --model 2`。2026-11-29 在 Windows、Java 21、tla2tools 1.7.4、单个 TLC worker 下，修正后生成 7,808 个状态，去重后 3,354 个；七条性质及 `$statechart` 均通过。旧模型原样运行的 1,212 个去重状态通过，仅作为维护前基线。

在模型临时副本中，删除 `Commit` 的 `f.batch \cap cancelled = {}` 条件，保留对已提交批次的检查。同一统一命令与 `$statechart` 命中 `CancelCommitExclusive`，输入到达、验证冻结、取消落账后又被提交。

另一次变异删除 `Validate` 的 `p.seen = Position`。预检后、验证冻结前到达新输入，旧预检仍被验证并提交，TLC 与图均命中 `NoStaleDecision`。这与验证后、SQL 领取前到达新输入的合法窗口不同。

隔离源码删除 `AgentRuntime.advance` 的过期位置拒绝条件，现有 `test_stale_advance_position_does_not_claim_or_consume_decision` 捕获本不应产生的 Step。恢复后边界切面、输入批次和取消三个测试文件共 16 项、4 个子测试通过，模型与图再次通过。原始日志、源码复现和两类变异补丁留任务 `.tools/formal-source-sync/02/`；TLC 不直接执行 Python，进程续租、外部模型时长和未列协议仍未形式化。

## 日落条件

如果决策和取消不再争用已冻结的批次，或消费与关闭续步的整组竞争已由更低层模型验证，删除本模型。
