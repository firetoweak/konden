# 外部事件收件箱接纳与恢复

源码同步提交：`ee8631f493b4b5cad7a9d83256469cfa498b0432`，`in sync`。从模型上次修改的 `83ef343c` 核到 #467。#462 移除了内置事件适配器。外部事件仍经 [PendingInboxStore](../../konden/assistant/host/inbox.py) 接纳，主线和长期分身共用入箱、折叠与恢复协议。内部协作不经过这里。

## 范围与对应

- [EventIngress.deliver_pending](../../konden/events/ingress.py) 的 Push 和后台循环共用消费锁。`ReadPending` 取件，`Complete` 确认上游，`LoseReceipt` 丢失在途调用而保留持久记录。`OneConsumer` 检查并发消费。
- [SessionHost.deliver_event](../../konden/assistant/host/session_host.py) 对所有外部事件总是先 `Accept` 入 [PendingInboxStore](../../konden/assistant/host/inbox.py)，目标空闲或经用户确认本人账号时立刻冻结并发布，忙碌时暂存并在空闲后按来源折叠。重试时核对入箱记录并 `ReuseReceipt`，不重复接纳。`CompleteAfterAccept` 检查上游确认前必须已入箱。
- `Publish` 与 `MarkDelivered` 分开，中断后沿用冻结身份。`DeliveredImpliesPublished` 检查先落目标 Journal 再标记已投递，`StablePublication` 要求补投不产生第二个身份。

跟踪一个外部事件投递和可选的合批伙伴，允许反复中断。假定 Journal 按身份幂等。无公平性假设，检查死锁，不保证最终送达。未模拟正文截断、多目标并行、键编码、`worker_busy` 切换时机、送达方式的选择或存储损坏。

## 复核

`python scripts/ci.py formal --model 10` 与 `$statechart` 通过，45 个不同状态，无死锁。图把同一入箱阶段、收取和确认状态的节点合并成 14 个，省略了不改变这些标签的 28 步。

隔离源码跳过已封批记录的复用，[收件箱回归](../../tests/assistant/test_inbox.py) 检出补投的批次身份改变，还原后通过。

在独立临时副本中分别允许并发取件、未入箱即确认完成、未写 Journal 即标记已投递、补投时换批次号，4 项模型负对照依次命中 `OneConsumer`、`CompleteAfterAccept`、`DeliveredImpliesPublished`、`StablePublication`（exit 12）。

消费入口或冻结协议移除时删除失效部分。
