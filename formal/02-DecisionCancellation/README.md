# 输入冻结、抢占与取消

源码对应基线 `1699903f` 与本次统一可见改动。

## 范围与对应

- [AgentRuntime](../../konden/runtime/runtime.py) 的 `_preempts` 识别主线新发言、紧急事实及叫停。`Arrive(i, TRUE)` 表示 [SqliteJournal.accept_delivery](../../konden/runtime/journal/sqlite.py) 在同一事务里接纳新事实并撤销旧领取。重复身份不改变状态。普通到达不撤销领取。叫停另有切断旧工作语义，见 [04](../04-ToolPairing/README.md)。
- [StateProjector.project](../../konden/runtime/state.py) 选择唤醒判断的输入 `batch`。用户和紧急事实优先。冻结时所有待交付通知都进入 `visible`。未触发其他判断时，普通通知等在途工作结束后合批唤醒。空闲取消只选 `Ready`。
- `Finish` 代表一条早于所有输入的在途命令结束，日志位置随之推进。这里只检查所有普通事实共用一个阻塞条件的情形，未模拟分别有不同前序命令的输入、工具结果续步或多次派发。
- `Prepare` 预检，`Validate` 核对位置并冻结输入，`Acquire` 领取。非抢占输入可在冻结后到达。SQL 领取时间不能代替冻结位置。若抢占发生在领取前，`advance` 登记决策后复查并释放过期领取，模型合并为 `Discard`。
- [StepRunner.commit](../../konden/runtime/step.py) 和 Journal 在同一事务消费冻结的 `visible`。取消只覆盖 `batch`。旧领取被抢占后，新判断可能已经带上原通知，`Superseded` 结清旧取消请求，不关闭新判断的续步。

两个输入、两个执行者、至多一次取消和一次失败回滚。检查不重复消费、不吞输入、冻结位置正确、抢占后不得旧提交、取消和提交互斥及有效领取唯一。`EventuallyProgress` 和 `CancellationSettles` 假定 `Work` 弱公平。未建模来源鉴权、跨进程续租和供应商取消时延。

## 复核

`python scripts/ci.py formal --model 2` 与 `$statechart` 检查通过，14,975 个不同状态。正例超过 500 状态绘图上限。

将冻结可见集合缩成触发批次，普通通知到达、用户插话、预检三步触发 `EligibleBatch`。对应[批次回归](../../tests/runtime/test_user_input_batch.py)核对触发来源、通知可见性和取消后重新交付。

分别保留旧领取、跳过预检位置比较、允许提交已取消的输入，触发 `NoPreemptedCommit`、`NoStaleDecision`、`CancelCommitExclusive` 与 `NoSwallowedInput`。隔离源码跳过插入时撤销领取，[跨进程通知前的抢占回归](../../tests/assistant/test_main_session.py) 捕获旧判断提交，还原后通过。另见[冻结边界](../../tests/runtime/test_boundary_slice.py)和[批次竞争](../../tests/runtime/test_user_input_batch.py)。

不再争用冻结批次或下层完整覆盖消费与取消交错时删除。
