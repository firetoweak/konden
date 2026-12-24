# 收件箱接纳与恢复

源码同步提交：本次改动移除了 `PendingInboxStore` 对前端的暴露与 `dismiss` 路径，同步从模型中移除 `Dismiss` 与 `DismissalFinal`。

## 范围与对应

- `external` 区分两类投递。[EventIngress.deliver_pending](../../konden/events/ingress.py) 的 Push 和后台循环共用消费锁。`ReadPending` 取件，`Complete` 确认上游，`LoseReceipt` 丢失在途调用而保留持久记录。普通发信只有一个发送者。`OneConsumer` 检查并发消费。
- [SessionHost.deliver](../../konden/assistant/host/session_host.py) 对外部事件总是先 `Defer`，门控开放时可立即冻结。`DirectCommit` 仅用于可直达的普通消息。重试时核对[接纳记录](../../konden/assistant/host/inbox.py)和 [Journal 回执](../../konden/runtime/journal/sqlite.py)，`ReuseReceipt` 不重新投递。`EventViaInbox` 和 `OneRoute` 检查入箱路径与互斥。
- `Publish` 与 `MarkDelivered` 分开，中断后沿用冻结身份。`StablePublication` 要求补投不产生第二个身份。单条及普通分身来信保留原身份，多条可折叠外部事件使用批次身份。

跟踪一个投递和可选的合批伙伴，允许反复中断。假定 Journal 按身份幂等。无公平性假设，检查死锁，不保证最终送达。未模拟正文截断、多目标并行、键编码、静默时长、等待上限、送达方式的选择或存储损坏。

## 复核

待运行 `python scripts/ci.py formal --model 10` 更新状态数与复核结果。

消费入口或冻结协议移除时删除失效部分。
