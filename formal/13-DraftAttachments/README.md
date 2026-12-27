# 最新会话与跨话题上传

源码同步提交：`34646fa011d3c151d2edd7c14b3328643e63e125`，`in sync`。从 `ee8631f4` 核到 #475。#471 的听写发送和 #475 的批注截图沿用当前草稿的附件列表。创建新话题后的轮询取消见 [08](../08-FactProjection/README.md)。

## 范围与对应

- [App.tsx](../../web/src/App.tsx) 的 `addFiles` 和带截图的 `citeDocument` 都捕获开始上传时的草稿，见 `Upload`。`Complete(d)` 对应 `changeFiles` 按原键[保存附件](../../web/src/Attachments.tsx)，只在仍显示该草稿时更新待发区。每个话题用自己的标识代表一份文件。`OwnFiles` 核对存储归属，`VisibleDraft` 核对当前显示。
- `Locate` 和 `OpenLatest` 对应定位原文与 `openLatest`，在草稿切换完成后观察恢复结果。`Unmark` 移除 B 的书签。[对话投影](../../konden/assistant/attention.py) 只在用户发言时更新 `latest_user_topic`，经[分页接口](../../konden/assistant/conversation.py)返回。`LateReply` 对这些字段无影响。`LatestUserTopic` 用独立记录的最近用户话题核对跳转。
- `Send` 对应 `deliver` 从当前文件生成 `artifact_refs`、成功清空草稿且发言已投影。`OwnRequest` 检查请求里的每份文件。只建模发送前后稳定状态，不覆盖发送在途的导航、失败重试或投影尚未返回时的窗口。
- 两个已有发言的话题，初始 B 最新，可分别在途上传一份文件，允许任意次切换与回复。假定本地存储成功，无公平性假设。未建模首屏无发言、截图与批注的配对、文件内容、多文件部分失败、跨标签同步及渲染时序。另见[附件实测](../../.claude/skills/verify-konden/features/composer-attachments.md)。

## 复核

`python scripts/ci.py formal --model 13` 与 `$statechart` 通过，216 个不同状态。图按当前话题、在途和可见附件、最近话题、书签数合并为 48 个节点，省略标签未变的 570 步。

| 破坏 | 最短反例 | 性质 |
|---|---|---|
| 以当前话题保存，或总是刷新待发区 | B 上传 → 定位 A → B 上传完成 | 分别命中 `OwnFiles`、`VisibleDraft` |
| 发送时合并其他草稿的文件 | B 上传 → 完成 → 定位 A → 发送 | `OwnRequest` |
| 退回到书签首项，或让旧回复改写最近话题 | 移除 B 书签或收到 A 的回复 → 点最新会话 | `LatestUserTopic` |

隔离源码分别写错草稿键、移除当前草稿判断、发送时取最后上传的文件、按书签选最新话题，[前端回归](../../web/tests/attention.test.tsx) 检出附件丢失、串入待发区、误带文件或跳转错误。让助手回复也更新最近话题，[跨重启提醒回归](../../tests/assistant/test_session_reminders.py) 检出目标改变。还原后通过。若草稿不再跨话题保存或移除最新会话入口，删除相应检查。
