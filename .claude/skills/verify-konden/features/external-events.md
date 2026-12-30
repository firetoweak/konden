# 外部事件订阅

在「设置」→「节律与计划」→「事件订阅」核对来源提示和现有订阅。对照 `GET /api/plans` 的 `sources` 和 `subscriptions`，分别记录来源就绪与订阅是否存在。未配置外部适配器且无订阅时，`sources` 为空；来源不可用时记录具体提示，不能把「暂无安排」当成投递成功。

请主线用 `builtin:events` 订阅隔离的本机 Push 来源（如 `verifycrm`），备注唯一标记。按 `subscription_id` 核对 `owner_session_id` 是发起订阅的会话，依次点「暂停」「恢复」「取消订阅」并确认，检查状态和列表。主线的分身需要自行订阅。内我及其各级分身没有订阅工具，不能成为投递目标。见 `konden/events/tool.py` 和 `konden/assistant/host/subscriptions.py`。

送达方式由订阅决定，可在对话中随时改。按不同账号分别设 `normal`、`user`，核对普通消息在空闲时立即送达、忙碌时于收件箱折叠并在空闲后送达，用户本人的消息立即送达并在原应用得到回复。未经用户在 `ask_user` 中答复，不能设为 `user`。同名的其他账号不能指挥 Konden。

接入新应用时只用对话，按 `konden-guide` 写连接程序并登记，核对无需重启即可收到消息。配置写坏时，原有连接继续运行，`list_subscriptions` 给出错误，Host 仍能启动。

在接收会话忙时，用隔离来源连续投递两条带不同标记的普通事件，空闲后核对合并通知及两条原文。草稿和网页活跃度不控制放行。`search_events` 只查本会话，核对待送达、已送达和被折叠的原文。受控交错见 `tests/assistant/test_event_delivery.py` 和 `tests/assistant/test_inbox.py`。管理订阅不能证明真实事件已送达。
