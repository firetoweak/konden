# 事件分身归档与发信

归档只关闭新来信入口。已经接纳的消息在发送方恢复时仍须返回成功，否则发送方可能误判失败而重发。

## 范围与源码对应

按[运行语义规约](../../docs/架构/运行语义规约.md)核对，从 `4cb0fde8` 到源码同步提交 `a424e8708e4e6dd60179b768b4a5b740cb50fc91`。运行 `python scripts/ci.py formal --model 11`。

- [SessionHost._deliver 与 archive_session](../../konden/assistant/host/session_host.py) 允许在地址初检后的附件复制期间归档。`StartCopy` 与 `Admit` 分开。最终地址检查与接纳共用投递锁，归档不能插入其中，故对归档合为一步。无附件时省去复制等待。
- `FinishWork` 表示分身已空闲且无待处理输入。`Archive` 包括在锁内核对这两个条件和[归档解绑](../../konden/assistant/host/event_workers.py)。`late` 只记录接纳当时是否已经归档。
- 目标 [Journal](../../konden/runtime/journal/sqlite.py) 提交与发送方确认分开。`LoseReceipt` 表示发送方未记录成功，[SessionTools.recover](../../konden/assistant/session_tools.py) 重入投递，`Recover` 沿原身份核对收件事实。

只跟踪一个已存在的直属事件分身、一封信、一次归档及一次接纳后丢回执。允许任意交错，无公平性假设。不证明最终恢复，不覆盖文件复制失败、接纳前崩溃、其他唤醒来源和工作分身创建。归档或跨会话回执协议移除时同步复核本模型。

## 检查与负对照

TLC 正向和还原后均有 14 个不同状态，无死锁。每次仅改一项，以下最短反例均由 statechart 复核。[归档交错回归](../../tests/events/test_external_adapters.py) 在隔离源码两次变异时分别失败，还原后通过。

| 性质 | 模型变异与后果 | 实现负对照 |
|---|---|---|
| NoLateSend | 删除 Admit 的未归档条件。开始复制、归档、接纳，已关闭的入口收到新信。 | 取消锁内的最终地址检查。暂停附件快照并归档，恢复复制后错误返回 MESSAGE_ACCEPTED。 |
| ReceiptSurvives | Recover 要求收到且未归档。复制、接纳、处理完毕、归档、丢回执、恢复，已接纳却报拒收。 | 恢复时先用 address 排除已归档收件人，原消息的成功回执无法找回。 |
