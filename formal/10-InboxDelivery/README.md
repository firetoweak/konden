# 收件箱接纳与恢复

源码同步提交：`6be2c01195c78ffa59c7d428a8e7fc4aa16fa1fe`，`in sync`。从 `1b3da6c3` 核对至 `6be2c011` 及本次送达方式改动。订阅可让外部事件立即送达或打断判断，但仍先入箱，再按冻结身份提交。普通投递新增等待上限，复用原有到期放行。接纳、冻结和补投的规则未变。

## 范围与对应

- `external` 区分两类投递。[EventIngress.deliver_pending](../../konden/events/ingress.py) 的 Push 和后台循环共用消费锁。`ReadPending` 取件，`Complete` 确认上游，`LoseReceipt` 丢失在途调用而保留持久记录。普通发信只有一个发送者。`OneConsumer` 检查并发消费。
- [SessionHost.deliver](../../konden/assistant/host/session_host.py) 对外部事件总是先 `Defer`，门控开放时可立即冻结。`DirectCommit` 仅用于可直达的普通消息。重试时核对[接纳记录](../../konden/assistant/host/inbox.py)和 [Journal 回执](../../konden/runtime/journal/sqlite.py)，`ReuseReceipt` 不重新投递。`EventViaInbox`、`OneRoute` 和 `DismissalFinal` 检查入箱路径、互斥及忽略不可逆。
- `Dismiss` 和 `Seal` 竞争同一待看项。`Publish` 与 `MarkDelivered` 分开，中断后沿用冻结身份。`StablePublication` 要求补投不产生第二个身份。单条及普通分身来信保留原身份，多条可折叠外部事件使用批次身份。

跟踪一个投递和可选的合批伙伴，允许反复中断。假定 Journal 按身份幂等。无公平性假设，检查死锁，不保证最终送达。未模拟正文截断、多目标并行、键编码、静默时长、等待上限、送达方式的选择或存储损坏。

## 复核

`python scripts/ci.py formal --model 10` 与 `$statechart` 检查通过，77 个不同状态。

分别允许并发取件、入箱时忽略直写回执、外部事件直写、冻结已忽略项、补投时换批次号，对应命中 `OneConsumer`、`OneRoute`、`EventViaInbox`、`DismissalFinal`、`StablePublication`。

隔离源码将消费锁改为每次新建，[并发 Push](../../tests/events/test_external_adapters.py) 收到重复项。查询回执时排除已忽略项、重开已冻结批次时换号，[收件箱回归](../../tests/assistant/test_inbox.py) 分别发现消息复活和批次身份变化。还原后通过。

消费入口或冻结协议移除时删除失效部分。
