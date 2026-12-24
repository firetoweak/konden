# 外部事件订阅

在「设置」→「节律与计划」→「事件订阅」核对来源提示和现有订阅。对照 `GET /api/plans` 的 `sources` 和 `subscriptions`，分别记录来源就绪与订阅是否存在。邮箱需要 Agently CLI 和邮箱授权。来源不可用时记录具体提示，不能把「暂无安排」当成投递成功。

请主线用 `builtin:events` 订阅隔离的本机 Push 来源（如 `verifycrm`），备注唯一标记。按 `subscription_id` 核对 `owner_session_id` 是发起订阅的会话，依次点「暂停」「恢复」「取消订阅」并确认，检查状态和列表。分身需要自行订阅。见 `konden/events/tool.py` 和 `konden/assistant/host/subscriptions.py`。

送达方式由订阅决定，可在对话中随时改。按不同账号分别设 `normal`、`urgent`、`user`，核对普通消息等用户聊完，紧急消息立即送达但仍是外部资料，用户本人的消息立即送达并在原应用得到回复。未经用户在 `ask_user` 中答复，不能设为 `user`。同名的其他账号不能指挥 Konden。用户在应用里说话后，即使页面关闭，他人的普通消息也继续等待。

接入新应用时只用对话，按 `konden-guide` 写连接程序并登记，核对无需重启即可收到消息。配置写坏时，原有连接继续运行，`list_subscriptions` 给出错误，Host 仍能启动。

另用隔离来源投递带标记事件，按[待你过目与静默缓冲](inbox.md)核对静默窗暂存与到期/空闲放行。`search_events` 只查本会话，核对待送达、已送达和被折叠的原文。管理订阅不能证明真实事件已送达。
