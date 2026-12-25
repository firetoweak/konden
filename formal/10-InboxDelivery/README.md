# 外部事件收件箱接纳与恢复

源码同步提交：待合入提交（相对基线 `89f69eca` 更新），`updated`。本次移除静默窗口（`WakeGate`）与普通内部协作的入箱双轨，[PendingInboxStore](../../konden/assistant/host/inbox.py) 专职承接外部事件（`event.received`），主线与长期分身共用同一套入箱、折叠与恢复协议。

## 范围与对应

- [EventIngress.deliver_pending](../../konden/events/ingress.py) 的 Push 和后台循环共用消费锁。`ReadPending` 取件，`Complete` 确认上游，`LoseReceipt` 丢失在途调用而保留持久记录。`OneConsumer` 检查并发消费。
- [SessionHost.deliver_event](../../konden/assistant/host/session_host.py) 对所有外部事件总是先 `Accept` 入 [PendingInboxStore](../../konden/assistant/host/inbox.py)，目标空闲或经用户确认本人账号时立刻冻结并发布，忙碌时暂存并在空闲后按来源折叠。重试时核对入箱记录并 `ReuseReceipt`，不重复接纳。`CompleteAfterAccept` 检查上游确认前必须已入箱。
- `Publish` 与 `MarkDelivered` 分开，中断后沿用冻结身份。`DeliveredImpliesPublished` 检查先落目标 Journal 再标记已投递，`StablePublication` 要求补投不产生第二个身份。

跟踪一个外部事件投递和可选的合批伙伴，允许反复中断。假定 Journal 按身份幂等。无公平性假设，检查死锁，不保证最终送达。未模拟正文截断、多目标并行、键编码、`worker_busy` 切换时机、送达方式的选择或存储损坏。

## 复核

`python scripts/ci.py formal --model 10` 通过（Temurin JDK 21.0.13.1，TLC 2.19），127 个生成状态、45 个不同状态、深度 8、无死锁；`python scripts/ci.py formal --model 11` 通过（2,672 个不同状态）。本机未安装 `$statechart`（`pstack`），状态图解读部分标记为 `blocked`。

在独立临时副本中分别允许并发取件、未入箱即确认完成、未写 Journal 即标记已投递、补投时换批次号，4 项模型负对照依次命中 `OneConsumer`、`CompleteAfterAccept`、`DeliveredImpliesPublished`、`StablePublication`（exit 12）。

消费入口或冻结协议移除时删除失效部分。
