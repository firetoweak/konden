# 并行结果收口与调用配对

源码同步提交：`ee8631f493b4b5cad7a9d83256469cfa498b0432`，`in sync`。从 `67615b20` 核到 #467。#459 改了外部输入的选择，见 [02](../02-DecisionCancellation/README.md)。单组结果收齐、休息和叫停条件未变。跨组结果交错由 [11](../11-SingleContinuation/README.md) 检查。

## 范围与对应

[StepRunner](../../konden/runtime/step.py) 为每个调用记录是否需要根据结果继续判断。[交付工具](../../konden/assistant/delivery.py) 只在有明确证据表明未送达时返回 `REJECTED`。[StateProjector](../../konden/runtime/state.py) 通过 `_parallel_decision_group_closed` 判断相关结果是否收齐，`_requests_decision` 决定哪些结果可续步。状态归约沿原命令身份处理，判断是否重试仍由助手负责。

- `DispatchGroup` 发出三个调用，其中两个会影响下一次判断。`resting` 区分等待结果与同批休息。`Output` 保留部分输出，`Receive` 按调用身份接纳成功、失败、未知或明确拒绝。
- 相关结果收齐后，普通批次只续一步。已休息的批次需存在明确拒绝才有一次纠正机会。以最后一个符合条件的结果为依据，最后到达的也可能是不触发续步的成功回执。`Stop` 代表上级叫停，此后旧工作只记结果。
- `OneFollowUpPerGroup`、`NoWakeForIrrelevant`、`WakeAfterGroup`、`NoWakeAfterStop` 和 `RestNeedsRefusal` 约束这组调用引起的续步。`NoPartialAsTerminal`、`EveryCallPaired` 检查终局来源、占位与结果配对和最终收齐，最终收齐依赖 `Settle` 弱公平。

只建模一次观察时的一组调用，相关调用使用同一等待策略。无法解析的参数在交付前即被拒绝，单独要求纠正，不在本模型内。[上下文投影](../../konden/assistant/context/projection.py) 的跨轮冻结、迟到结果的显示位置、输入抢占、递归叫停与重启未建模。失联后的实现行为另见[接管回归](../../tests/runtime/test_worker_recovery.py)。

## 复核

`python scripts/ci.py formal --model 4` 与 `$statechart` 检查通过，20,562 个不同状态。正例超过 500 状态绘图上限。原来的 5,057 个状态没有覆盖同批休息时的拒绝分支。

- 去掉叫停检查命中 `NoWakeAfterStop`。提前续步命中 `OneFollowUpPerGroup` 和 `WakeAfterGroup`。禁止休息后纠正命中 `WakeAfterGroup`。将未知当作拒绝命中 `RestNeedsRefusal`。
- 在隔离源码分别去掉叫停检查、跳过结果收齐检查、忽略明确拒绝、把失联当拒绝。[并行回归](../../tests/runtime/test_semantic_slice.py)与[接管回归](../../tests/runtime/test_worker_recovery.py)分别检出叫停后仍唤醒、提前唤醒、漏掉纠正、休息后错误唤醒。提前唤醒用 `test_rejection_beside_rest_waits_for_the_last_result_before_one_correction` 在第二个结果释放前核对运行状态，单看最终调用次数可能漏报。还原后通过。[交互回归](../../tests/assistant/test_interactions.py)核对问题、消息和文件的拒绝回执及纠正次数。

当并行收口移除，或协议层已同时覆盖配对和成组触发时删除。
