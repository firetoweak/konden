# 待你过目

右上角「待你过目」承接主线通过 `ask_user(in_inbox=true, title=...)` 留下的后台发现、提议或非紧急确认。

- 让主线发一条 `in_inbox=true` 且带 `title` 与选项的待看项，同时发一条普通聊天回复。核对未回复前该条目不进入聊天消息流、底部不弹问题卡片，仅右上角「待你过目（1）」角标可见；对照组 `in_inbox=false` 仍在聊天流中展示。
- 点开「待你过目」，核对标题、时间、正文、可选时限说明、选项与自由回复框，且不存在静默「忽略」按钮。
- 点选一个选项或输入自由回复，核对请求走 `POST /api/answer`、该项从列表移除，聊天流以引用原待看条目的形式开启独立新主题，主线收到答复并可继续回复（支持展开全文查看长引用）。见 `konden/assistant/clarification.py`、`konden/assistant/attention.py`、`web/src/Interactions.tsx`。

需要人批准的操作在输入框上方的「待确认操作」，见[扩展操作](extensions.md)和[外部执行](external-execution.md)。

主线用问题卡向人提问，卡片状态见 `GET /api/conversation` 的 `questions`。[分身汇报](subtasks.md)直接进入目标会话。[普通外部事件](external-events.md)先进入会话的收件箱，页面没有对应的待收事件列表。核对每一步是否送达，不能从「待你过目」的数量推断主线收到了几条消息。见[外部事件收件箱](../../../../docs/架构/运行/收件箱.md)。
