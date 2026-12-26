# 输入冻结、抢占与取消

源码同步提交：`ee8631f493b4b5cad7a9d83256469cfa498b0432`，`updated`。从 `67615b20` 核到 #467。#459 让普通外部事实按就绪情况合批。旧模型把所有输入一起冻结，无法发现普通输入提前进入判断。补入批次选择与前序工具结束，原抢占、取消和进展性质保留。

## 范围与对应

- [AgentRuntime](../../konden/runtime/runtime.py) 的 `_preempts` 识别主线新发言、紧急事实及叫停。`Arrive(i, TRUE)` 表示 [SqliteJournal.accept_delivery](../../konden/runtime/journal/sqlite.py) 在同一事务里接纳新事实并撤销旧领取。重复身份不改变状态。普通到达不撤销领取。叫停另有切断旧工作语义，见 [04](../04-ToolPairing/README.md)。
- [StateProjector.project](../../konden/runtime/state.py) 先选用户发言与紧急事实。没有这两类输入时，才合并不受前序在途命令阻塞的普通外部事实。`Ready` 同时供预检和 [cancel_turn](../../konden/runtime/runtime.py) 的空闲取消选择批次。`EligibleBatch` 在观察位置仍有效时独立核对预检选中的完整批次。
- `Finish` 代表一条早于所有输入的在途命令结束，日志位置随之推进。这里只检查所有普通事实共用一个阻塞条件的情形，未模拟分别有不同前序命令的输入、工具结果续步或多次派发。
- `Prepare` 预检，`Validate` 核对位置并冻结输入，`Acquire` 领取。非抢占输入可在冻结后到达。SQL 领取时间不能代替冻结位置。若抢占发生在领取前，`advance` 登记决策后复查并释放过期领取，模型合并为 `Discard`。
- [StepRunner.commit](../../konden/runtime/step.py) 和 Journal 消费事务对应 `Commit`。取消先提交则原批不能再提交，决策先提交则只关闭对应续步。进程间取消通知只影响响应速度。

两个输入、两个执行者、至多一次取消和一次失败回滚。检查不重复消费、不吞输入、冻结位置正确、抢占后不得旧提交、取消和提交互斥及有效领取唯一。`EventuallyProgress` 和 `CancellationSettles` 假定 `Work` 弱公平。未建模来源鉴权、跨进程续租和供应商取消时延。

## 复核

`python scripts/ci.py formal --model 2` 与 `$statechart` 检查通过，14,847 个不同状态。正例超过 500 状态绘图上限。

让普通事实混入优先批次、跳过前序等待、一次只取一条就绪普通事实，分别在 3、2、4 步内触发 `EligibleBatch`。隔离源码破坏对应分支，[批次回归](../../tests/runtime/test_user_input_batch.py) 观察到错误的触发集合或工具尚未结束就提前判断，还原后通过。

分别保留旧领取、跳过预检位置比较、允许提交已取消的输入，触发 `NoPreemptedCommit`、`NoStaleDecision`、`CancelCommitExclusive` 与 `NoSwallowedInput`。隔离源码跳过插入时撤销领取，[跨进程通知前的抢占回归](../../tests/assistant/test_main_session.py) 捕获旧判断提交，还原后通过。另见[冻结边界](../../tests/runtime/test_boundary_slice.py)和[批次竞争](../../tests/runtime/test_user_input_batch.py)。

不再争用冻结批次或下层完整覆盖消费与取消交错时删除。
