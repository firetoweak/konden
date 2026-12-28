# 最新会话与跨话题上传

本次同步从 `1b396de2` 起，删除收藏状态，保留跨话题附件与最新会话检查。创建新话题后的轮询取消见 [08](../08-FactProjection/README.md)。

## 范围与对应

- [App.tsx](../../web/src/App.tsx) 的 `addFiles` 和带截图的 `citeDocument` 都捕获开始上传时的草稿，见 `Upload`。`Complete(d)` 对应 `changeFiles` 按原键[保存附件](../../web/src/Attachments.tsx)，只在仍显示该草稿时更新待发区。每个话题用自己的标识代表一份文件。`OwnFiles` 核对存储归属，`VisibleDraft` 核对当前显示。
- `Locate` 和 `OpenLatest` 对应定位原文与 `openLatest`，在草稿切换完成后观察恢复结果。[对话投影](../../konden/assistant/attention.py) 只在用户发言时更新 `latest_user_topic`，经[分页接口](../../konden/assistant/conversation.py)返回。`LateReply` 对这些字段无影响。`LatestUserTopic` 用独立记录的最近用户话题核对跳转。
- `Send` 对应 `deliver` 从当前文件生成 `artifact_refs`、成功清空草稿且发言已投影。`OwnRequest` 检查请求里的每份文件。只建模发送前后稳定状态，不覆盖发送在途的导航、失败重试或投影尚未返回时的窗口。
- 两个已有发言的话题，初始 B 最新，可分别在途上传一份文件，允许任意次切换与回复。假定本地存储成功，无公平性假设。未建模首屏无发言、截图与批注的配对、文件内容、多文件部分失败、跨标签同步及渲染时序。另见[附件实测](../../.claude/skills/verify-konden/features/composer-attachments.md)。

## 复核

`python scripts/ci.py formal --model 13` 与 `$statechart` 通过，108 个不同状态，612 步。四项不变量均通过。

| 破坏 | 最短反例 | 性质 |
|---|---|---|
| 以当前话题保存，或总是刷新待发区 | B 上传 → 定位 A → B 上传完成 | 分别命中 `OwnFiles`、`VisibleDraft` |
| 发送时合并其他草稿的文件 | B 上传 → 完成 → 定位 A → 发送 | `OwnRequest` |
| 让旧回复改写最近话题 | 收到 A 的回复 → 点最新会话 | `LatestUserTopic` |

让助手回复也更新最近话题，[跨重启提醒回归](../../tests/assistant/test_session_reminders.py) 检出目标改变。还原后通过。若草稿不再跨话题保存或移除最新会话入口，删除相应检查。
