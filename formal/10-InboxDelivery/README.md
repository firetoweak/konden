# 主线收件箱的接纳与恢复

同一条外部投递只能走一条接纳路径。否则主线可能先读到单条事件，再从汇总里读到同一事件，或再次看到已忽略的消息。

## 范围与源码对应

按[运行语义规约](../../docs/架构/运行语义规约.md)核对，从 `4cb0fde8` 到源码同步提交 `a424e8708e4e6dd60179b768b4a5b740cb50fc91`。运行 `python scripts/ci.py formal --model 10`。

- [EventIngress.deliver_pending](../../konden/events/ingress.py) 的 Push 和后台循环竞争同一条已落库的待投记录。`ReadPending` 表示取得锁后读取它，`Complete` 表示上游删除该记录。`LoseReceipt` 只清除在途调用，保留已提交的结果。
- [SessionHost.deliver](../../konden/assistant/host/session_host.py) 在静默窗外按原身份直写，窗内先查 [Journal 回执](../../konden/runtime/journal/sqlite.py) 再入箱。两次消费之间允许门控改变。对同一投递，消费锁排除了其他消费者在查询和写入之间提交，故将这一段合为 `Defer`。直写结果用布尔值表示，假定 Journal 对同一身份幂等。
- [PendingInboxStore](../../konden/assistant/host/inbox.py) 的忽略与冻结是两个互斥的事务。单条沿用原身份，多条沿用冻结的批次身份。`Publish` 与 `MarkDelivered` 分开，反复执行前者代表写入后、确认前中断并补投。入箱后的上游重试仍能找到原记录，包括已忽略的记录。

只跟踪一个普通事件，两名消费者，单条或与另一条可折叠事件合批。允许重复中断，不假设公平性，不证明最终送达。未模拟跨来源键的编码、正文、折叠上限、计时、多个宿主或存储损坏。消费入口或冻结协议移除时复核并删除失效部分。

## 检查与负对照

TLC 正向和还原后均有 57 个不同状态，无死锁。每次仅改一项，以下最短反例均由 statechart 复核。隔离源码变异分别被回归捕获，还原后通过。

| 性质 | 模型变异与后果 | 实现负对照 |
|---|---|---|
| OneConsumer | 删除 ReadPending 的空集合条件，两次取件即可并发消费。 | 让每次消费使用独立锁，[并发 Push 用例](../../tests/events/test_external_adapters.py) 收到 one、one、two。 |
| OneRoute | 允许 Defer 忽略 direct。取件、直写、中断、再取件、暂存，出现双重接纳。 | 跳过入箱前的 Journal 查询，[静默窗重投](../../tests/assistant/test_inbox.py) 再次入箱。 |
| StablePublication | 让第二次发布已提交的 folded 批次改用新身份。取件、暂存、冻结、提交、补投，产生两个身份。 | 让 seal_batch 重开时重新生成批次号。临时库放入两条外部事件，冻结后重开，比较两次 batch_to_facts 的投递身份，发现不一致。 |
