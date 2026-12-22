# 外部事件订阅

在「设置」→「节律与计划」→「事件订阅」核对来源提示和现有订阅。对照 `GET /api/plans` 的 `sources` 和 `subscriptions`，分别记录来源就绪与订阅是否存在。邮箱需要 Agently CLI 和邮箱授权。来源不可用时记录具体提示，不能把「暂无安排」当成投递成功。

请主线用 `builtin:events` 订阅隔离的本机 Push 来源（如 `verifycrm`），备注唯一标记。按 `subscription_id` 核对 `owner_session_id` 是发起订阅的会话，依次点「暂停」「恢复」「取消订阅」并确认，检查状态和列表。分身需要自行订阅。见 `konden/events/tool.py` 和 `konden/assistant/host/subscriptions.py`。

另用隔离来源投递带标记事件，按[收件箱](inbox.md)区分暂存、忽略和送达。`search_events` 只查本会话，核对待看、已送达和被折叠的原文，排除已忽略项。管理订阅不能证明真实事件已送达。
