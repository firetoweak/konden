# 并行结果收口与调用配对

源码同步提交：`1b3da6c3d7a9ad65ae32788f92beaee3bb62b38f`，`in sync`。从 `03b199a0` 核对 `574bedcc`、`31ea4a8c`、`572b6cd1`、`bbb981c5`、`79a0f928`、`59716c32` 和 `1b3da6c3`。输入优先级、历史查询和上下文组织改变，本组收口判据不变。

## 范围与对应

[StateProjector](../../konden/runtime/state.py) 按原决策的观察位置和续步归属判断是否需要再决策。`DispatchGroup` 发出三个调用，其中两个要求续步。`Output` 保留部分输出，`Receive` 按身份接纳成功、失败或未知，最后一个相关结果才有续步权。`Stop` 对应父级叫停的事实，之后仍登记结果但不再为旧工作续步。

`OneFollowUpPerGroup`、`NoWakeForIrrelevant`、`WakeAfterGroup` 和 `NoWakeAfterStop` 约束本组独立引起的续步。`NoPartialAsTerminal` 和 `EveryCallPaired` 检查终局来源、调用配对和最终收齐，后者以 `Settle` 弱公平为前提。

[上下文投影](../../konden/assistant/context/projection.py) 为未返回调用保留占位。模型只抽象一次观察时的配对，不验证跨多轮的冻结前缀或迟到结果显示位置，也不涵盖外部输入抢占、递归叫停传播与重启。

## 复核

`python scripts/ci.py formal --model 4` 与 `$statechart` 检查通过，5,057 个不同状态。正例超过 500 状态绘图上限。

删除 `Receive` 的叫停检查命中 `NoWakeAfterStop`。让每个相关结果都触发续步命中 `OneFollowUpPerGroup`。隔离源码移除 `_requires_decision` 的叫停位置判断，[迟到结果回归](../../tests/runtime/test_semantic_slice.py) 发现等待中的会话重新可运行，还原后通过。

当并行收口移除，或协议层已同时覆盖配对和成组触发时删除。
